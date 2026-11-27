"""MVP line A: run_seat_phase with the scripted fake upstream (Docker), plus offline unit checks."""
import base64
import json
import os
from pathlib import Path
import re
import tempfile
import unittest

from lab.agents.lite.tools import tree_digest
from lab.mvp import seat_phase
from lab.mvp.seat_phase import (BGA_FILES, DEFAULT_DEV_CASES, SeatPhaseError, base_files, bundle_digest, goal,
                                identities, run_seat_phase)

ID = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}\Z")
DOCKER = os.environ.get("MVP_SEAT_DOCKER") == "1"


def deps():
    return Path(os.environ["SEAT_LINUX_DEPS"]) if os.environ.get("SEAT_LINUX_DEPS") else None


class Offline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.parent = Path(tmp.name) / "my study.v1"
        self.parent.mkdir(mode=0o700)
        self.root = self.parent / "seat"

    def test_identities_and_card_text_fit_d3(self):
        ids = identities(self.root)
        for key in ("task_id", "peer_task", "review_id", "seat_id"):
            self.assertRegex(ids[key], ID)
        self.assertEqual(ids, identities(self.root))
        self.assertNotEqual(ids["task_id"], identities(self.parent / "other")["task_id"])
        self.assertLessEqual(len(goal(list(DEFAULT_DEV_CASES), {"pop_size": 40, "max_iter": 100,
                                                                "decoder": "faithful"})), 500)

    def test_default_cases_are_in_the_holdout_rule_family(self):
        from lab.daemon.catalogs import GEN_CATALOG, GEN_RULE, visible_catalogs
        from lab.holdout.derivation import pilot_plan
        self.assertEqual(GEN_RULE, pilot_plan()["rules_id"])
        [cat] = visible_catalogs([{"kind": "dataset", "digest": GEN_CATALOG}])
        names = {row["name"] for row in cat["instances"]}
        self.assertTrue(set(DEFAULT_DEV_CASES) <= names)
        strata = {(s["n"], s["m"]) for s in pilot_plan()["strata"]}
        for case in DEFAULT_DEV_CASES:
            n, m = (int(x[1:]) for x in case.split("_")[:2])
            self.assertIn((n, m), strata)

    def test_base_digest_is_the_seeded_workspace_bundle(self):
        work = self.parent / "work"
        for rel, raw in base_files().items():
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            (work / rel).write_bytes(raw)
        from lab.agents.lite.tools import walk_tree
        self.assertEqual(sorted(base_files()), sorted(BGA_FILES))
        self.assertEqual(bundle_digest(base_files()), tree_digest(walk_tree(work)))

    def test_interrupted_real_phase_is_not_rerun(self):
        deps_dir = self.parent / "deps"
        (deps_dir / "jsonschema").mkdir(parents=True)
        (deps_dir / "psutil").mkdir()
        self.root.mkdir(mode=0o700)
        (self.root / seat_phase.STARTED).write_text(json.dumps({"real": True, "state_volume": "v"}))
        for real in (False, True):
            with self.assertRaisesRegex(SeatPhaseError, "did not finish"):
                run_seat_phase(self.root, real=real, linux_deps=deps_dir, dev_cases=None)
        self.assertTrue((self.root / seat_phase.STARTED).exists())
        (self.root / "foreign.txt").write_text("x")
        with self.assertRaisesRegex(SeatPhaseError, "not from a seat phase"):
            run_seat_phase(self.root, real=False, linux_deps=deps_dir, dev_cases=None)

    def test_missing_linux_deps_is_a_clear_error(self):
        with self.assertRaisesRegex(SeatPhaseError, "Linux seat dependencies"):
            run_seat_phase(self.root, real=False, linux_deps=self.parent / "none", dev_cases=None)
        self.assertFalse(self.root.exists())

    def test_stored_result_is_reverified_on_reload(self):
        files = dict(base_files())
        files["solvers/bga/bga.py"] += b"\n# edited\n"
        self.root.mkdir(mode=0o700)
        stored = {"accepted": True, "freeze": {"artifact": bundle_digest(files)}, "base_digest": bundle_digest(base_files()),
                  "artifact": {"files": {k: base64.b64encode(v).decode() for k, v in files.items()},
                               "entry": seat_phase.ENTRY, "params": {}}, "usage": {}, "events": []}
        (self.root / seat_phase.RESULT).write_text(json.dumps(stored))
        out = run_seat_phase(self.root, real=False, linux_deps=None, dev_cases=None)
        self.assertEqual(out["artifact"]["files"], files)
        stored["artifact"]["files"]["solvers/bga/bga.py"] = base64.b64encode(b"tampered").decode()
        (self.root / seat_phase.RESULT).write_text(json.dumps(stored))
        with self.assertRaisesRegex(SeatPhaseError, "no longer reproduces"):
            run_seat_phase(self.root, real=False, linux_deps=None, dev_cases=None)


