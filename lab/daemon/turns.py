"""Trusted model-usage view for seat-budget admission. Never contact a provider."""
from collections import defaultdict
from contextlib import ExitStack, closing, contextmanager
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import stat
import time

from lab.ledger import IntegrityError, Ledger
from lab.ledger.store import FORMAT
from .policy import ServiceError, digest


class GatewayView:
    """WP1 verification without opening a writer, creating files or initiating recovery."""
    get = Ledger.get

    def __init__(self, root, db):
        self.objects, self.streams, self.db = root / "objects", root / "streams", db
        if (root / "FORMAT").read_bytes() != FORMAT or db.execute("SELECT 1 FROM pending LIMIT 1").fetchone():
            raise IntegrityError("gateway ledger requires recovery")
        Ledger._verify(self, db)

    def records(self, stream):
        return (json.loads(self.get(h)) for h, in self.db.execute(
            "SELECT object FROM entries WHERE stream=? ORDER BY seq", (stream,)))


class ModelUsage:
    def __init__(self, ledger, gateway_state=None):
        self.ledger = ledger
        self.gateway_state = Path(gateway_state).resolve() if gateway_state is not None else None
        self.gateway_bound = self.gateway_state is not None

    @contextmanager
    def locked_usage(self):
        """Hold the upstream admission lock until the caller publishes its D3 decision."""
        usage = defaultdict(lambda: {"max_turns": 0, "tokens": 0, "tokens_pending": 0})
        for r in self.ledger.records("adapter-turns"):
            key = (r["seat_id"], r["task_id"], r["revision"], r["attempt"])
            usage[key]["max_turns"] += 1
        if not self.gateway_bound:
            yield usage
            return

        directory = self.gateway_state
        root = directory / "ledger"
        for path in (directory, root):
            try:
                info = path.lstat()
            except FileNotFoundError:
                raise ServiceError("meter_unavailable", "configured gateway ledger is not initialized") from None
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise IntegrityError("expected private gateway state owned by the operator")
        # Meter.issue creates .admission.lock lazily. Before *any* grant exists,
        # holding the WP1 read lock through publication also blocks first issuance.
        with ExitStack() as guard:
            try:
                fd = os.open(directory / ".admission.lock", os.O_RDONLY | os.O_NOFOLLOW)
            except FileNotFoundError:
                fd = None
            if fd is not None:
                lock = guard.enter_context(os.fdopen(fd, "rb"))
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
                    raise IntegrityError("expected private operator-owned gateway admission lock")
                fcntl.flock(lock, fcntl.LOCK_SH)
            try:
                wp1 = guard.enter_context((root / ".lock").open("rb"))
            except FileNotFoundError:
                raise ServiceError("meter_unavailable", "configured gateway ledger is not initialized") from None
            fcntl.flock(wp1, fcntl.LOCK_SH)
            if any(j.exists() and j.stat().st_size for j in (
                    root / "catalog.sqlite3-journal", root / "catalog.sqlite3-wal")):
                raise IntegrityError("gateway ledger requires recovery")
            uri = (root / "catalog.sqlite3").as_uri() + "?mode=ro&immutable=1"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                source = GatewayView(root, db)
                if fd is None and db.execute("select 1 from entries where stream='gateway-grants' limit 1").fetchone():
                    raise ServiceError("meter_unavailable", "gateway grants exist without a synchronized admission lock")
                settled = {r["request_id"]: r for r in source.records("gateway-usage")}
                for r in source.records("gateway-reservations"):
                    key = (r["seat_id"], r["task_id"], r["revision"], r["attempt"])
                    item = settled.pop(r["request_id"], None) or {}
                    # A pending or unconfirmed call still occupies its full token reservation.
                    usage[key]["max_turns"] += 1
                    if item.get("status") in ("reported", "bound_violation"):
                        usage[key]["tokens"] += item["total_tokens"]
                    else:
                        usage[key]["tokens"] += r["reserved_tokens"]
                        usage[key]["tokens_pending"] += r["reserved_tokens"]
                if settled:
                    raise IntegrityError("gateway usage without reservation")
            yield usage

    @staticmethod
    def exhausted(usage, card, seat):
        key = (seat["seat_id"], card["task_id"], card["revision"], card["attempt"])
        segment = usage.get(key, {})
        for meter in ("max_turns", "tokens"):
            def limit(budget):
                if meter == "max_turns":
                    return budget[meter]
                return budget[meter]["limit"] if budget[meter]["enforcement"] == "hard" else float("inf")
            # Unconfirmed tokens reserve capacity at the gateway but do not prove
            # actual exhaustion: settlement may release them. Turns are spent at admission.
            def spent(item):
                return item.get(meter, 0) - (item.get("tokens_pending", 0) if meter == "tokens" else 0)
            seat_spent = sum(spent(item) for scope, item in usage.items() if scope[0] == seat["seat_id"])
            if spent(segment) >= limit(card["budget"]) or seat_spent >= limit(seat["budget"]):
                return meter
        return None

    def admit_local(self, tasks, params):
        """Operator interface for a host-controlled self-report adapter, before upstream I/O."""
        required = {"seat", "seat_generation", "task_id", "revision", "attempt", "request_key"}
        if set(params) != required or not isinstance(params["request_key"], str) or not 1 <= len(params["request_key"]) <= 128:
            raise ServiceError("invalid_request", "expected seat, generation, segment and bounded request_key")
        sid = params["seat"]
        seat = tasks.registry.seats.get(sid) if isinstance(sid, str) else None
        head = tasks.head(params["task_id"])
        tasks.match_segment(head, params)
        card = tasks.current_card(head)
        if (not seat or type(params["seat_generation"]) is not int or seat["generation"] != params["seat_generation"]
                or card["seat_id"] != sid or card["role"] != seat["role"]):
            raise ServiceError("denied", "adapter does not own this segment")
        if seat["budget"]["tokens"]["enforcement"] == "hard" or card["budget"]["tokens"]["enforcement"] == "hard":
            raise ServiceError("gateway_required", "hard-token adapters must use the metered gateway")
        credential = tasks.registry.credentials[sid]
        if credential["credential_id"] in tasks.registry.revoked or credential["expires_utc_ms"] <= time.time_ns() // 1_000_000:
            raise ServiceError("unauthorized", "adapter seat credential is inactive")
        identity = {"seat_id":sid, **{k:params[k] for k in ("task_id", "revision", "attempt", "request_key")}}
        key = digest(identity)
        for row in self.ledger.records("adapter-turns"):
            if row["turn_id"] == key:
                return {"turn_id": key, "forward": False}
        tasks.ensure_unexpired(card)
        tasks.development.ensure_thawed(sid)
        if head["to"] not in ("issued", "acknowledged", "in_progress"):
            raise ServiceError("invalid_transition", "inactive model task")
        with self.locked_usage() as usage:
            reason = self.exhausted(usage, card, seat)
            if reason:
                tasks.hard_exhaustion(head, reason)
                raise ServiceError("budget_exhausted", reason)
            record = {**{k:identity[k] for k in ("seat_id", "task_id", "revision", "attempt")},
                      "turn_id": key, "generation": seat["generation"], "card": head["card"]}
            result = self.ledger.append("adapter-turns", record, key)
            if result == "conflict":
                raise ServiceError("conflict", "turn admission conflicts with an existing record")
            return {"turn_id": key, "forward": result == "new"}
