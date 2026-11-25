"""End-to-end WP8 tests. Only a disposable, trusted toy solver runs on the host."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from lab.ledger import Ledger
from lab.runner import Runner
from lab.runner.backend import BackendError, LocalProcessBackend

ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = ROOT / "spec/schema-v3/examples"
CASE = EXAMPLES / "cases/g11-none"
FIXTURE = (CASE / "schedule.json").read_bytes()

TOY = b"""\
import json
import os
from pathlib import Path
import time

params = json.loads((Path(os.environ['LAB_INPUT']) / 'params.json').read_text())['params']
# A second start in the same attempt must leave a visible failure.
with Path('solver-started').open('x') as f:
    f.write(str(os.getpid()))
if params['mode'] == 'cpu':
    limit = time.monotonic() + 5
    while time.monotonic() < limit:
        sum(i*i for i in range(1000))
else:
    obj = Path('golden.json').read_bytes()
    out = Path(os.environ['LAB_OUTPUT']) / 'candidates'
    out.mkdir(exist_ok=True)
    for name, payload in [('01.json', obj), ('02.json', obj), ('03.json', obj+b'\\n')]:
        tmp = out / ('.' + name + '.tmp')
        tmp.write_bytes(payload)
        os.replace(tmp, out / name)
        time.sleep(0.2)
    if params['mode'] == 'deadline':
        time.sleep(8)
