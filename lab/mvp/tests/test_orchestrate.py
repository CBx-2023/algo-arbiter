"""Orchestration tests with injected seat/evaluation functions and the real Holdout service (no Docker, no model).

They pin the MVP ordering and integrity properties (docs/design/MVP.md §4C, §5): the study document is immutable and
bound into the holdout claim; the holdout is derived only after an accepted delivery; the evaluated candidate is the
stored copy; a rerun after a crash continues without redrawing or re-approving; retirement verifies offline.
"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from lab.holdout.service import Holdout
from lab.ledger import IntegrityError
from lab.mvp import orchestrate, study as study_mod
from lab.mvp.orchestrate import run_study
from lab.mvp.study import CLAIM_PREFIX, StudyError, StudyRoot
from packages.scheduling.generator.spec import canonical_digest as digest

RULE = {"id": "test-rule@1", "alpha": 0.05}
EDITED = {**{rel: raw for rel, raw in study_mod.baseline_files().items()},
          "solvers/bga/bga.py": study_mod.baseline_files()["solvers/bga/bga.py"] + b"\n# seat edit\n"}


class Calls:
    def __init__(self, accepted=True, fail_eval_once=False):
        self.log, self.accepted, self.fail_eval_once = [], accepted, fail_eval_once
        self.seen_candidate = None

    def seat(self, root, *, real, linux_deps, dev_cases, token_budget, harness="lite"):
        self.harness = harness
        self.log.append("seat")
        files = dict(EDITED)
        out = {"accepted": self.accepted, "artifact": {"files": files, "entry": ["x"], "params": {"p": 1}},
               "freeze": {"receipt": "r1"}, "base_digest": "sha256:" + "0" * 64,
               "usage": {"turns": 3, "input_tokens": 10, "output_tokens": 2}, "events": []}
        files["solvers/bga/bga.py"] = b"mutated after return"   # must not affect what was stored
        out["artifact"]["files"] = dict(EDITED)
        self._returned = out
        return out

    def evaluate(self, authority, study, candidate, baseline, *, seeds, concurrency, budget):
        hold = Holdout(authority)
        batches = [r for r in hold.ledger.records("holdout-batches") if r["study"] == study]
        assert batches, "evaluation ran before the holdout was derived"
        self.log.append("eval")
        self.seen_candidate = candidate
        self.seen_concurrency = concurrency
        if self.fail_eval_once:
            self.fail_eval_once = False
            raise RuntimeError("simulated crash during evaluation")
        return {"pairs": [{"instance": "sha256:" + "a" * 64, "seed": s, "candidate": {"status": "valid", "objective": 10},
                           "baseline": {"status": "valid", "objective": 10}} for s in seeds], "infra_failures": []}

    def decide(self, result, rule):
        self.log.append("decide")
        return {"conclusion": "not_supported", "p_value": 1.0, "median_delta": 0, "n_pairs": len(result["pairs"])}


class OrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mvp-orch-"))
        self.root = self.tmp / "study"
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def run_study(self, calls, study="mvp-test-1", harness="pi"):
        return run_study(self.root, study=study, mode="fake", seat_fn=calls.seat, eval_fn=calls.evaluate,
                         decide_fn=calls.decide, rule=RULE, harness=harness, log=lambda *_: None)

    def test_full_order_claim_binding_and_offline_verification(self):
        calls = Calls()
        out = self.run_study(calls)
        self.assertEqual(calls.log, ["seat", "eval", "decide"])
        self.assertEqual(out["conclusion"], "not_supported")
        sr = StudyRoot(self.root)
        doc = json.loads(sr.study_path.read_bytes())
        prereg = Holdout(sr.holdout).ledger.records("holdout-preregistrations")[0]
        self.assertEqual(prereg["claim"], CLAIM_PREFIX + digest(doc))
        self.assertEqual(doc["rule"], RULE)
        self.assertEqual(calls.seen_candidate["files"], EDITED)          # the stored copy, not the mutated dict
        self.assertEqual(calls.seen_candidate["params"], doc["candidate"]["params"])   # study-fixed, not seat-chosen
        self.assertEqual(calls.seen_concurrency, doc["eval_concurrency"])               # preregistered (D-019)
        retired = sr.stage("retired")
        self.assertEqual(retired["verify"]["count"], 9)
        report = Path(out["markdown"]).read_text()
        self.assertIn("不支持", report)
        self.assertIn("+# seat edit", report)
        self.assertIn(retired["release_sha256"], report)

    def test_no_candidate_never_derives_or_reveals(self):
        out = self.run_study(Calls(accepted=False))
        self.assertEqual(out["conclusion"], "no_candidate")
        sr = StudyRoot(self.root)
        hold = Holdout(sr.holdout)
        self.assertEqual(hold.ledger.records("holdout-batches"), [])
        self.assertEqual(hold.ledger.records("approvals"), [])
        self.assertEqual(list((sr.root / "release").iterdir()), [])

    def test_crash_during_evaluation_resumes_without_rerunning_seat_or_reapproving(self):
        calls = Calls(fail_eval_once=True)
        with self.assertRaises(RuntimeError):
            self.run_study(calls)
        sr = StudyRoot(self.root)
        derived = sr.stage("derived")
        approvals = len(Holdout(sr.holdout).ledger.records("approvals"))
        out = self.run_study(calls)
        self.assertEqual(calls.log, ["seat", "eval", "eval", "decide"])
        self.assertEqual(StudyRoot(self.root).stage("derived"), derived)
        self.assertEqual(len(Holdout(sr.holdout).ledger.records("approvals")), approvals + 1)   # + reveal only
        self.assertEqual(out["conclusion"], "not_supported")

    def test_completed_study_rerun_is_a_noop(self):
        calls = Calls()
        first = self.run_study(calls)
        sr = StudyRoot(self.root)
        heads = sr.ledger.verify()
        hold_heads = Holdout(sr.holdout).ledger.verify()
        second = self.run_study(calls)
        self.assertEqual(calls.log, ["seat", "eval", "decide"])
        self.assertEqual(first["conclusion"], second["conclusion"])
        self.assertEqual(StudyRoot(self.root).ledger.verify(), heads)
        self.assertEqual(Holdout(sr.holdout).ledger.verify(), hold_heads)

    def test_study_document_is_immutable(self):
        calls = Calls(fail_eval_once=True)
        with self.assertRaises(RuntimeError):
            self.run_study(calls)
        path = StudyRoot(self.root).study_path
        doc = json.loads(path.read_bytes())
        doc["rule"] = {"id": "weaker-rule"}
        path.chmod(0o600)
        path.write_text(json.dumps(doc))
        with self.assertRaises(IntegrityError):
            self.run_study(calls)

    def test_other_study_or_mode_in_root_is_refused(self):
        calls = Calls(fail_eval_once=True)
        with self.assertRaises(RuntimeError):
            self.run_study(calls)
        with self.assertRaises(StudyError):
            run_study(self.root, study="mvp-test-1", mode="real", seat_fn=calls.seat, eval_fn=calls.evaluate,
                      decide_fn=calls.decide, rule=RULE, log=lambda *_: None)

    def test_baseline_change_after_preregistration_is_refused(self):
        calls = Calls(fail_eval_once=True)
        with self.assertRaises(RuntimeError):
            self.run_study(calls)
        original = study_mod.baseline_files
        changed = lambda: {**original(), "solvers/bga/bga.py": b"# swapped baseline\n"}
        orchestrate.baseline_files = changed
        self.addCleanup(setattr, orchestrate, "baseline_files", original)
        with self.assertRaises(IntegrityError):
            self.run_study(calls)

    def test_stored_candidate_corruption_is_detected(self):
        calls = Calls(fail_eval_once=True)
        with self.assertRaises(RuntimeError):
            self.run_study(calls)
        sr = StudyRoot(self.root)
        ref = sr.stage("seat")["files"]["solvers/bga/bga.py"]
        obj = sr.root / "ledger" / "objects" / ref[7:]
        obj.chmod(0o600)
        obj.write_bytes(b"tampered")
        with self.assertRaises(IntegrityError):
            self.run_study(calls)

    def test_permanently_rejected_holdout_is_a_final_inconclusive_outcome(self):
        from lab.holdout.service import StudyRejected
        original = Holdout.derive
        def rejected(self, study):
            raise StudyRejected("every salt epoch collided")
        Holdout.derive = rejected
        self.addCleanup(setattr, Holdout, "derive", original)
        calls = Calls()
        for _ in range(2):                                   # a rerun reaches the same outcome, never a redraw
            out = self.run_study(calls)
            self.assertEqual(out["conclusion"], "inconclusive")
        self.assertEqual(calls.log, ["seat"])               # nothing was evaluated
        sr = StudyRoot(self.root)
        self.assertIn("holdout_rejected", sr.stage("concluded")["decision"]["reason"])
        self.assertIsNone(sr.stage("derived"))
        self.assertEqual(list((sr.root / "release").iterdir()), [])

    def test_seat_harness_is_preregistered_passed_through_and_pinned(self):
        calls = Calls(fail_eval_once=True)
        with self.assertRaises(RuntimeError):
            self.run_study(calls, harness="pi")
        doc = json.loads(StudyRoot(self.root).study_path.read_bytes())
        self.assertEqual((doc["seat"]["harness"], doc["seat"]["token_budget"]), ("pi", 1_500_000))
        self.assertEqual(calls.harness, "pi")
        with self.assertRaises(StudyError):            # a root preregistered for pi cannot be resumed as lite
            self.run_study(calls, harness="lite")

    def test_seat_phase_error_concludes_no_candidate_without_deriving(self):
        from lab.mvp.seat_phase import SeatPhaseError
        calls = Calls()
        def failing(root, **kwargs):
            calls.log.append("seat")
            raise SeatPhaseError("model turns, provider usage and budget ledger disagree: test")
        calls.seat = failing
        out = self.run_study(calls)
        self.assertEqual(out["conclusion"], "no_candidate")
        sr = StudyRoot(self.root)
        self.assertIn("ledger disagree", sr.stage("seat")["seat_error"])
        self.assertEqual(Holdout(sr.holdout).ledger.records("holdout-batches"), [])
        self.assertIn("席位阶段出错", Path(out["markdown"]).read_text())
        self.run_study(calls)                                # rerun: recorded outcome, no second seat phase
        self.assertEqual(calls.log, ["seat"])


if __name__ == "__main__":
    unittest.main()
