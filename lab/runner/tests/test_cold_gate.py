"""A prepared Docker lease has no authority to run the solver until manifest activation."""

import json
from pathlib import Path
import tempfile
import time
import unittest

from lab.runner.backend import BackendError
from lab.runner.docker_backend import DockerBackend
from lab.runner.intake import SPEC_DIR


class ColdGateTest(unittest.TestCase):
    def test_adopt_prepared_lease_do_not_execute_early_or_twice(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            for name in ("input/resources", "output/candidates", "work"):
                (folder / name).mkdir(parents=True)
            for name in ("instance.json", "rules.json"):
                (folder / "input" / name).write_bytes(
                    (SPEC_DIR / "examples/cases/g11-none" / name).read_bytes()
                )
            (folder / "input/params.json").write_text("{}")
            (folder / "work/run.py").write_text(
                "from pathlib import Path\n"
                "import os\n"
                "with Path('/output/.solver-starts').open('a') as f:\n"
                " f.write(os.environ['LAB_DEADLINE_MS']+'\\n')\n"
            )
            entry = ["python3", "run.py"]
            prepared = {
                "run_id": "gate-test",
                "attempt": 1,
                "artifact": {"entry": entry, "resources": []},
                "budget": {"threads": 1, "cpu_seconds": 5, "mem_mib": 128},
                "protocol": {
                    "max_candidate_bytes": 2048,
                    "max_total_candidate_bytes": 8192,
                },
            }
            backend = DockerBackend()
            total = time.monotonic_ns() + 12_000_000_000
            backend.prepare(folder, prepared, total)
            try:
                state = folder / ".docker/state.json"
                cid = json.loads(state.read_bytes())["container_id"]
                backend = DockerBackend()
                backend.prepare(folder, prepared, total)
                self.assertEqual(json.loads(state.read_bytes())["container_id"], cid)
                ran = folder / "output/.solver-starts"
                time.sleep(0.1)
                self.assertFalse(ran.exists())
                self.assertFalse(backend.activated(folder))
                deadline = time.time_ns() // 1_000_000 + 3000
                manifest = {**prepared, "deadline_ms": deadline, "threads": 1}
                final = folder / "manifest.json"
                final.write_text(json.dumps({**manifest, "run_id": "different"}))
                env = {
                    "LAB_DEADLINE_MONOTONIC_NS": str(
                        time.monotonic_ns() + 3_000_000_000
                    )
                }
                with self.assertRaisesRegex(BackendError, "disagrees"):
                    backend.launch(folder, entry, env)
                self.assertFalse(ran.exists())
                final.write_text(json.dumps(manifest))
                backend.launch(folder, entry, env)
                backend.launch(folder, entry, env)
                until = time.monotonic() + 2
                while not ran.exists() and time.monotonic() < until:
                    time.sleep(0.01)
                self.assertTrue(backend.activated(folder))
                self.assertEqual(ran.read_text().splitlines(), [str(deadline)])
                self.assertGreaterEqual(
                    backend.usage(folder)["container_wall_seconds"],
                    backend.usage(folder)["wall_seconds"],
                )
            finally:
                backend.kill(folder)


class ColdRecoveryTest(unittest.TestCase):
    def test_controller_killed_while_prepared_recovers_same_gate(self):
        import os
        import signal
        import subprocess
        import sys
        from lab.runner import Runner

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            runner = Runner(root, DockerBackend())
            case = SPEC_DIR / "examples/cases/g11-none"
            instance, rules = [
                json.loads((case / (k + ".json")).read_bytes())
                for k in ("instance", "rules")
            ]
            iid, rules_id = runner.register(instance, rules)
            spec = json.loads((SPEC_DIR / "examples/runtime/runspec.json").read_bytes())
            bundle = runner.bundle(
                {
                    "start.py": b"from pathlib import Path\nwith Path('/output/.starts').open('a') as f: f.write('started\\n')\n"
                }
            )
            spec.update(
                instances=[iid],
                rules=rules_id,
                seeds=[1],
                package=runner.ledger.put(b"test"),
                artifact=dict(
                    entry=["python3", "start.py"], resources=[], bundle=bundle
                ),
            )
            spec["budget"].update(
                wall_seconds=3, total_wall_seconds=12, counted_phases=["solve"]
            )
            spec["protocol"].update(close_tolerance_ms=150)
            (rid,) = runner.submit(spec)["new"]
            folder = root / "attempts" / rid / "1"
            interrupt = """
import os, signal, sys
from pathlib import Path
from lab.runner import Runner
from lab.runner.docker_backend import DockerBackend
class Lost(Runner):
    def _at(self, stage):
        if stage=='before_manifest_seal':
            os.kill(os.getpid(),signal.SIGKILL)
Lost(Path(sys.argv[1]),DockerBackend()).run(sys.argv[2])
"""
            try:
                proc = subprocess.run(
                    [sys.executable, "-B", "-c", interrupt, str(root), rid],
                    cwd=Path(__file__).resolve().parents[3],
                    capture_output=True,
                    timeout=15,
                )
                self.assertEqual(proc.returncode, -signal.SIGKILL, proc.stderr.decode())
                state = folder / ".docker/state.json"
                cid = json.loads(state.read_bytes())["container_id"]
                original = runner.ledger.records("attempt-plans")[0]
                time.sleep(0.08)
                self.assertFalse((folder / "output/.starts").exists())
                self.assertEqual(runner.ledger.records("manifests"), [])
                new = Runner(root, DockerBackend())
                (outcome,) = new.recover()
                self.assertEqual(outcome["state"], "completed", outcome)
                self.assertEqual(outcome["usage"]["container_id"], cid)
                self.assertEqual(
                    (folder / "output/.starts").read_text().splitlines(), ["started"]
                )
                (sealed,) = runner.ledger.records("manifests")
                self.assertLessEqual(
                    sealed["deadline_ms"], original["total_deadline_ms"]
                )
                self.assertEqual(new.recover(), [])
            finally:
                if (folder / ".docker/state.json").exists():
                    DockerBackend().kill(folder)
