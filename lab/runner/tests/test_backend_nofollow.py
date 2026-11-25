"""Backend boundary contract on a disposable offline directory fixture.

The idle solver neither knows the sentinel path nor manipulates the mounted tree.
A trusted test hook substitutes the parent directory and injects one stale list entry
to exercise open-after-list as well as ordinary snapshot enumeration.
"""

import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lab.runner import Runner
from lab.runner.backend import LocalProcessBackend
from lab.runner.docker_backend import DockerBackend
from lab.runner.intake import SPEC_DIR


class SentinelRunner(Runner):
    def _at(self, stage):
        if stage == "launch_durable":
            out = self.root / "attempts" / self.run_id / "1" / "output/candidates"
            if self.substitute_parent:
                out.rmdir()  # only the empty directory in this disposable attempt
                out.symlink_to(self.sentinel_dir, target_is_directory=True)
            else:
                (out / "direct.json").write_bytes(self.direct_bytes)
                (out / "link.json").symlink_to(self.sentinel_dir / "listed.json")
                os.mkfifo(out / "pipe.json", mode=0o600)


class NoFollowContract(unittest.TestCase):
    def check_boundary(self, backend, interpreter, substitute_parent=True):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            sentinel_dir = root / "benign-fixture"
            sentinel_dir.mkdir()
            payload = secrets.token_bytes(48)
            (sentinel_dir / "listed.json").write_bytes(payload)
            sentinel_hash = hashlib.sha256(payload).hexdigest()
            runner = SentinelRunner(root / "private", backend)
            runner.sentinel_dir = sentinel_dir
            runner.substitute_parent = substitute_parent
            runner.direct_bytes = secrets.token_bytes(48)
            example = SPEC_DIR / "examples"
            load = lambda name: json.loads((example / name).read_bytes())
            iid, rule = runner.register(
                load("cases/g11-none/instance.json"), load("cases/g11-none/rules.json")
            )
            spec = load("runtime/runspec.json")
            spec.update(
                instances=[iid],
                rules=rule,
                seeds=[1],
                package=runner.ledger.put(b"offline-fixture"),
            )
            spec["protocol"].update(close_tolerance_ms=250)
            spec["budget"].update(wall_seconds=4, total_wall_seconds=4)
            spec["artifact"] = {
                "bundle": runner.bundle({"idle.py": b"import time\ntime.sleep(0.8)\n"}),
                "resources": [],
                "entry": [interpreter, "idle.py"],
            }
            (runner.run_id,) = runner.submit(spec)["new"]
            actual_list = backend.snapshot
            observed_lists = []

            def with_stale_entry(folder, mode):
                listed = actual_list(folder, mode)
                observed_lists.append(list(listed))
                return (
                    [*listed, "candidates/listed.json"] if substitute_parent else listed
                )

            with patch.object(backend, "snapshot", side_effect=with_stale_entry):
                result = runner.run(runner.run_id)
            self.assertEqual(result["state"], "completed", result)
            self.assertTrue(observed_lists)
            self.assertTrue(
                all("candidates/listed.json" not in names for names in observed_lists)
            )
            receipts = runner.ledger.records("receipts")
            self.assertEqual(
                [(r["status"], r["raw_sha256"]) for r in receipts],
                [("unreadable", None)] if substitute_parent else [],
            )
            self.assertFalse(
                (runner.ledger.objects / sentinel_hash).exists(), "fixture reached CAS"
            )
            self.assertEqual((sentinel_dir / "listed.json").read_bytes(), payload)
            diagnostics = runner.ledger.records("run-diagnostics")
            entries = {
                d["path"]: d["reason"] for row in diagnostics for d in row["entries"]
            }
            if substitute_parent:
                self.assertEqual(entries.get("candidates"), "symlink", diagnostics)
            else:
                self.assertEqual(
                    entries.get("candidates/direct.json"),
                    "direct_final_name",
                    diagnostics,
                )
                self.assertEqual(
                    entries.get("candidates/link.json"), "symlink", diagnostics
                )
                self.assertEqual(
                    entries.get("candidates/pipe.json"), "non_regular", diagnostics
                )
                self.assertFalse(
                    (
                        runner.ledger.objects
                        / hashlib.sha256(runner.direct_bytes).hexdigest()
                    ).exists()
                )
                # Ignored raw bytes do not appear in the private Docker snapshot either.
                snapshot = (
                    runner.root
                    / "attempts"
                    / runner.run_id
                    / "1/.docker/snapshot/candidates"
                )
                self.assertFalse((snapshot / "direct.json").exists())

    def test_local_substituted_candidate_directory(self):
        self.check_boundary(LocalProcessBackend(), sys.executable)

    def test_docker_substituted_candidate_directory(self):
        self.check_boundary(DockerBackend(), "python3")

    def test_local_unpublished_types_diagnosed_without_contents(self):
        self.check_boundary(LocalProcessBackend(), sys.executable, False)

    def test_docker_unpublished_types_diagnosed_without_contents(self):
        self.check_boundary(DockerBackend(), "python3", False)


if __name__ == "__main__":
    unittest.main()
