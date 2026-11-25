"""Seat-group authorization at enrollment and service directory permissions."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from lab.daemon.policy import ServiceError
from lab.daemon.registry import Registry
from lab.daemon.server import private_directory


class SocketGroupTest(unittest.TestCase):
    def setUp(self):
        self.registry = Registry.__new__(Registry)
        self.registry.test_same_uid = False
        self.registry.credentials = {}
        self.seat = {"side": "host_restricted", "seat_id": "seat-a"}
        self.seat_uid = 902
        self.gid = 1902
        self.account = SimpleNamespace(pw_name="seat-a", pw_gid=self.gid, pw_uid=self.seat_uid)
        self.group = SimpleNamespace(gr_name="seat-group", gr_mem=[])

        def mock(target, **kwargs):
            context = patch(target, **kwargs)
            self.addCleanup(context.stop)
            return context.start()

        mock("os.geteuid", return_value=901)
        mock("os.getegid", return_value=1901)
        self.daemon_groups = mock("os.getgroups", return_value=[self.gid, 1903])
        mock("pwd.getpwuid", return_value=self.account)
        self.account_db = mock("pwd.getpwall", return_value=[self.account])
        mock("grp.getgrgid", return_value=self.group)
        mock("grp.getgrnam", return_value=SimpleNamespace(gr_gid=20))
        self.seat_groups = mock("os.getgrouplist", return_value=[self.gid])

    def group_for_seat(self):
        return self.registry.socket_group(self.seat, self.seat_uid, None)

    def test_active_operator_membership_required(self):
        self.assertEqual(self.group_for_seat(), self.gid)
        self.daemon_groups.return_value = [1903]
        with self.assertRaises(ServiceError):
            self.group_for_seat()

    def test_shared_group_name_and_foreign_primary_member(self):
        self.group.gr_name = "admin"
        with self.assertRaises(ServiceError):
            self.group_for_seat()
        self.group.gr_name = "seat-group"
        self.account_db.return_value = [self.account, SimpleNamespace(pw_uid=903, pw_gid=self.gid)]
        with self.assertRaises(ServiceError):
            self.group_for_seat()

    def test_seats_cannot_share_each_others_groups(self):
        self.registry.credentials["other"] = {"owner_uid": 903, "socket_gid": 1903}
        self.seat_groups.return_value = [self.gid, 1903]
        with self.assertRaises(ServiceError):
            self.group_for_seat()


class DirectoryTest(unittest.TestCase):
    def test_reject_listable_socket_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sockets"
            private_directory(path, mode=0o711)
            path.chmod(0o755)
            with self.assertRaises(ValueError):
                private_directory(path, mode=0o711)