"""


def setup_toy(root, mode, *, wall=2, cpu=5):
    runner = Runner(root)
    instance, rules = [json.loads((CASE / (name + ".json")).read_bytes())
                       for name in ("instance", "rules")]
    iid, rid = runner.register(instance, rules)
    spec = json.loads((EXAMPLES / "runtime/runspec.json").read_bytes())
    spec.update(instances=[iid], rules=rid, seeds=[7], params={"mode": mode},
                package=runner.ledger.put(b'{"name":"wp8-local-toy"}'))
    spec['artifact'] = {"bundle": runner.bundle({"solver.py": TOY, "golden.json": FIXTURE}),
                        "entry": [sys.executable, "solver.py"], "resources": []}
    spec["protocol"].update(min_interval_ms=0, close_tolerance_ms=1500)
    spec["budget"].update(wall_seconds=wall, total_wall_seconds=wall, cpu_seconds=cpu)
    result = runner.submit(spec)
    assert not result['errors'], result
    (run_id,) = result['new']
    return runner, run_id


class ExecutionTests(unittest.TestCase):
    def check_publication(self, ledger, run_id):
        receipts = ledger.records("receipts")
        self.assertEqual([r["status"] for r in receipts], ["accepted", "duplicate", "accepted"])
        self.assertEqual([r["seq"] for r in receipts], [1, 2, 3])
        self.assertEqual(len({r["capture_id"] for r in receipts}), 3)
        self.assertEqual(receipts[1]["duplicate_of_seq"], 1)
        for receipt, raw in zip(receipts, (FIXTURE, FIXTURE, FIXTURE + b"\n")):
            self.assertEqual(receipt["run_id"], run_id)
            self.assertEqual(receipt["raw_sha256"], "sha256:" + hashlib.sha256(raw).hexdigest())
            self.assertEqual(ledger.get(receipt["raw_sha256"]), raw)
        (manifest,) = ledger.records("manifests")
        (close,) = ledger.records("attempt-close")
        (outcome,) = ledger.records("run-outcomes")
        self.assertEqual(close["run_id"], run_id)
        self.assertEqual(manifest["run_id"], run_id)
        self.assertEqual(close["attempt"], manifest["attempt"])
        self.assertEqual(close["deadline_ms"], manifest["deadline_ms"])
        self.assertTrue(close["within_tolerance"], close)
        self.assertFalse(ledger.records("verdicts"))
        return close, outcome, receipts

    def test_real_candidates_wall_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner, run_id = setup_toy(Path(tmp), "deadline")
            runner.run(run_id)
            close, outcome, receipts = self.check_publication(runner.ledger, run_id)
            self.assertEqual(close["kind"], "deadline")
            self.assertEqual(outcome["state"], "timeout", outcome)
            self.assertEqual(outcome["reason"], "timeout")
            self.assertGreater(outcome["usage"]["wall_seconds"], 0)
            self.assertEqual(receipts[0]["basis"], "live_capture")

    def test_external_cpu_budget_kills_busy_solver(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner, run_id = setup_toy(Path(tmp), "cpu", wall=8, cpu=1)
            runner.run(run_id)
            (outcome,) = runner.ledger.records("run-outcomes")
            self.assertEqual(outcome["state"], "killed_budget", outcome)
            self.assertGreaterEqual(outcome["usage"]["cpu_seconds"], 1)
            self.assertEqual(runner.ledger.records("receipts"), [])

    def test_missing_freeze_confirmation_never_scores(self):
        class LostConfirmation(LocalProcessBackend):
            def confirm_paused(self, attempt_dir):
                raise BackendError("freeze acknowledgement lost")

        with tempfile.TemporaryDirectory() as tmp:
            _, run_id = setup_toy(Path(tmp), "deadline", wall=1)
            runner = Runner(tmp, backend=LostConfirmation())
            outcome = runner.run(run_id)
            self.assertEqual(outcome["state"], "infra_failure", outcome)
            self.assertEqual(runner.ledger.records("attempt-close"), [])
            self.assertEqual(runner.ledger.records("freeze-confirmations"), [])

    def crash_series(self, stage):
        for trial in range(10):
            with self.subTest(stage=stage, trial=trial), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                # Once per stage, wait beyond the original deadline before recovering.
                overdue = trial == 9
                _, run_id = setup_toy(root, "deadline" if overdue else "short")
                child = subprocess.run(
                    [sys.executable, "-B", "-m", "lab.runner.tests.test_execution",
                     tmp, run_id, stage],
                    cwd=ROOT, capture_output=True, timeout=12,
                )
                self.assertEqual(child.returncode, -signal.SIGKILL,
                                 child.stderr.decode(errors="replace"))
                ledger = Ledger(root / "ledger")
                (sealed,) = ledger.records("manifests")
                before = ledger.records("receipts")
                events = ledger.records("capture-events")
                if stage == "live_durable":
                    self.assertTrue(before)
                if stage == "capture_durable":
                    self.assertEqual(len(events), 1)
                    self.assertEqual(before, [])
                if overdue:
                    sleep_until = (sealed["deadline_ms"] + 40) / 1000
                    time.sleep(max(0, sleep_until - time.time()))

                restarted = Runner(root)
                restarted.recover()
                close, outcome, receipts = self.check_publication(restarted.ledger, run_id)
                self.assertEqual(sealed, restarted.ledger.records("manifests")[0])
                self.assertEqual(receipts[:len(before)], before)
                for row in events:
                    event = row["event"]
                    (receipt,) = [r for r in receipts if r["capture_id"] == event["capture_id"]]
                    self.assertEqual(receipt["raw_sha256"], event["raw_sha256"])
                self.assertEqual(close["kind"], "deadline" if overdue else "exit")
                self.assertEqual(outcome["state"], "timeout" if overdue else "completed", outcome)
                snapshot = restarted.ledger.verify()
                restarted.recover()
                self.assertEqual(restarted.ledger.verify(), snapshot)

    def test_runner_sigkill_after_launch(self):
        self.crash_series("launch_durable")

    def test_runner_sigkill_after_capture_before_receipt(self):
        self.crash_series("capture_durable")

    def test_runner_sigkill_after_live_receipt(self):
        self.crash_series("live_durable")


if __name__ == "__main__":
    _, l0, run_id, boundary = sys.argv

    class KilledRunner(Runner):
        def _at(self, stage):
            if stage == boundary:
                os.kill(os.getpid(), signal.SIGKILL)

    KilledRunner(l0).run(run_id)
    sys.exit("Runner finished without reaching the requested fault boundary")
