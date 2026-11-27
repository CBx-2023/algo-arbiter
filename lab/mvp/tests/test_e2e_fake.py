"""End-to-end MVP acceptance (docs/design/MVP.md §5) through the real CLI: `lab mvp run --fake` with Docker seat containers,
real holdout derivation, Runner+DockerBackend evaluation and Referee judging. Runs only with MVP_SEAT_DOCKER=1 and
SEAT_LINUX_DEPS set (ci/check.sh provides both)."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import shutil
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ENABLED = os.environ.get("MVP_SEAT_DOCKER") == "1" and os.environ.get("SEAT_LINUX_DEPS")
CONCLUSIONS = {"supported", "not_supported", "inconclusive"}


def cli(*args):
    return [sys.executable, "-B", "-u", "-m", "lab.cli", "mvp", *args]


@unittest.skipUnless(ENABLED, "needs MVP_SEAT_DOCKER=1 and SEAT_LINUX_DEPS (Docker seat containers)")
class FakeStudyEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mvp-e2e-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.use("pi")

    def use(self, harness):
        self.harness = harness
        self.study = f"mvp-ci-{harness}-" + uuid.uuid4().hex[:8]
        self.root = self.tmp / self.study
        self.args = ["run", "--fake", "--harness", harness, "--study", self.study, "--root", str(self.root),
                     "--linux-deps", os.environ["SEAT_LINUX_DEPS"]]

    def finish(self):
        done = subprocess.run(cli(*self.args), cwd=ROOT, capture_output=True, text=True, timeout=1200)
        self.assertEqual(done.returncode, 0, done.stdout[-2000:] + done.stderr[-2000:])
        return json.loads(done.stdout.strip().splitlines()[-1])

    def check_outcome(self, out):
        self.assertIn(out["conclusion"], CONCLUSIONS)                    # the scripted seat always delivers
        report = json.loads(Path(out["json"]).read_text())
        self.assertTrue(report["seat"]["accepted"])
        self.assertTrue(report["code_change"]["files_changed"])           # the candidate really is edited code
        self.assertEqual(len(report["evaluation"]["pairs"]), 27)
        release = self.root / "release" / f"{self.study}-holdout-release.json"
        public = self.tmp / "published.json"
        public.write_bytes(release.read_bytes())                          # verify from a copy, outside the study root
        v = subprocess.run(cli("verify", "--release", str(public), "--preregistration",
                               report["holdout_preregistration"]), cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(v.returncode, 0, v.stderr)
        self.assertEqual(json.loads(v.stdout)["batch"], report["holdout"]["batch"])
        doc = json.loads(release.read_bytes())
        needles = [e["instance"][7:].encode() for e in doc["manifest"]["entries"]] + [doc["salt_hex"].encode()]
        for dp, _, files in os.walk(self.root / "seat"):
            for f in files:
                raw = (Path(dp) / f).read_bytes()
                self.assertFalse(any(n in raw for n in needles), f"seat-side file {f} contains holdout data")
        return report

    def test_fake_study_runs_end_to_end_and_verifies_offline(self):
        for harness in ("pi", "lite"):
            with self.subTest(harness=harness):
                self.use(harness)
                report = self.check_outcome(self.finish())
                doc = json.loads((self.root / "study.json").read_bytes())
                self.assertEqual(doc["seat"]["harness"], harness)
                self.assertEqual(report["seat"]["accepted"], True)

    def test_sigkill_after_derivation_resumes_without_redoing_seat_or_redrawing(self):
        proc = subprocess.Popen(cli(*self.args), cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, start_new_session=True)
        try:
            for line in proc.stdout:
                if line.startswith("[mvp] holdout derived"):
                    break
            else:
                self.fail("study ended before deriving the holdout")
        finally:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=30)
        from lab.mvp.study import StudyRoot
        sr = StudyRoot(self.root)
        seat, derived = sr.stage("seat"), sr.stage("derived")
        self.assertIsNotNone(derived)
        self.assertIsNone(sr.stage("concluded"))
        report = self.check_outcome(self.finish())
        sr = StudyRoot(self.root)
        self.assertEqual(sr.stage("seat"), seat)
        self.assertEqual(sr.stage("derived"), derived)
        self.assertEqual(report["holdout"]["batch"], derived["batch"])


if __name__ == "__main__":
    unittest.main()
