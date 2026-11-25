"""Offline regression: Docker Desktop may translate bind source spelling after multi-net create/connect."""
from pathlib import Path
import unittest
from unittest.mock import patch

from .container_seat import IsolationError, check_provider_bind


class KeyMountTest(unittest.TestCase):
    def test_only_the_original_file_is_accepted_readonly_on_the_gateway(self):
        key = Path("/Users/fixture/synthetic-only")
        dest = "/run/private/upstream.key"
        requested = {"Type":"bind", "ReadOnly":True, "Target":dest, "Source":str(key)}
        actual = {"Type":"bind", "RW":False, "Destination":dest, "Source":"/host_mnt"+str(key)}
        gw = {"HostConfig":{"Mounts":[requested]}, "Mounts":[actual]}
        agent = {"Mounts":[]}
        with patch("sys.platform", "darwin"):
            check_provider_bind(gw, agent, key)
            for changes in ({"Source":"/host_mnt"+str(key)+"-other"}, {"RW":True},
                            {"Destination":"/elsewhere"},{"Type":"volume"}):
                with self.subTest(changes=changes), self.assertRaises(IsolationError):
                    check_provider_bind({**gw,"Mounts":[{**actual,**changes}]},agent,key)
            with self.assertRaises(IsolationError):
                check_provider_bind(gw,{"Mounts":[dict(actual,Destination="/run/different")]},key)
            with self.assertRaises(IsolationError):
                check_provider_bind({**gw,"HostConfig":{"Mounts":[]}}, agent, key)
        with patch("sys.platform", "linux"), self.assertRaises(IsolationError):
            check_provider_bind(gw, agent, key)


if __name__ == "__main__":
    unittest.main()
