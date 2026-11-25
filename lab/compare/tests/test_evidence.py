"""Read-only referee replay and evidence failure handling on a signed synthetic pilot."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from lab.compare.evidence import EvidenceError, _read_rows, _reader
from lab.referee import Referee, RefereeError
from lab.runner import Runner
from lab.runner.intake import SPEC_DIR, frozen

CHAIN = SPEC_DIR / "examples/runtime/chain"


def fixture(name):
    return json.loads((CHAIN / name).read_bytes())


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        runner = Runner(self.path)
        self.writer = Referee(self.path)
        self.ledger = runner.ledger
        i, r = runner.register(fixture("instance.json"), fixture("rules.json"))
        spec = json.loads((SPEC_DIR / "examples/runtime/runspec.json").read_bytes())
        spec.update(instances=[i], rules=r, seeds=[7], protocol=fixture("protocol.json"),
                    package=self.ledger.put(b"fixture"), artifact={
                        "bundle": runner.bundle({"solver.py": b"# fixture"}), "entry": ["python3", "solver.py"],
                        "resources": []})
        self.rid, = runner.submit(spec)["new"]
        self.ident = dict(run_id=self.rid, attempt=1)
        self.key = f"{self.rid}/1"
        self.manifest = {k: spec[k] for k in ("rules", "artifact", "package", "protocol", "params", "budget")}
        self.manifest.update(**self.ident, schema="lab/manifest-draft@1", instance=i, seed=7,
                             checker=self.writer.checker, spec_digest=frozen.spec_digest(spec),
                             sealed_ms=1795600000000, deadline_ms=fixture("attempt-close.json")["deadline_ms"],
                             hardware=dict(system="fixture", machine="test", cpu_count=1),
                             backend="DockerBackend", threads=1)
        self.pilot = {"cases": [dict(instance=i, name="case", stratum="tiny")], "seeds": [7], "rules": r,
                      "solvers": {"solver": {"spec_digest": frozen.spec_digest(spec),
                                            "bundle": spec["artifact"]["bundle"]}}}
        self.ledger.append("runner-finished", self.ident, self.key)

    def records(self, *, state="completed", with_verdicts=True, sign=True, select=True):
        self.ledger.append("run-outcomes", dict(**self.ident, state=state), self.key)
        self.ledger.append("manifests", self.manifest, self.key)
        if state == "infra_failure":
            return
        events = fixture("events.json") if with_verdicts else []
        receipts, close, errors = frozen.intake(self.rid, 1, events, fixture("protocol.json"), fixture("close-input.json"))
        self.assertFalse(errors)
        self.ledger.append("attempt-close", close, self.key)
        for path in (CHAIN / "candidates").glob("*.json"):
            self.ledger.put(path.read_bytes())
        for rec in receipts:
            self.ledger.append("receipts", rec, self.key + "/" + rec["capture_id"])
            if rec["status"] == "accepted":
                v = self.writer.judge_capture(self.rid, 1, rec["capture_id"])
                if sign:
                    self.writer.publish_verdict(v)
                else:
                    v["objective"] = 7777
                    self.ledger.append("verdicts", v, self.writer.verdict_key(v))
        if select:
            self.writer.select_attempt(self.rid, 1)

    def read(self):
        with _reader(self.path) as ref:
            return _read_rows(ref, self.pilot)

    def files(self):
        return [(p.relative_to(self.path), p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest())
                for p in sorted(self.path.rglob("*")) if p.is_file()]

    def test_signed_selection_replay_preserves_every_source_file(self):
        self.records()
        initial = self.files()
        result, = self.read()
        self.assertEqual(self.read(), [result])
        self.assertEqual(self.files(), initial)
        self.assertEqual(result["status"], "valid")
        expected = fixture("selection.json")
        self.assertEqual(result["selected_seq"], expected["selected_seq"])
        winner = next(c for c in expected["candidates"] if c["seq"] == result["selected_seq"])
        self.assertEqual(result["objective"], winner["objective"])

    def test_missing_selection_is_never_created(self):
        self.records(select=False)
        with self.assertRaisesRegex(EvidenceError, "selection absent"):
            self.read()
        self.assertFalse(self.ledger.records("selections"))

    def test_unfinished_database_is_never_recovered_in_place(self):
        self.records()
        journal = self.path / "ledger/catalog.sqlite3-journal"
        journal.write_bytes(b"unfinished")
        with self.assertRaisesRegex(EvidenceError, "recovery journal"):
            self.read()
        self.assertEqual(journal.read_bytes(), b"unfinished")

    def test_bad_signature(self):
        self.records(sign=False, select=False)
        with self.assertRaisesRegex(RefereeError, "signature"):
            self.read()

    def test_duplicate_publication(self):
        self.records()
        row, = self.ledger.records("selections")
        self.ledger.append("selections", row, "a-different-publication-key")
        with self.assertRaisesRegex(EvidenceError, "duplicate selections"):
            self.read()

    def test_missing_planned_solver_or_extra_run_is_not_an_algorithm_loss(self):
        self.records()
        self.ledger.append("runs", {"run_id": "extra"}, "extra")
        with self.assertRaisesRegex(EvidenceError, "unplanned run"):
            self.read()
        self.pilot["solvers"]["other"] = dict(spec_digest="sha256:" + "0" * 64, bundle="unused")
        with self.assertRaisesRegex(EvidenceError, "job set"):
            self.read()

    def test_misbound_manifest(self):
        self.manifest["seed"] = 8
        self.records()
        with self.assertRaisesRegex(EvidenceError, "different run configuration"):
            self.read()

    def test_infra_failure_with_no_close_or_scoring(self):
        self.records(state="infra_failure")
        r, = self.read()
        self.assertEqual((r["status"], r["objective"], r["selection_digest"]), ("infra_failure", None, None))

    def test_algorithm_failure_with_verified_empty_selection(self):
        self.records(with_verdicts=False)
        r, = self.read()
        self.assertEqual((r["status"], r["selection_outcome"], r["objective"]),
                         ("algorithm_failure", "no_submission", None))