@unittest.skipUnless(DOCKER, "set MVP_SEAT_DOCKER=1 (and SEAT_LINUX_DEPS) for the Docker seat phase")
class FakeSeatPhase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="mvp-seat-")
        parent = Path(cls.tmp.name) / "ci-study"
        parent.mkdir(mode=0o700)
        cls.root = parent / "seat"
        cls.out = run_seat_phase(cls.root, real=False, linux_deps=deps(), dev_cases=None)
        cls.evidence = json.loads((cls.root / seat_phase.EVIDENCE).read_bytes())

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_accepted_artifact_is_the_frozen_bundle_and_differs_from_base(self):
        out = self.out
        self.assertTrue(out["accepted"])
        files = out["artifact"]["files"]
        self.assertEqual(sorted(files), sorted(BGA_FILES))
        self.assertEqual(bundle_digest(files), out["freeze"]["artifact"])
        self.assertEqual(out["artifact"]["bundle"], out["freeze"]["artifact"])
        self.assertEqual(out["base_digest"], bundle_digest(base_files()))
        self.assertNotEqual(out["freeze"]["artifact"], out["base_digest"])
        self.assertEqual(out["changed_files"], ["solvers/bga/bga.py"])
        self.assertIn(b"win = min((i1, i2, i3), key=lambda idx: fitness[idx])", files["solvers/bga/bga.py"])
        for rel, raw in base_files().items():
            if rel != "solvers/bga/bga.py":
                self.assertEqual(files[rel], raw)
        self.assertEqual(out["artifact"]["entry"], ["python3", "-B", "-m", "solvers.bga", "--mode", "oneshot"])
        self.assertEqual(out["artifact"]["params"], {"pop_size": 10, "max_iter": 10, "decoder": "faithful"})
        # The auditor read and accepted exactly this receipt.
        self.assertEqual(self.evidence["verified"]["frozen"], out["freeze"]["artifact"])
        self.assertEqual(self.evidence["decision"]["state"], "accepted")

    def test_every_dev_case_valid_on_the_frozen_code(self):
        self.assertEqual(sorted(r["case"] for r in self.out["dev_results"]), sorted(DEFAULT_DEV_CASES))
        self.assertTrue(all(type(r["objective"]) is int and r["objective"] > 0 for r in self.out["dev_results"]))

    def test_seat_write_outside_workspace_was_refused_in_the_container(self):
        turns = [r for r in self.evidence["trace"] if r["event"] == "turn"]
        escape = [r for r in turns if r.get("tool") == "write"]
        self.assertEqual([(r["path"], r["ok"], r["error"]) for r in escape], [("../outside.py", False, "invalid_path")])
        self.assertEqual([r.get("verb") or r["tool"] for r in turns],
                         ["task.ack", "input.list", "write", "search", "read", "edit",
                          "dev.run", "dev.result", "freeze", "task.done"])
        self.assertTrue(self.evidence["isolation"]["forbidden_paths_absent"])
        self.assertTrue(self.evidence["isolation"]["readonly_inputs_and_application"])

    def test_usage_events_and_rerun(self):
        out = self.out
        rows = self.evidence["meter"]["rows"]
        self.assertEqual(out["usage"]["turns"], len(rows))
        self.assertEqual(out["usage"]["input_tokens"] + out["usage"]["output_tokens"],
                         sum(r["total_tokens"] for r in rows))
        self.assertLess(sum(r["total_tokens"] for r in rows), 200_000)
        chain = [(e["task_id"] == out["task_id"], e["to"]) for e in out["events"]]
        self.assertEqual([to for mine, to in chain if mine],
                         ["issued", "acknowledged", "in_progress", "delivered", "accepted"])
        self.assertTrue(all(r["provider_secret_scan"] == "passed" for r in self.evidence["key_audit"].values()))
        self.assertTrue((self.root / seat_phase.EXPORT).stat().st_size > 0)
        self.assertFalse((self.root / seat_phase.STARTED).exists())
        # A rerun reloads and re-verifies; it starts no containers and spends nothing.
        again = run_seat_phase(self.root, real=False, linux_deps=None, dev_cases=None)
        self.assertEqual(again, out)


if __name__ == "__main__":
    unittest.main()
