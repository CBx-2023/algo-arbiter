import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import secrets
import stat
import tempfile
import unittest

from lab.holdout.storage import StorageError, export_release, private_root, read_salt, salt_path, study_lock


class HoldoutStorageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = private_root(self.base / "private" / "l0")

    def test_private_locations(self):
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        (self.base / "checkout").mkdir()
        (self.base / "checkout" / ".git").touch()
        for location in (self.base / "checkout" / "new", self.base / "CloudStorage" / "new"):
            with self.assertRaises(StorageError):
                private_root(location)
            self.assertFalse(location.exists())
        alias = self.base / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(StorageError):
            private_root(alias)
        self.root.chmod(0o755)
        with self.assertRaises(StorageError):
            private_root(self.root)
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o755)

    def test_concurrent_creation_discards_a_partial_first_write(self):
        path = salt_path(self.root, "Pilot")
        with self.assertRaises(StorageError):
            read_salt(self.root, "Pilot")
        with study_lock(self.root, "Pilot"):
            # Simulate termination while filling the unpublished salt file. Its bytes
            # were never committed to, so they are discarded (R21-S5), never completed.
            prefix = secrets.token_bytes(9)
            stage = path.parent / "salt.preparing"
            stage.touch(mode=0o600)
            stage.write_bytes(prefix)
        with ThreadPoolExecutor(4) as pool:
            salts = list(pool.map(lambda _: read_salt(self.root, "Pilot", create=True), range(4)))
        self.assertTrue(len(set(salts)) == 1 and not salts[0].startswith(prefix))
        self.assertTrue(len(salts[0]) == 32 and path.read_bytes() == salts[0])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertFalse(stage.exists())
        self.assertNotEqual(salt_path(self.root, "Pilot"), salt_path(self.root, "pilot"))
        with self.assertRaises(StorageError):
            salt_path(self.root, "../other")

    def test_salt_is_bound_to_its_first_intent(self):
        first = read_salt(self.root, "B", create=True, binding="sha256:" + "1" * 64)
        self.assertEqual(read_salt(self.root, "B", binding="sha256:" + "1" * 64), first)
        self.assertEqual(read_salt(self.root, "B", create=True, binding="sha256:" + "1" * 64), first)
        for create in (False, True):
            with self.assertRaises(StorageError):
                read_salt(self.root, "B", create=create, binding="sha256:" + "2" * 64)
        binding = salt_path(self.root, "B").with_name("binding")
        self.assertEqual(stat.S_IMODE(binding.stat().st_mode), 0o600)
        # An unbound, hand-provisioned salt is adopted by the first intent, then bound.
        path = salt_path(self.root, "C")
        read_salt(self.root, "C", create=True)
        self.assertFalse(path.with_name("binding").exists())
        read_salt(self.root, "C", binding="sha256:" + "3" * 64)
        with self.assertRaises(StorageError):
            read_salt(self.root, "C", binding="sha256:" + "4" * 64)

    def test_degenerate_salt_is_refused(self):
        path = salt_path(self.root, "D")
        read_salt(self.root, "D", create=True)
        path.write_bytes(bytes(32))
        with self.assertRaises(StorageError):
            read_salt(self.root, "D")

    def test_layout_keeps_salts_off_runner_ancestors(self):
        from lab.holdout.storage import check_layout, runner_root
        runner = runner_root(self.root, "E")
        salt = salt_path(self.root, "E")
        # Disjoint subtrees: <L0>/runners/<key> and <L0>/secrets/<key>/salt.
        self.assertEqual((runner.parent.parent, salt.parent.parent.parent), (self.root, self.root))
        self.assertNotEqual(runner.parent, salt.parent.parent)
        (self.root / "holdout-secrets").mkdir(mode=0o700)
        with self.assertRaises(StorageError):
            check_layout(self.root)

    def test_existing_salt_binding_is_never_repaired_implicitly(self):
        with study_lock(self.root, "A"):
            original = read_salt(self.root, "A", create=True)
            path = salt_path(self.root, "A")
            path.chmod(0o644)
            with self.assertRaises(StorageError):
                read_salt(self.root, "A", create=True)
            path.chmod(0o600)
            link = path.with_name("duplicate")
            os.link(path, link)
            with self.assertRaises(StorageError):
                read_salt(self.root, "A")
            link.unlink()
            path.write_bytes(original[:3])
            with self.assertRaises(StorageError):
                read_salt(self.root, "A", create=True)

    def test_export_is_exclusive_and_identical_replays_are_idempotent(self):
        target = self.base / "public.json"
        payload = b"public retirement fixture\n"
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(lambda _: export_release(self.root, target, payload), range(3)))
        self.assertEqual(target.read_bytes(), payload)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        with self.assertRaises(StorageError):
            export_release(self.root, target, b"different")
        with self.assertRaises(StorageError):
            export_release(self.root, self.root / "public.json", payload)
        elsewhere = self.base / "alias"
        elsewhere.symlink_to(target)
        with self.assertRaises(StorageError):
            export_release(self.root, elsewhere, payload)
        self.assertEqual(target.read_bytes(), payload)

    def test_stale_stages_are_removed_and_never_world_readable(self):
        target = self.base / "public2.json"
        payload = b"public retirement fixture 2\n"
        from lab.holdout.storage import _stage_prefix
        stale = self.base / (_stage_prefix(payload) + "killed")
        stale.write_bytes(payload)
        other = self.base / (_stage_prefix(b"another release") + "killed")
        other.write_bytes(b"another release")
        export_release(self.root, target, payload)
        self.assertFalse(stale.exists())
        self.assertTrue(other.exists(), "a different release's staging file was touched")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        self.assertEqual(target.stat().st_nlink, 1)
        # A destination left 0600 by an exporter killed between link and chmod is repaired.
        target.chmod(0o600)
        export_release(self.root, target, payload)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
