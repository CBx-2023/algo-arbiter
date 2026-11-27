"""Nine-instance operator lifecycle and public seat projection, using temporary private stores."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import select
import signal
import stat
import subprocess
import sys
import time

from lab.daemon.tests.test_socket import ROOT, SocketFixture
from lab.ledger import Ledger


def encodings(secret):
    """Probe complete secret representations without including them in assertion diagnostics."""
    return {secret, secret.hex().encode(), secret.hex().upper().encode(),
            base64.b64encode(secret), base64.b64encode(secret).rstrip(b"="),
            base64.urlsafe_b64encode(secret), base64.urlsafe_b64encode(secret).rstrip(b"="),
            json.dumps(list(secret), separators=(",", ":")).encode(), json.dumps(list(secret)).encode()}


def no_disclosure(test, files, secret):
    needles = encodings(secret)
    for path in files:
        # Test files are small. A single read also catches markers across block boundaries.
        raw = path.read_bytes()
        test.assertFalse(any(needle in raw for needle in needles),
                         "full salt representation found outside its authorized file")


class HoldoutAcceptanceTest(SocketFixture):
    def setUp(self):
        super().setUp()
        self.authority = self.base.resolve() / "holdout-l0"
        self.authority.mkdir(mode=0o700)
        self.assertEqual(stat.S_IMODE(self.authority.stat().st_mode), 0o700)
        self.assertFalse(self.authority.resolve().is_relative_to(ROOT.resolve()))
        self.command_log = self.base / "holdout-command.log"

    def check_seat(self, hidden_catalog, instance_ids, rules):
        # R21-S8: the card binds the holdout batch digest, a member and its rules next to an
        # authorized development catalog, so every refusal below is the daemon's closed
        # public-catalog allowlist at work, not merely "this digest is not on the card".
        self.bootstrap()
        package = ROOT / "packages/scheduling"
        catalog = json.loads((package / "releases.lock.json").read_bytes())["releases"]["tiny-v1.1"]["catalog"]
        inputs = [{"kind": "dataset", "digest": catalog["sha256"]},
                  {"kind": "dataset", "digest": hidden_catalog},
                  {"kind": "artifact", "digest": instance_ids[0]},
                  {"kind": "rules", "digest": rules}]
        card = self.work(inputs=inputs)
        self.issue(card)
        self.advance(card)
        listed = self.success(self.do(card, "input.list"))
        self.assertEqual([c["catalog"] for c in listed["catalogs"]], [catalog["sha256"]])
        self.assertEqual(len(listed["catalogs"][0]["instances"]), 6)
        projected = json.dumps(listed["catalogs"])
        self.assertFalse(any(value in projected for value in [hidden_catalog, *instance_ids]),
                         "holdout identifiers in seat projection")
        unbound = json.dumps(listed)
        self.assertFalse(any(value in unbound for value in instance_ids[1:]), "unbound holdout member listed")
        self.success(self.do(card, "input.path", kind="dataset", digest=catalog["sha256"]))
        sid = card["seat_id"]
        self.assertFalse(self.invoke(sid, "holdout.derive", study="Pilot")["ok"])
        self.assertFalse(self.invoke(sid, "holdout.reveal", study="Pilot")["ok"])
        for n, (selected, member) in enumerate([(hidden_catalog, instance_ids[0]),
                                                (catalog["sha256"], instance_ids[0]),
                                                (hidden_catalog, instance_ids[1])]):
            reply = self.do(card, "dev.run", catalog=selected, instance=member,
                            entry=["python3", "solver.py"], request_key=f"check-partition-{n}")
            self.assertEqual(reply.get("error"), "denied")
            self.assertFalse(any(m in json.dumps(reply) for m in instance_ids[1:]), "unbound holdout member echoed")
        self.assertEqual(len(self.records("dev-admissions")), 0)

    def crash_after_one_runner_registration(self, derive_argv):
        # Fault injection is confined to this one child. The pause happens after
        # a real durable register() returns and before the derive loop continues.
        shim = """
