"""Authenticate against current D3 records, then durably reserve before forwarding."""
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import time

from lab.ledger import Ledger
from lab.ledger.store import FORMAT

GLOBAL_LIMIT = 5_000_000  # D-016
MODEL = "deepseek-flash"
ACTIVE = {"issued", "acknowledged", "in_progress"}


def now_ms():
    return time.time_ns() // 1_000_000


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class Denied(Exception):
    def __init__(self, code, status=403):
        super().__init__(code)
        self.code, self.status = code, status


class Authority:
    """Read an existing daemon L0 under its WP1 lock, including on a read-only mount."""
    get = Ledger.get

    def __init__(self, directory):
        self.root = Path(directory).resolve(strict=True)
        self.streams = self.root / "streams"
        self.objects = self.root / "objects"
        if self.root.stat().st_mode & 0o077:
            raise ValueError("expected private daemon L0")
        if (self.root / "FORMAT").read_bytes() != FORMAT:
            raise ValueError("expected daemon state/l0")

    def current(self, sid, generation, tid):
        with (self.root / ".lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            # immutable=1 never creates a SQLite sidecar. The WP1 lock is
            # held across verification and the entire snapshot read.
            if any(p.exists() and p.stat().st_size for p in
                   (self.root / "catalog.sqlite3-journal", self.root / "catalog.sqlite3-wal")):
                raise Denied("daemon_recovery_required", 503)
            uri = (self.root / "catalog.sqlite3").as_uri() + "?mode=ro&immutable=1"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                if db.execute("select 1 from pending limit 1").fetchone():
                    raise Denied("daemon_recovery_required", 503)
                Ledger._verify(self, db)

                def latest(stream, key, value):
                    for (obj,) in db.execute("select object from entries where stream=? order by seq desc", (stream,)):
                        record = json.loads(self.get(obj))
                        if record[key] == value:
                            return record
                    raise Denied("inactive_seat_or_card")

                seat = latest("seats", "seat_id", sid)
                cred = latest("seat-credentials", "seat_id", sid)
                approval = latest("approvals", "id", seat["approval"])
                event = latest("task-events", "task_id", tid)
                # Same-revision reissue retains the card digest of the first
                # attempt. Use its budget and the latest event's effective attempt.
                published = db.execute("select 1 from entries where stream='cards' and key=? and object=?",
                                       (event["card"], event["card"])).fetchone()
                card = json.loads(self.get(event["card"]))
                revoked = db.execute("select 1 from entries where stream='seat-revocations' and key=?",
                                     (cred["credential_id"],)).fetchone()
                at = now_ms()
                deadline = min(cred["expires_utc_ms"], approval["expires_utc_ms"], card["deadline_utc_ms"])
                seat_digest = "sha256:" + sha(json.dumps(seat, ensure_ascii=False, sort_keys=True,
                                                        separators=(",", ":")).encode("utf-8"))
                if (approval["object"] != seat_digest or approval["scope"]["seat_id"] != sid
                        or approval["scope"]["generation"] != generation
                        or seat["generation"] != generation or cred["generation"] != generation or revoked
                        or seat["model"] != MODEL or seat["side"] != "container"
                        or deadline <= at or event["to"] not in ACTIVE
                        or not published or not 1 <= card["attempt"] <= event["attempt"]
                        or card["task_id"] != tid or card["seat_id"] != sid
                        or card["role"] != seat["role"] or event["revision"] != card["revision"]):
                    raise Denied("inactive_seat_or_card")
                budgets = [obj["budget"]["tokens"] for obj in (seat, card)]
                if any(b["enforcement"] != "hard" or type(b["limit"]) is not int or b["limit"] <= 0
                       for b in budgets):
                    raise Denied("hard_token_budget_required")
                turns = [obj["budget"]["max_turns"] for obj in (seat, card)]
                if any(type(limit) is not int or limit < 0 for limit in turns):
                    raise Denied("invalid_turn_budget")
                return {"seat_id": sid, "generation": generation, "task_id": tid, "card": event["card"],
                        "revision": event["revision"], "attempt": event["attempt"],
                        "credential_id": cred["credential_id"], "seat_limit": budgets[0]["limit"],
                        "card_limit": budgets[1]["limit"], "seat_turn_limit": turns[0], "card_turn_limit": turns[1],
                        "expires_ms": deadline}


class Meter:
    def __init__(self, state, authority):
        self.root = Path(state)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = self.root.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
            raise ValueError("gateway state requires a private operator-owned directory")
        self.ledger = Ledger(self.root / "ledger")
        self.authority = authority

    @contextmanager
    def locked(self):
        fd = os.open(self.root / ".admission.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def issue(self, sid, generation, tid):
        if type(generation) is not int or generation < 1:
            raise Denied("invalid_generation")
        with self.locked():
            current = self.authority.current(sid, generation, tid)
            token = secrets.token_urlsafe(32)
            token_hash = sha(token.encode())
            grant = {**current, "token_hash": token_hash, "issued_ms": now_ms()}
            # The gateway token expires no later than its *original* D3 lease.
            # D3 rolling renewal cannot silently extend an already issued grant.
            self.ledger.append("gateway-grants", grant, token_hash)
            return token

    @staticmethod
    def card_key(record):
        return record["seat_id"], record["task_id"], record["revision"], record["attempt"], record["card"]

    def authorize(self, token):
        h = sha(token.encode())
        grant = next((x for x in self.ledger.records("gateway-grants") if secrets.compare_digest(x["token_hash"], h)), None)
        if not grant or grant["expires_ms"] <= now_ms():
            raise Denied("invalid_gateway_token", 401)
        current = self.authority.current(grant["seat_id"], grant["generation"], grant["task_id"])
        if (self.card_key(current) != self.card_key(grant)
                or grant["credential_id"] != current["credential_id"]):
            raise Denied("stale_gateway_token", 401)
        return current

    def reserve(self, token, request_key, amount, model, fingerprint, *, max_output=None):
        if model != MODEL or type(amount) is not int or amount <= 0:
            raise Denied("invalid_reservation", 400)
        with self.locked():
            current = self.authorize(token)
            scoped = [*self.card_key(current), request_key]
            request_id = sha(json.dumps(scoped, separators=(",", ":")).encode())
            reservations = self.ledger.records("gateway-reservations")
            settled = {r["request_id"]: r for r in self.ledger.records("gateway-usage")}
            # Keep unresolved reservations after timeouts, malformed usage or
            # process death. No interval exists in which a forwarded call is free.
            totals = {"global_token_limit": 0, "seat_token_limit": 0, "card_token_limit": 0,
                      "seat_turn_limit": 0, "card_turn_limit": 0}
            for row in reservations:
                rid = row["request_id"]
                if rid == request_id:
                    raise Denied("duplicate_request", 409)
                usage = settled.get(rid)
                if usage and usage["status"] == "bound_violation":
                    raise Denied("upstream_meter_stopped", 503)
                charge = usage["total_tokens"] if usage and usage["status"] == "reported" else row["reserved_tokens"]
                totals["global_token_limit"] += charge
                if row["seat_id"] == current["seat_id"]:
                    totals["seat_token_limit"] += charge
                    totals["seat_turn_limit"] += 1
                if self.card_key(row) == self.card_key(current):
                    totals["card_token_limit"] += charge
                    totals["card_turn_limit"] += 1
            # A forwarded or possibly forwarded request consumes one turn even
            # after a crash. Historical reservations need no schema migration.
            for reason, increment, limit in (
                    ("global_token_limit", amount, GLOBAL_LIMIT),
                    ("seat_token_limit", amount, current["seat_limit"]),
                    ("card_token_limit", amount, current["card_limit"]),
                    ("seat_turn_limit", 1, current["seat_turn_limit"]),
                    ("card_turn_limit", 1, current["card_turn_limit"])):
                if increment + totals[reason] > limit:
                    self.ledger.append("gateway-denials", {
                        "seat_id": current["seat_id"], "generation": current["generation"],
                        "task_id": current["task_id"], "model": model, "total_tokens": 0,
                        "reason": reason, "refused_ms": now_ms()}, secrets.token_hex(16))
                    raise Denied(reason, 429)
            record = {**current, "request_id": request_id, "reserved_tokens": amount, "model": model,
                      "key_fingerprint": fingerprint, "max_output": max_output, "admitted_ms": now_ms()}
            if self.ledger.append("gateway-reservations", record, request_id) != "new":
                raise Denied("duplicate_request", 409)
            return record

    def report(self):
        """Operator-readable usage without prompts, headers or any credential identifier."""
        with self.locked():
            reservations = self.ledger.records("gateway-reservations")
            outcomes = {x["request_id"]: x for x in self.ledger.records("gateway-usage")}
            denials = self.ledger.records("gateway-denials")
        rows = []
        prompt = completion = unknown = 0
        for r in reservations:
            result = outcomes.get(r["request_id"], {})
            row = {k: r[k] for k in ("seat_id", "generation", "task_id", "revision", "attempt",
                                      "model", "reserved_tokens", "admitted_ms")}
            row.update(status=result.get("status", "pending"), reason=result.get("reason"),
                       prompt_tokens=result.get("prompt_tokens"), completion_tokens=result.get("completion_tokens"),
                       total_tokens=result.get("total_tokens"))
            if row["total_tokens"] is None:
                unknown += r["reserved_tokens"]
            else:
                prompt += row["prompt_tokens"]
                completion += row["completion_tokens"]
            rows.append(row)
        return {"global_limit": GLOBAL_LIMIT, "admitted_turns": len(rows), "requests": rows, "denials": denials, "prompt_tokens": prompt,
                "completion_tokens": completion, "total_tokens": prompt + completion,
                "reserved_unconfirmed": unknown, "global_committed": prompt + completion + unknown}

    def settle(self, record, usage, reason):
        data = {k: record[k] for k in ("request_id", "seat_id", "generation", "task_id", "revision", "attempt",
                                       "card", "model", "key_fingerprint", "reserved_tokens")}
        status = "unknown" if usage is None else "reported"
        if usage is not None:
            output = record.get("max_output")
            if (usage["total_tokens"] > record["reserved_tokens"]
                    or (output is not None and (usage["completion_tokens"] > output or
                                                usage["prompt_tokens"] > record["reserved_tokens"] - output))):
                status = "bound_violation"
        data.update(status=status, reason=reason, settled_ms=now_ms())
        if usage is not None:
            data.update(usage)
        with self.locked():
            if self.ledger.append("gateway-usage", data, record["request_id"]) != "new":
                raise RuntimeError("gateway request already settled")
        if status == "bound_violation":
            raise Denied("upstream_meter_stopped", 502)
