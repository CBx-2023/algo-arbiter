"""Read and verify the sealed M1-6 pilot without recovering or publishing anything in L0."""
from collections import defaultdict
from contextlib import closing, contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3

from lab.ledger import Ledger
from lab.ledger.store import FORMAT
from lab.referee import Referee
from lab.referee.service import KEY_BYTES, KEY_ID, _read_private
from lab.runner.core import manifest_validator, validators
from lab.runner.intake import SPEC_DIR, frozen

IDENTITY = Path(__file__).with_name("pilot_identity.json")
STREAMS = ("jobs", "runs", "registered", "runner-finished", "run-outcomes", "manifests",
           "receipts", "attempt-close", "verdicts", "selections")


class EvidenceError(ValueError):
    """Evidence missing, duplicated, inconsistent or outside the pinned pilot."""


class _LedgerView:
    # Reuse the WP1 content-address/chain checks, but offer no publishing API.
    get = Ledger.get

    def __init__(self, root, db):
        self.objects = root / "objects"
        self.streams = root / "streams"
        if (root / "FORMAT").read_bytes() != FORMAT:
            raise EvidenceError("unexpected ledger format")
        if db.execute("SELECT 1 FROM pending LIMIT 1").fetchone():
            raise EvidenceError("ledger has unpublished intents; finish recovery before reporting")
        Ledger._verify(self, db)
        self.stream_records = {}
        self.selection_keys = {}
        for stream in STREAMS:
            records = []
            for key, obj in db.execute("SELECT key,object FROM entries WHERE stream=? ORDER BY seq", (stream,)):
                record = json.loads(self.get(obj))
                records.append(record)
                if stream == "selections":
                    self.selection_keys[key] = record
            self.stream_records[stream] = records

    def records(self, stream):
        return self.stream_records[stream]

    def append(self, stream, record, key):
        # Production select_attempt ends with append. Only an exact prior publication
        # at its authoritative key can satisfy this read-only replay.
        if stream != "selections" or self.selection_keys.get(key) != record:
            raise EvidenceError(f"selection absent or different at {key}")
        return "existing"


