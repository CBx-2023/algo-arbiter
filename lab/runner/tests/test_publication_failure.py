"""A failed final publication drain invalidates the attempt, even across controller loss."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))  # test-only broker entry also runs with python -I
from lab.runner import Runner
from lab.runner import backend as local, docker_backend as docker, publication
from lab.runner.intake import SPEC_DIR


CAUSE = "injected final publication barrier timeout"


class FailingFinalDrain(publication.PublicationWatch):
    """Use the real native watcher from launch through final confirmation."""
    def __init__(self, folder):
        super().__init__(folder)
        events = self.monitor.events

        failed_once = False
        def fail_on_final(flush):
            nonlocal failed_once
            if flush and not failed_once:
                failed_once = True
                raise RuntimeError(CAUSE)
            return events(flush)

        self.monitor.events = fail_on_final


def controller(root, run_id, kind, interrupt):
    # Inject only in this test's detached broker; the production launch contract
    # and the solver environment contain no fault-injection switch.
    real_popen = subprocess.Popen
    def start(args, *a, **kw):
        if (isinstance(args, list) and len(args) == 4 and args[1] == "-IB"
                and args[2] == str(Path((docker if kind == "docker" else local).__file__).resolve())):
            args = [args[0], "-IB", __file__, "fault-broker", kind, args[3]]
        return real_popen(args, *a, **kw)

    class LostController(Runner):
        def _publish(self, rows):
            if interrupt and any(stream == "run-outcomes" for stream, *_ in rows):
                os.kill(os.getpid(), signal.SIGKILL)
            super()._publish(rows)

    with patch.object(subprocess, "Popen", side_effect=start):
        runner = LostController(root, docker.DockerBackend() if kind == "docker" else local.LocalProcessBackend())
        outcome = runner.run(run_id)
        assert outcome["state"] == "infra_failure", outcome


class PublicationFailureTests(unittest.TestCase):
    def exercise(self, kind, interrupt):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backend = docker.DockerBackend() if kind == "docker" else local.LocalProcessBackend()
            runner = Runner(root, backend)
            case = SPEC_DIR / "examples/cases/g11-none"
            instance, rules = [json.loads((case / (s+".json")).read_bytes()) for s in ("instance","rules")]
            iid, rules_id = runner.register(instance, rules)
            spec = json.loads((SPEC_DIR / "examples/runtime/runspec.json").read_bytes())
            source = textwrap.dedent("""
                import os, time
                from pathlib import Path
                out = Path(os.environ["LAB_OUTPUT"]) / "candidates"
                (out / ".incomplete").write_bytes(Path("solution-fixture").read_bytes())
                os.replace(out / ".incomplete", out / "1.json")
                time.sleep(0.45)
            """)
            bundle = runner.bundle({"short.py":source.encode(),"solution-fixture":(case/"schedule.json").read_bytes()})
            spec.update(instances=[iid], rules=rules_id, seeds=[3], package=runner.ledger.put(b"barrier-test"))
            spec["budget"].update(wall_seconds=4, total_wall_seconds=4)
            entry = "python3" if kind == "docker" else sys.executable
            spec["artifact"] = dict(bundle=bundle, entry=[entry,"short.py"], resources=[])
            rid, = runner.submit(spec)["new"]

            proc = subprocess.run([sys.executable, "-IB", __file__, "controller", kind,
                                   str(root), rid, str(int(interrupt))], capture_output=True, timeout=20)
            self.assertEqual(proc.returncode, -signal.SIGKILL if interrupt else 0, proc.stderr.decode())
            original, = runner.ledger.records("manifests")
            if interrupt:
                self.assertEqual(runner.ledger.records("run-outcomes"), [])
            runner.recover()
            outcome, = runner.ledger.records("run-outcomes")
            self.assertEqual(outcome["state"], "infra_failure")
            self.assertIn("publication barrier", outcome["detail"])
            self.assertIn(CAUSE, outcome["detail"])
            self.assertEqual(runner.ledger.records("manifests"), [original])
            for stream in ("attempt-close","selections","verdicts"):
                self.assertEqual(runner.ledger.records(stream), [], stream)
            self.assertEqual(runner.ledger.records("runner-finished"), [{"run_id":rid,"attempt":1}])
            self.assertEqual(runner.run(rid), outcome)
            self.assertEqual(runner.recover(), [])

    def test_local_broker_final_drain_error_records_and_cleans(self):
        self.exercise("local", False)

    def test_docker_final_drain_error_survives_runner_loss(self):
        self.exercise("docker", True)


if __name__ == "__main__":
    role, kind, *parameters = sys.argv[1:]
    if role == "fault-broker":
        folder = Path(parameters[0])
        if kind == "local":
            publication.PublicationWatch = FailingFinalDrain
            local._supervise(folder)
        else:
            docker.PublicationWatch = FailingFinalDrain
            docker._broker(folder)
    elif role == "controller":
        root, rid, interrupt = parameters
        controller(Path(root), rid, kind, bool(int(interrupt)))