import os, runpy, signal, sys
from lab.runner import Runner
channel = int(sys.argv.pop(1))
original = Runner.register
def registered(self, *args, **kwargs):
    result = original(self, *args, **kwargs)
    os.write(channel, b'1')
    signal.pause()
    return result
Runner.register = registered
sys.argv[0] = 'lab.holdout'
runpy.run_module('lab.holdout', run_name='__main__')
"""
        read_fd, write_fd = os.pipe()
        try:
            with self.command_log.open("ab") as output, subprocess.Popen(
                [sys.executable, "-B", "-c", shim, str(write_fd), *derive_argv], cwd=ROOT,
                pass_fds=(write_fd,), stdout=output, stderr=subprocess.STDOUT
            ) as child:
                os.close(write_fd)
                write_fd = None
                try:
                    ready, _, _ = select.select([read_fd], [], [], 30)
                    self.assertTrue(bool(ready) and os.read(read_fd, 1) == b"1",
                                    "derived child failed to reach a durable Runner registration")
                    child.kill()
                    self.assertEqual(child.wait(timeout=10), -signal.SIGKILL)
                finally:
                    if child.poll() is None:
                        child.kill()
        finally:
            os.close(read_fd)
            if write_fd is not None:
                os.close(write_fd)

    def cli(self, argv, *, ok=True):
        result = subprocess.run([sys.executable, "-B", "-m", "lab.holdout", *map(str, argv)],
                                cwd=ROOT, capture_output=True, timeout=45)
        with self.command_log.open("ab") as log:
            log.write(result.stdout + result.stderr)
        self.assertTrue((result.returncode == 0) is ok, f"unexpected exit for {argv[0]}")
        if ok:
            return json.loads(result.stdout)

    def test_nine_case_lifecycle_crash_retry_visibility_and_reveal(self):
        from lab.holdout.derivation import derive_batch, pilot_plan
        from lab.holdout.service import Holdout, HoldoutError, verify_release

        study = "Pilot"
        service = Holdout(self.authority)
        plan = pilot_plan()
        claim = "Operator-only nine-instance functional pilot"
        registered = service.preregister(study, claim, plan)
        salt_path = service.salt_path(study)
        raw_salt = salt_path.read_bytes()
        self.assertTrue(len(raw_salt) == 32 and stat.S_IMODE(salt_path.stat().st_mode) == 0o600)
        self.assertTrue(registered["commitment"].removeprefix("sha256:") == hashlib.sha256(raw_salt).hexdigest(),
                        "preregistration commitment does not open")
        self.assertTrue(Holdout(self.authority).preregister(study, claim, plan) == registered,
                        "preregistration retry changed its commitment or identity")
        with self.assertRaises(HoldoutError):
            service.preregister(study, claim + " amended", plan)
        args = ["--l0", str(self.authority), "derive", study]
        self.cli(args, ok=False)
        runner_root = service.runner_path(study)
        self.assertFalse((runner_root / "ledger/FORMAT").exists() and
                         Ledger(runner_root / "ledger").records("registered"),
                         "an instance was registered before approval")

        expires = time.time_ns() // 1_000_000 + 600_000
        with self.assertRaises(HoldoutError):
            service.approve(study, "derive", "sha256:" + "0" * 64, "Mismatched", expires)
        with self.assertRaises(HoldoutError):
            service.approve(study, "derive", registered["preregistration"], "Expired", 1)
        with self.assertRaises(HoldoutError):
            service.approve(study, "reveal", registered["preregistration"], "Premature", expires)
        def approve():
            return Holdout(self.authority).approve(study, "derive", registered["preregistration"],
                                                     "Approval-Pilot-Derive", expires)
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: approve(), range(2)))
        self.assertTrue(replies[0]["approval"] == replies[1]["approval"],
                        "concurrent identical approvals yielded different receipts")
        before = service.ledger.verify()
        approve()
        self.assertEqual(service.ledger.verify(), before, "approval replay appended a record")

        # A missing committed secret must fail closed rather than causing a new draw.
        offline_salt = salt_path.with_name(salt_path.name + ".offline-test")
        salt_path.rename(offline_salt)
        try:
            self.cli(args, ok=False)
            self.assertFalse(salt_path.exists(), "missing committed salt was silently regenerated")
        finally:
            offline_salt.rename(salt_path)

        self.crash_after_one_runner_registration(args)
        runner = Ledger(runner_root / "ledger")
        partial = runner.records("registered")
        self.assertEqual(len(partial), 1, "expected one durable registration before SIGKILL")
        first = partial[0]["instance"]
        first_bytes = runner.get(first)
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: self.cli(args), range(2)))
        self.assertTrue(replies[0] == replies[1], "retry returned a different batch")
        derived = replies[0]
        self.assertEqual(derived["count"], 9)
        self.assertTrue(raw_salt == service.salt_path(study).read_bytes(), "secret changed after a crash")
        pairs = runner.records("registered")
        instances = {r["instance"]: runner.get(r["instance"]) for r in pairs}
        self.assertEqual((len(pairs), len(instances)), (9, 9))
        self.assertTrue(first in instances and first_bytes == instances[first], "partial member was replaced")
        self.assertTrue(all("sha256:" + hashlib.sha256(data).hexdigest() == key for key, data in instances.items()))
        closed_heads = service.ledger.verify()
        registered_heads = runner.verify()
        self.assertTrue(self.cli(args) == derived)
        self.assertEqual(service.ledger.verify(), closed_heads)
        self.assertEqual(runner.verify(), registered_heads)

        self.check_seat(derived["batch"], list(instances), pairs[0]["rules"])
        # Only the salt file is permitted to contain the salt. Also cover CAS
        # objects, binary SQLite files, indexes, daemon stderr and captured CLI output.
        def check_secrecy():
            paths = [f for f in self.authority.rglob("*") if f.is_file() and f != salt_path]
            paths.extend(f for f in self.state.rglob("*") if f.is_file())
            no_disclosure(self, [*paths, self.command_log, self.base / "daemon.log"], raw_salt)
        check_secrecy()

        export = self.base / "public-release.json"
        with self.assertRaises(HoldoutError):
            service.retire(study, export)
        self.assertFalse(export.exists())
        closed = service.close(study)
        with self.assertRaises(HoldoutError):
            service.retire(study, export)
        self.assertFalse(export.exists(), "retirement published without its own approval")
        service.approve(study, "reveal", closed["close"], "Approval-Pilot-Reveal", expires)
        service.retire(study, export)
        export_bytes = export.read_bytes()
        self.cli(["--l0", str(self.authority), "retire", study, "--out", str(export)])
        self.assertTrue(export.read_bytes() == export_bytes, "release was not byte-identical on replay")
        check_secrecy()
        self.assertTrue(raw_salt.hex().encode() in export_bytes,
                        "approved retirement did not reveal the committed salt")

        # Model a third-party verifier in a workspace with no private L0 path.
        # Only the published release and previously pinned registration are supplied.
        self.authority.rename(self.base / "private-offline")
        verified = self.cli(["verify", str(export), "--prereg", registered["preregistration"]])
        no_disclosure(self, [self.command_log], raw_salt)
        self.assertEqual(verified["count"], 9)
        self.assertTrue(verified["batch"] == derived["batch"], "public derivation produced a different manifest")
        release = json.loads(export_bytes)
        public_salt = bytes.fromhex(release["salt_hex"])
        self.assertTrue(public_salt == raw_salt, "opened salt was not the original")
        manifest, regenerated, _ = derive_batch(release["preregistration"]["plan"], public_salt)
        self.assertTrue(manifest == release["manifest"], "public manifest could not be reproduced")
        self.assertTrue(instances == regenerated, "public derivation did not reproduce all nine Runner CAS objects")
        tampered = self.base / "altered.json"
        release["salt_hex"] = bytes([public_salt[0] ^ 1]).hex() + release["salt_hex"][2:]
        tampered.write_text(json.dumps(release))
        with self.assertRaises(HoldoutError):
            verify_release(tampered, registered["preregistration"])
