"""Claude's probe of M1-9b freeze: directory symlinks and a symlinked workspace root must never be followed."""
import os, shutil, unittest
from lab.daemon.policy import ServiceError
from lab.daemon.tests.test_artifacts import WorkspaceArtifactTest


class ClaudeFreezeProbe(WorkspaceArtifactTest):
    def test_directory_symlink_inside_workspace_is_refused(self):
        secret = self.workspace.parent / "host-secret-dir"; secret.mkdir(exist_ok=True)
        (secret / "key.txt").write_bytes(b"HOST-SECRET")
        (self.workspace / "lib-link").symlink_to(secret, target_is_directory=True)
        with self.assertRaises(ServiceError):
            self.snapshot()
        with self.assertRaises(ServiceError):
            self.snapshot("lib-link")
        with self.assertRaises(ServiceError):
            self.snapshot("lib-link/key.txt")

    def test_symlinked_workspace_root_is_refused(self):
        real = self.workspace.parent / "real-ws"; real.mkdir(exist_ok=True)
        (real / "solver.py").write_bytes(b"x")
        shutil.rmtree(self.workspace); self.workspace.symlink_to(real, target_is_directory=True)
        with self.assertRaises(ServiceError):
            self.snapshot()
