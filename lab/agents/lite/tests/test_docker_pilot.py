"""Offline end-to-end CI: a local upstream, actual seat sockets, Docker and referee."""
import os
from pathlib import Path
import tempfile
import unittest

from ops.seat.model_pilot import run


@unittest.skipUnless(os.environ.get("SEAT_LINUX_DEPS"), "set SEAT_LINUX_DEPS for the offline Linux Docker pilot")
class DockerPilotTest(unittest.TestCase):
    def test_offline_seat_to_independent_acceptance(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = run(deps=os.environ["SEAT_LINUX_DEPS"], real=False, out=Path(tmp)/"pilot.json")
        self.assertEqual(evidence["decision"]["state"], "accepted")
        self.assertEqual(evidence["meter"]["total_tokens"], 11 * 60)
        self.assertEqual([r["verb"] for r in evidence["trace"][:5]],
                         ["task.ack", "input.list", "task.start", "task.ack", "input.list"])
        self.assertEqual([row["case"] for row in evidence["verified"]["cases"]], ["odd-pair", "buffer-detour"])
        self.assertTrue(all(r["provider_secret_scan"] == "passed" for r in evidence["key_audit"].values()))
