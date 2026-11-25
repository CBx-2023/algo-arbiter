"""Small Docker adapter regressions: ownership decisions and broker reconnection."""

import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

from lab.runner.backend import BackendError
from lab.runner.docker_backend import DockerBackend, _remove_owned

ROOT = Path(__file__).resolve().parents[3]
CASE = ROOT / "spec/schema-v3/examples/cases/g11-none"


class DockerAdapterTests(unittest.TestCase):
    def test_orphan_cleanup_requires_exact_lease_and_full_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            attempt = Path(tmp)
            ctl = attempt / ".docker"
            ctl.mkdir()
            lease = "test-identity"
            (ctl / "request.json").write_text(json.dumps({"lease": lease}))
            (ctl / "state.json").write_text(
                json.dumps({"container_id": "full-id", "image": "image-id"})
            )
            (attempt / "manifest.json").write_text(
                json.dumps({"run_id": "r1", "attempt": 1})
            )
            labels = {
                "sapper_lab.lease": hashlib.sha256(lease.encode()).hexdigest(),
                "sapper_lab.run": "r1",
                "sapper_lab.attempt": "1",
            }
            info = {"Id": "full-id", "Image": "image-id", "Config": {"Labels": labels}}
            for changed in (
                {"Id": "a-different-id"},
                {"Image": "a-different-image"},
                {"Config": {"Labels": dict(labels, **{"sapper_lab.lease": "foreign"})}},
            ):
                with self.subTest(changed=changed):
                    client = Mock()
                    client.inspect_container.return_value = dict(info, **changed)
                    with self.assertRaisesRegex(BackendError, "identity mismatch"):
                        _remove_owned(attempt, client)
                    client.remove_container.assert_not_called()

    def test_second_controller_adopts_run_and_reads_renamed_file_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for path in ("work", "input/resources", "output/candidates"):
                (folder / path).mkdir(parents=True)
            for name in ("instance.json", "rules.json"):
                (folder / "input" / name).write_bytes((CASE / name).read_bytes())
            (folder / "input/params.json").write_text("{}")
            (folder / "work/solver.py").write_text(
                "from pathlib import Path\nimport time\n"
                "p=Path('/output/candidates')\n"
                "(p/'plain.json').write_bytes(b'not published')\n"
                "(p/'.tmp').write_bytes(b'published')\n"
                "(p/'.tmp').rename(p/'good.json')\n"
                "time.sleep(8)\n"
            )
            entry = ["python3", "solver.py"]
            manifest = {
                "run_id": "r-unit",
                "attempt": 1,
                "deadline_ms": time.time_ns() // 1000000 + 3000,
                "artifact": {"entry": entry, "resources": []},
                "protocol": {
                    "max_candidate_bytes": 2048,
                    "max_total_candidate_bytes": 8192,
                },
                "threads": 1,
                "budget": {"threads": 1, "mem_mib": 128, "cpu_seconds": 8},
            }
            (folder / "manifest.json").write_text(json.dumps(manifest))
            b = DockerBackend()
            b.launch(folder, entry, {})
            try:
                cid = json.loads((folder / ".docker/state.json").read_bytes())[
                    "container_id"
                ]
                # A fresh Runner controller repeats the same launch request.
                b = DockerBackend()
                b.launch(folder, entry, {})
                self.assertEqual(
                    cid,
                    json.loads((folder / ".docker/state.json").read_bytes())[
                        "container_id"
                    ],
                )
                until = time.monotonic() + 2
                while "candidates/good.json" not in b.snapshot(folder, "anytime"):
                    if time.monotonic() >= until:
                        self.fail("live rename did not arrive")
                    time.sleep(0.01)
                self.assertNotIn("candidates/plain.json", b.snapshot(folder, "anytime"))
                self.assertEqual(
                    b.read_candidate(folder, "candidates/good.json", 2048),
                    (b"published", 9, 9, True),
                )
                b.pause(folder)
                self.assertTrue(b.confirm_paused(folder))
                self.assertEqual(
                    b.snapshot(folder, "anytime"), ["candidates/good.json"]
                )
                self.assertIn("candidates/plain.json", b.snapshot_rejections(folder))
                self.assertIn(
                    {"path": "candidates/plain.json", "reason": "direct_final_name"},
                    b.snapshot_diagnostics(folder),
                )
                self.assertTrue((folder / "output/candidates/plain.json").is_file())
                self.assertFalse(
                    (folder / ".docker/snapshot/candidates/plain.json").exists()
                )
                use = b.usage(folder)
                self.assertEqual(use["container_id"], cid)
                self.assertGreaterEqual(
                    use["confirmed_monotonic_ns"], use["pause_requested_monotonic_ns"]
                )
            finally:
                b.kill(folder)
            self.assertIsNotNone(b.poll(folder))
