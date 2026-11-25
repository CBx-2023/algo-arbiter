import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lab.daemon import artifacts
from lab.daemon.policy import ServiceError, digest
from lab.ledger import IntegrityError, Ledger
from lab.runner import Runner


class WorkspaceArtifactTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.ledger = Ledger(root / "ledger")
        self.workspace = root / "work"
        self.workspace.mkdir()
        self.seat = {"workspace": str(self.workspace)}
        self.uid = os.getuid()

    def snapshot(self, path="."):
        return artifacts.snapshot(self.ledger, self.seat, path, owner_uid=self.uid)

    def test_runner_manifest_identical_and_immutable(self):
        files = {"solver.py": b"\xef\xbb\xbf# main\n", "lib/helper.py": b"# helper\n"}
        (self.workspace / "lib").mkdir()
        for name, data in files.items():
            (self.workspace / name).write_bytes(data)
        (self.workspace / ".git").mkdir()
        (self.workspace / "__pycache__").mkdir()
        bundle = self.snapshot()
        runner = Runner(self.workspace.parent / "runner")
        self.assertEqual(bundle, runner.bundle(files))
        self.assertEqual(bundle, self.snapshot(str(self.workspace)))
        self.assertEqual(self.snapshot("lib"), runner.bundle({"helper.py": files["lib/helper.py"]}))
        self.assertEqual(self.snapshot("lib/helper.py"), self.snapshot("lib"))
        (self.workspace / "solver.py").write_bytes(b"# revision 2\n")
        self.assertNotEqual(self.snapshot(), bundle)
        manifest = json.loads(self.ledger.get(bundle))
        view = artifacts.read_artifact(self.ledger, {"kind": "freeze_receipt", "artifact": bundle}, manifest)
        decoded = {name: base64.b64decode(data) for name, data in view["artifact_files"].items()}
        self.assertEqual(decoded, files)

    def test_workspace_boundaries(self):
        fixture = self.workspace.parent / "fixture"
        fixture.write_bytes(b"fixture")
        for path in (str(fixture), "../fixture"):
            with self.assertRaises(ServiceError):
                self.snapshot(path)
        (self.workspace / "alias").symlink_to(fixture)
        with self.assertRaises(ServiceError):
            self.snapshot()
        (self.workspace / "alias").unlink()
        os.link(fixture, self.workspace / "second-name")
        with self.assertRaises(ServiceError):
            self.snapshot("second-name")

    def test_limits_confine_readback(self):
        (self.workspace / "solver.py").write_bytes(b"1234")
        with patch.object(artifacts, "MAX_BYTES", 3), self.assertRaises(ServiceError):
            self.snapshot()
        with patch.object(artifacts, "MAX_ENTRIES", 1), self.assertRaises(ServiceError):
            self.snapshot()

    def test_receipt_verification_follows_bundle_members(self):
        manifest = {"schema": "lab/runner-bundle@1", "files": {"solver.py": "sha256:" + "f" * 64}}
        record = {"kind": "freeze_receipt", "artifact": digest(manifest)}
        with self.assertRaises(IntegrityError):
            artifacts.verify_artifact(self.ledger, record, manifest)
        old_fixture = {"report": "fixture"}
        artifacts.verify_artifact(self.ledger, {"kind": "freeze_receipt"}, old_fixture)

    def test_report_content_digest(self):
        text = "报告🌱\n"
        payload = artifacts.report_payload(text)
        self.assertEqual(payload["artifact"]["content"], text)
        self.assertEqual(payload["artifact"]["content_digest"],
                         "sha256:" + hashlib.sha256(text.encode()).hexdigest())
        self.assertEqual(payload["checks"]["size_bytes"], len(text.encode()))
        with self.assertRaises(ServiceError):
            artifacts.report_payload("   ")
