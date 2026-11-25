"""Seat-only command, catalog projection and lease renewal through production interfaces."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from unittest.mock import patch

from lab.daemon.catalogs import GEN_CATALOG, PACKAGE, input_bytes, visible_catalogs
from lab.daemon.client import call
from lab.daemon.registry import Registry, TOKEN_TTL_MS
from lab.daemon.tests.test_socket import ROOT, SocketFixture, example, now_ms
from lab.ledger import Ledger


class SeatProtocolTest(SocketFixture):
    def test_installed_lab_discovers_assigned_instances(self):
        self.bootstrap()
        tiny = json.loads((PACKAGE / "releases.lock.json").read_bytes())["releases"]["tiny-v1.1"]["catalog"]["sha256"]
        work = self.work(inputs=[{"kind": "dataset", "digest": tiny}])
        self.issue(work)
        self.advance(work)
        cred = self.seats[work["seat_id"]]
        token_path = self.base / "seat.token"
        token_path.touch(mode=0o600)
        token_path.write_text(cred["token"])
        # Install the public seat executable by itself. No operator repo or site-packages import.
        installed = shutil.copy(ROOT / "ops/seat/bin/lab", self.base / "lab")
        env = dict(os.environ, LAB_SEAT_ID=cred["seat_id"], LAB_SEAT_GENERATION="1",
                   LAB_SEAT_SOCKET=cred["endpoint"], LAB_SEAT_TOKEN_FILE=str(token_path))
        env.pop("PYTHONPATH", None)
        out = subprocess.run([installed, "input.list", "--params-file", "-"], input=json.dumps(self.address(work)),
                             text=True, cwd=self.base, env=env, capture_output=True, check=True)
        result = self.success(json.loads(out.stdout))
        self.assertEqual(result["inputs"], work["inputs"])
        catalog, = result["catalogs"]
        self.assertEqual(catalog["catalog"], tiny)
        self.assertEqual(len(catalog["instances"]), 6)
        self.assertTrue(all(set(row) == {"name", "instance", "rules"} for row in catalog["instances"]))
        self.assertNotIn(GEN_CATALOG, out.stdout)
        [gen] = visible_catalogs([{"kind": "dataset", "digest": GEN_CATALOG}])
        item = gen["instances"][0]
        self.assertTrue(input_bytes(GEN_CATALOG, item["instance"])[1])

    def aging_credential(self, auto):
        self.stop_service()
        ledger = Ledger(self.state / "l0")
        registry = Registry(ledger, self.sockets, test_same_uid=True)
        seat = example("seat-algorithm-container")
        endpoint = str(self.sockets / (seat["seat_id"] + ".sock"))
        seat["endpoint"] = endpoint
        current = now_ms()
        approval_end = current + 600_000
        with patch("lab.daemon.registry.now_ms", return_value=current - TOKEN_TTL_MS + 60_000):
            approval, cred, token = registry.prepare(seat, approval_end, renew_on_activity=auto)
            registry.register(seat, approval, cred)
        self.start_service()
        return ledger, seat, cred, token, approval_end

    def test_active_lease_refresh_survives_restart_and_is_bound_to_approval(self):
        ledger, seat, cred, token, approval_end = self.aging_credential(True)
        request = dict(seat_id=seat["seat_id"], generation=seat["generation"])
        self.denied(call(seat["endpoint"], token, "task.accept", **request))
        self.assertEqual(len(ledger.records("seat-credentials")), 1)
        self.success(call(seat["endpoint"], token, "task.list", **request))
        first, renewed = ledger.records("seat-credentials")
        self.assertEqual(renewed, dict(first, expires_utc_ms=approval_end))
        self.assertGreater(approval_end, cred["expires_utc_ms"])
        self.stop_service()
        restored = Registry(ledger, self.sockets, test_same_uid=True)
        with patch("lab.daemon.registry.now_ms", return_value=cred["expires_utc_ms"] + 1):
            self.assertEqual(restored.authenticate(seat["seat_id"], dict(request, token=token), os.geteuid())[1],
                             cred["credential_id"])
        self.start_service()
        self.success(self.admin("seat.revoke", credential_id=cred["credential_id"]))
        self.denied(call(seat["endpoint"], token, "task.list", **request))
        self.denied(self.admin("seat.renew", credential_id=cred["credential_id"]))

    def test_operator_can_refresh_without_automatic_renewal(self):
        ledger, seat, cred, token, approval_end = self.aging_credential(False)
        self.success(call(seat["endpoint"], token, "task.list", seat_id=seat["seat_id"], generation=1))
        self.assertEqual(len(ledger.records("seat-credentials")), 1)
        renewed = self.success(self.admin("seat.renew", credential_id=cred["credential_id"]))
        self.assertEqual((renewed["expires_utc_ms"], renewed["generation"]), (approval_end, 1))
        self.assertNotIn("token", renewed)
        self.assertEqual(renewed, self.success(self.admin("seat.renew", credential_id=cred["credential_id"])))
        self.assertEqual(len(ledger.records("seat-credentials")), 2)