class _Verifier(Referee):
    def __init__(self, l0, view):
        self.ledger = view
        self.ref = frozen
        self.V = validators()
        self.checker = "sha256:" + sha256((SPEC_DIR / "ding_m0_ref.py").read_bytes()).hexdigest()
        # Referee.__init__ can create missing keys/pins on first use. Verification
        # uses only an existing initialized identity, with the same private-file checks.
        dfd = os.open(l0 / "keys", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            st = os.fstat(dfd)
            if st.st_uid != os.getuid() or st.st_mode & 0o077:
                raise EvidenceError("referee identity directory must be private")
            self.key_id = _read_private(dfd, "referee.key_id", 64).decode("ascii").strip()
            marker = _read_private(dfd, "referee.initialized", 64).decode("ascii").strip()
            self.signer = _read_private(dfd, "referee.signer", 128).decode("ascii").strip()
            self._key = _read_private(dfd, "referee.key", KEY_BYTES)
        finally:
            os.close(dfd)
        if (not KEY_ID.fullmatch(self.key_id) or marker != self.key_id
                or len(self._key) != KEY_BYTES or not self.signer):
            raise EvidenceError("incomplete or inconsistent referee identity")


@contextmanager
def _reader(l0):
    l0 = Path(l0).absolute()
    st = l0.stat()
    if l0.is_symlink() or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise EvidenceError("expected the owner's private L0")
    root = l0 / "ledger"
    with (root / ".lock").open("rb") as lock:
        # WP1 serializes all writes using this same flock. SQLite stays immutable
        # for this read and cannot create a journal or apply an uncommitted suffix.
        fcntl.flock(lock, fcntl.LOCK_SH)
        # Immutable SQLite deliberately ignores recovery journals. A crashed writer
        # must be recovered by WP1 before a report may observe its database image.
        for name in ("catalog.sqlite3-journal", "catalog.sqlite3-wal"):
            journal = root / name
            if journal.exists() and journal.stat().st_size:
                raise EvidenceError("ledger has a SQLite recovery journal")
        uri = (root / "catalog.sqlite3").as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            yield _Verifier(l0, _LedgerView(root, db))


def _unique(records, fields, stream):
    by_key = {}
    for record in records:
        key = tuple(record[f] for f in fields)
        if key in by_key:
            raise EvidenceError(f"duplicate {stream} record at {key}")
        by_key[key] = record
    return by_key


def _matrix(ledger, pilot):
    """Re-expand the pinned three specifications and require exactly their 90 children."""
    jobs = _unique(ledger.records("jobs"), ["spec_digest"], "job")
    if set(jobs) != {(s["spec_digest"],) for s in pilot["solvers"].values()}:
        raise EvidenceError("job set differs from the pinned solver configurations")
    registrations = _unique(ledger.records("registered"), ["instance", "rules"], "registered input")
    if {(c["instance"], pilot["rules"]) for c in pilot["cases"]} != set(registrations):
        raise EvidenceError("registered instance/rules differ from the pilot")
    ledger.get(pilot["rules"])
    instances = [case["instance"] for case in pilot["cases"]]
    for instance in instances:
        ledger.get(instance)
    runs = _unique(ledger.records("runs"), ["run_id"], "run")
    expected = {}
    for solver, identity in pilot["solvers"].items():
        spec_hash = identity["spec_digest"]
        spec = frozen.strict_loads(ledger.get(spec_hash))
        if (spec["artifact"]["bundle"] != identity["bundle"] or spec["rules"] != pilot["rules"]
                or spec["seeds"] != pilot["seeds"] or spec["instances"] != instances):
            raise EvidenceError("sealed runspec disagrees with expected pilot")
        for obj in frozen.strict_loads(ledger.get(identity["bundle"]))["files"].values():
            ledger.get(obj)
        ledger.get(spec["package"])
        for case in pilot["cases"]:
            for seed in pilot["seeds"]:
                instance = case["instance"]
                rid = frozen.child_run_id(spec, instance, seed)
                run = {"run_id": rid, "derivation": frozen.derivation(spec, instance, seed),
                       "spec_digest": spec_hash, "instance": instance, "seed": seed}
                if runs.get((rid,)) != run or rid in expected:
                    raise EvidenceError(f"child missing, duplicated or misbound at {rid}")
                expected[rid] = (solver, case, run, spec)
    if set(runs) != {(rid,) for rid in expected}:
        raise EvidenceError("unplanned run in pilot ledger")
    return expected


def _read_rows(ref, pilot):
    ledger = ref.ledger
    expected = _matrix(ledger, pilot)
    planned = {(rid, 1) for rid in expected}
    for stream in ("runner-finished", "run-outcomes", "manifests", "attempt-close", "selections"):
        indexed = _unique(ledger.records(stream), ["run_id", "attempt"], stream)
        if not set(indexed) <= planned or (stream in ("runner-finished", "run-outcomes") and set(indexed) != planned):
            raise EvidenceError(f"incomplete or unexpected {stream} run/attempt set")
    outcomes = {r["run_id"]: r for r in ledger.records("run-outcomes")}
    manifests = {r["run_id"]: r for r in ledger.records("manifests")}
    closes = {r["run_id"]: r for r in ledger.records("attempt-close")}
    selections = {r["run_id"]: r for r in ledger.records("selections")}
    for stream, seq in (("receipts", "seq"), ("verdicts", "candidate_seq")):
        _unique(ledger.records(stream), ["run_id", "attempt", seq], stream)
        if any((r["run_id"], r["attempt"]) not in planned for r in ledger.records(stream)):
            raise EvidenceError(f"{stream} refer to an unexpected run or attempt")
    _unique(ledger.records("receipts"), ["run_id", "attempt", "capture_id"], "capture")
    receipt_groups = defaultdict(list)
    for record in ledger.records("receipts"):
        ref.V["lab/candidate-receipt@3"].validate(record)
        receipt_groups[record["run_id"]].append(record)
    for v in ledger.records("verdicts"):
        if v["checker"] != ref.checker:
            raise EvidenceError("verdict uses an unpinned checker")
    rows = []
    for rid, (solver, case, run, spec) in sorted(expected.items()):
        manifest = manifests.get(rid)
        close = closes.get(rid)
        selection = selections.get(rid)
        outcome = outcomes[rid]
        if manifest is not None:
            manifest_validator().validate(manifest)
            ref.sealed_manifest(rid, 1)
            context = {k: spec[k] for k in ("rules", "artifact", "budget", "params", "package", "protocol")}
            context.update(seed=run["seed"], instance=run["instance"], spec_digest=run["spec_digest"],
                           backend="DockerBackend", threads=1)
            if any(manifest[k] != value for k, value in context.items()):
                raise EvidenceError(f"{rid}: manifest is bound to a different run configuration")
        signed = ref.published_verdicts(rid, 1)
        if (signed or receipt_groups[rid]) and manifest is None:
            raise EvidenceError(f"{rid}: verdict without sealed manifest")
        for v in signed.values():
            ref.V["lab/verdict@3"].validate(v)
            if v["instance"] != run["instance"] or v["rules"] != spec["rules"] or v["manifest"] != frozen.digest(manifest):
                raise EvidenceError(f"{rid}: signed verdict names different inputs")
        selected = None
        if close is None:
            if outcome["state"] != "infra_failure" or selection is not None:
                raise EvidenceError(f"{rid}: missing close or selection without a close")
            status = "infra_failure"
        else:
            ref.V["lab/attempt-close@1"].validate(close)
            if (manifest is None or close["deadline_ms"] != manifest["deadline_ms"]
                    or close["tolerance_ms"] != spec["protocol"]["close_tolerance_ms"]):
                raise EvidenceError(f"{rid}: close does not match the sealed deadline or tolerance")
            d, q, f = (close[k] for k in ("deadline_ms", "requested_ms", "confirmed_ms"))
            timely = (d <= q <= f <= d + close["tolerance_ms"] if close["kind"] == "deadline"
                      else q < d and q <= f <= d)
            if timely != close["within_tolerance"]:
                raise EvidenceError(f"{rid}: inconsistent close timing")
            problems = frozen.bind_verdicts(receipt_groups[rid], signed, frozen.digest(manifest), ref.checker)
            if problems:
                raise EvidenceError(f"{rid}: " + "; ".join(problems))
            replayed, _ = ref.select_attempt(rid, 1)
            if replayed != selection:
                raise EvidenceError(f"{rid}: missing or mismatched published selection")
            if (selection["outcome"] == "infra_failure") != (outcome["state"] == "infra_failure"):
                raise EvidenceError(f"{rid}: Runner and referee disagree on infrastructure failure")
            status = "algorithm_failure"
            if selection["outcome"] == "selected":
                selected = signed[selection["selected_seq"]]
                if selected["status"] != "valid" or type(selected["objective"]) is not int:
                    raise EvidenceError(f"{rid}: selected verdict has no valid integer objective")
                ledger.get(selected["schedule_raw"])  # Content check only; the score comes from the signed verdict.
                status = "valid"
            elif selection["outcome"] == "infra_failure":
                status = "infra_failure"
        rows.append({**case, "solver": solver, "seed": run["seed"], "status": status,
                     "objective": selected["objective"] if selected else None, "run_id": rid,
                     "selection_outcome": selection["outcome"] if selection else None,
                     "outcome_state": outcome["state"], "selected_seq": selection["selected_seq"] if selection else None,
                     "selection_digest": frozen.digest(selection) if selection else None,
                     "verdict_digest": frozen.digest(selected) if selected else None,
                     "objective_matches_claim": selected["objective_matches_claim"] if selected else None,
                     "accepted_count": sum(r["status"] == "accepted" for r in receipt_groups[rid]),
                     "signed_verdict_count": len(signed),
                     "cpu_seconds": (outcome.get("usage") or {}).get("cpu_seconds"),
                     "sealed_ms": manifest and manifest["sealed_ms"], "deadline_ms": manifest and manifest["deadline_ms"],
                     "close_confirmed_ms": close and close["confirmed_ms"], "close_kind": close and close["kind"]})
    return rows


def load_rows(path):
    """Verified selected tick objectives, in deterministic run-ID order, for the fixed pilot."""
    pilot = json.loads(IDENTITY.read_bytes())
    with _reader(path) as ref:
        return _read_rows(ref, pilot)
