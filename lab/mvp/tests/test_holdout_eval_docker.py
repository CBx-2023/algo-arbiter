"""MVP-B end to end with real Runner + DockerBackend on the nine-instance n=6 pilot holdout."""
from collections import Counter
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from lab.holdout.derivation import pilot_plan
from lab.holdout.service import Holdout
from lab.ledger import Ledger
from lab.mvp.holdout_eval import (BGA_PARAMS_FAKE, BUDGET_FAKE, RULE, bga_baseline, decide,
                                  run_holdout_comparison)
from lab.sandbox import DockerClient

ROOT = Path(__file__).resolve().parents[3]
CHILD = """
import json, sys
from pathlib import Path
from lab.mvp.holdout_eval import BUDGET_FAKE, bga_baseline, run_holdout_comparison
result = run_holdout_comparison(Path(sys.argv[1]), sys.argv[2], bga_baseline(), bga_baseline(), budget=BUDGET_FAKE)
print(json.dumps({"pairs": len(result["pairs"])}))
"""
# Deliberately broken: crashes on about half of the instances, writes an invalid schedule on the rest.
BROKEN = b"""import hashlib, os, sys
raw = open('/input/instance.json', 'rb').read()
if hashlib.sha256(raw).digest()[0] % 2:
    sys.exit(3)
with open('/output/.solution.json.tmp', 'w') as f:
    f.write('{"schema": "not-a-schedule"}')
os.replace('/output/.solution.json.tmp', '/output/solution.json')
"""


def repo_state():
    out = subprocess.run(["git", "status", "--porcelain", "--ignored", "--untracked-files=all"],
                         cwd=ROOT, capture_output=True, check=True).stdout
    return out


class HoldoutEvalDockerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp", prefix="mvpb-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.authority = self.base / "holdout"
        self.log = self.base / "child.log"

    def derive(self, study):
        service = Holdout(self.authority)
        reg = service.preregister(study, f"MVP-B test claim for {study}", pilot_plan())
        service.approve(study, "derive", reg["preregistration"], f"Approval-{study}",
                        time.time_ns() // 1_000_000 + 600_000)
        derived = service.derive(study)
        self.assertEqual(derived["count"], 9)
        return service.runner_path(study)

    def lines(self, runner_root, stream):
        path = runner_root / "ledger/streams" / (stream + ".jsonl")
        try:
            return path.read_bytes().count(b"\n")
        except FileNotFoundError:
            return 0

    def kill_child_when(self, runner_root, study, stream, count):
        """Start a comparison driver in a child and SIGKILL it once `stream` has `count` records."""
        with self.log.open("ab") as log, subprocess.Popen(
                [sys.executable, "-B", "-c", CHILD, str(self.authority), study],
                cwd=ROOT, stdout=log, stderr=subprocess.STDOUT) as child:
            try:
                deadline = time.monotonic() + 240
                while self.lines(runner_root, stream) < count:
                    self.assertIsNone(child.poll(), f"driver ended before {count} {stream}")
                    self.assertLess(time.monotonic(), deadline, "driver made no progress")
                    time.sleep(0.02)
                child.send_signal(signal.SIGKILL)
                self.assertEqual(child.wait(timeout=30), -signal.SIGKILL)
            finally:
                if child.poll() is None:
                    child.kill()

    def assert_no_duplicates(self, runner_root, result):
        ledger = Ledger(runner_root / "ledger")
        rids = {p[arm]["run_id"] for p in result["pairs"] for arm in ("candidate", "baseline")}
        self.assertEqual(len(rids), 54, "candidate and baseline must be distinct runs")
        for stream in ("attempt-plans", "run-outcomes", "attempt-close", "selections", "runner-finished"):
            keys = Counter((r["run_id"], r["attempt"]) for r in ledger.records(stream))
            self.assertEqual(max(keys.values()), 1, stream)
            self.assertEqual({rid for rid, _ in keys}, rids, stream)
        verdicts = Counter((v["run_id"], v["attempt"], v["candidate_seq"]) for v in ledger.records("verdicts"))
        self.assertEqual(max(verdicts.values()), 1)
        outcomes = {(r["run_id"], r["attempt"]): r["state"] for r in ledger.records("run-outcomes")}
        for rid, attempt in outcomes:
            self.assertLessEqual(attempt, 2)
            if attempt == 2:
                self.assertEqual(outcomes[(rid, 1)], "infra_failure", "attempt 2 only after infra_failure")
        self.assertEqual(len(ledger.records("jobs")), 2)
        self.assertEqual(len(ledger.records("runs")), 54)
        return ledger

    def test_lifecycle_identical_bga_sigkill_rerun_and_containment(self):
        before = repo_state()
        runner_root = self.derive("Identical")
        # SIGKILL while runs are in flight, then again while judging; then finish in-process.
        self.kill_child_when(runner_root, "Identical", "run-outcomes", 8)
        self.kill_child_when(runner_root, "Identical", "selections", 5)
        result = run_holdout_comparison(self.authority, "Identical", bga_baseline(), bga_baseline(),
                                        budget=BUDGET_FAKE)
        heads = Ledger(runner_root / "ledger").verify()
        again = run_holdout_comparison(self.authority, "Identical", bga_baseline(), bga_baseline(),
                                       budget=BUDGET_FAKE)
        self.assertEqual(again, result, "rerun after completion changed the result")
        self.assertEqual(Ledger(runner_root / "ledger").verify(), heads, "rerun appended records")
        text = json.dumps(result, allow_nan=False)
        ledger = self.assert_no_duplicates(runner_root, result)

        self.assertEqual(result["infra_failures"], [])
        self.assertEqual(len(result["pairs"]), 27)
        for pair in result["pairs"]:
            c, b = pair["candidate"], pair["baseline"]
            self.assertEqual((c["status"], b["status"]), ("valid", "valid"))
            self.assertTrue(c["verdict"].startswith("sha256:") and c["verdict"] != b["verdict"])
            self.assertEqual(c["objective"], b["objective"], "same BGA, same seed, same instance")
            self.assertEqual(pair["delta"], 0)
        self.assertEqual(result["runs"]["candidate"]["params"], {**BGA_PARAMS_FAKE, "mode": "oneshot"})
        decision = decide(result, RULE)
        json.dumps(decision, allow_nan=False)
        self.assertEqual((decision["conclusion"], decision["ties"], decision["p_value"]), ("not_supported", 27, 1.0))

        # Containment: the repository is untouched, and no holdout instance bytes appear in the
        # driver logs or the result. Docker leaves no container and no broker socket behind.
        self.assertEqual(repo_state(), before)
        logged = self.log.read_bytes()
        for row in ledger.records("registered"):
            raw = ledger.get(row["instance"])
            instance = json.loads(raw)
            for needle in (raw, json.dumps(instance).encode(), json.dumps(instance["jobs"]).encode()):
                self.assertNotIn(needle, logged)
                self.assertNotIn(needle.decode(), text)
        rids = {p[arm]["run_id"] for p in result["pairs"] for arm in ("candidate", "baseline")}
        containers = DockerClient()._request("GET", "/containers/json", params={
            "all": "true", "filters": json.dumps({"label": ["sapper_lab.managed=true"]})})
        self.assertFalse([c for c in containers if (c.get("Labels") or {}).get("sapper_lab.run") in rids])
        for request in (runner_root / "attempts").glob("*/*/.docker/request.json"):
            self.assertFalse(Path(json.loads(request.read_bytes())["socket"]).parent.exists())
        self.assertTrue(runner_root.is_relative_to(self.authority))

    def test_broken_candidate_counts_against_it(self):
        self.derive("Broken")
        broken = {"files": {"broken/__init__.py": b"", "broken/__main__.py": BROKEN},
                  "entry": ["python3", "-B", "-m", "broken"], "params": {}}
        result = run_holdout_comparison(self.authority, "Broken", broken, bga_baseline(), budget=BUDGET_FAKE)
        json.dumps(result, allow_nan=False)
        self.assertEqual(result["infra_failures"], [])
        outcomes = Counter()
        for pair in result["pairs"]:
            c = pair["candidate"]
            self.assertEqual(c["status"], "algorithm_failure")
            self.assertIsNone(c["objective"])
            self.assertEqual(pair["baseline"]["status"], "valid")
            self.assertEqual(pair["delta"], "+inf")
            outcomes[c["runner_state"], c["selection_outcome"], c.get("verdict_status")] += 1
        # Both failure modes reached the referee path that counts them.
        self.assertTrue(set(outcomes) <= {("crashed", "no_submission", None),
                                          ("completed", "no_valid_candidate", "invalid_format")}, outcomes)
        decision = decide(result, RULE)
        self.assertEqual((decision["conclusion"], decision["losses"], decision["median_delta"],
                          decision["candidate_failures"]), ("not_supported", 27, "+inf", 27))

    def test_more_iterations_is_no_worse(self):
        self.derive("Better")
        weak = bga_baseline({**BGA_PARAMS_FAKE, "max_iter": 0})
        strong = bga_baseline({**BGA_PARAMS_FAKE, "max_iter": 20})
        result = run_holdout_comparison(self.authority, "Better", strong, weak, budget=BUDGET_FAKE)
        self.assertEqual(result["infra_failures"], [])
        # Same seed and population: the initial population is identical and BGA keeps the best
        # ever decoded, so more iterations can never be worse on any pair.
        for pair in result["pairs"]:
            self.assertEqual((pair["candidate"]["status"], pair["baseline"]["status"]), ("valid", "valid"))
            self.assertIsInstance(pair["delta"], int)
            self.assertLessEqual(pair["delta"], 0)
        decision = decide(result, RULE)
        self.assertLessEqual(decision["median_delta"], 0)
        self.assertEqual(decision["losses"], 0)
        # How many pairs improve depends on the freshly salted batch, so `supported` is not
        # deterministic here; check that the conclusion follows the rule.
        expected = "supported" if decision["p_value"] < 0.05 and decision["median_delta"] < 0 else "not_supported"
        self.assertEqual(decision["conclusion"], expected)


if __name__ == "__main__":
    unittest.main()
