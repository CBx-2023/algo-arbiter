"""Service behaviour added for R21: reveal gate per export (S2), canonical release (S3),
safe exceptions (S4), and `show` of what an approval commits to (S7)."""
import errno
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from lab.holdout import derivation as d
from lab.holdout import service as svc
from lab.holdout.service import (Holdout, HoldoutError, HoldoutIntegrityError, HoldoutOSError,
                                 verify_release)
from packages.scheduling.generator.spec import canonical_digest, canonical_jcs

ROOT = Path(__file__).resolve().parents[3]


def now_ms():
    return time.time_ns() // 1_000_000


def small_plan():
    plan = d.pilot_plan()
    plan["strata"] = plan["strata"][:2]
    return plan


class ServiceCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="holdout-svc-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.l0 = self.base / "l0"
        self.h = Holdout(self.l0)
        self.reg = self.h.preregister("S", "service claim", small_plan())


class Show(ServiceCase):
    def test_show_is_exactly_the_approved_object(self):
        shown = self.h.show("S", "preregistration")
        self.assertEqual(shown["digest"], self.reg["preregistration"])
        self.assertEqual(canonical_digest(shown["object"]), shown["digest"])
        self.assertEqual(shown["object"]["plan"], d.freeze_plan(small_plan()))
        self.assertEqual(shown["object"]["commitment"], self.reg["commitment"])
        self.assertEqual((shown["approve_action"], shown["approvals"]), ("derive", []))
        salt = self.h.salt_path("S").read_bytes()
        self.assertNotIn(salt.hex(), json.dumps(shown))
        self.h.approve("S", "derive", shown["digest"], "A-show", now_ms() + 60_000)
        self.assertEqual([a["id"] for a in self.h.show("S", "preregistration")["approvals"]], ["A-show"])
        with self.assertRaises(HoldoutError):
            self.h.show("S", "closure")
        with self.assertRaises(HoldoutError):
            self.h.show("S", "salt")
        cli = subprocess.run([sys.executable, "-B", "-m", "lab.holdout", "--l0", str(self.l0), "show", "S",
                              "--stage", "preregistration"], cwd=ROOT, capture_output=True, timeout=60)
        self.assertEqual(cli.returncode, 0, cli.stderr)
        self.assertEqual(json.loads(cli.stdout)["digest"], self.reg["preregistration"])
        self.assertNotIn(salt.hex().encode(), cli.stdout + cli.stderr)


class SafeExceptions(ServiceCase):
    def test_foreign_errors_are_replaced(self):
        self.h.approve("S", "derive", self.reg["preregistration"], "A-x", now_ms() + 60_000)
        secret = "sha256:" + "a" * 64
        with patch.object(svc, "derive_batch", side_effect=RuntimeError(f"missing object {secret}")):
            with self.assertRaises(HoldoutIntegrityError) as caught:
                self.h.derive("S")
        self.assertNotIn(secret, f"{caught.exception!s} {caught.exception!r}")
        self.assertTrue(caught.exception.__suppress_context__)
        with patch.object(svc, "derive_batch", side_effect=KeyError(secret)):
            with self.assertRaises(HoldoutIntegrityError):
                self.h.derive("S")
        with patch.object(svc, "derive_batch", side_effect=ValueError(secret)):
            with self.assertRaises(HoldoutError) as caught:
                self.h.derive("S")
        self.assertNotIn(secret, str(caught.exception))
        with patch.object(svc, "derive_batch",
                          side_effect=FileNotFoundError(errno.ENOENT, "gone", f"/x/objects/{secret[7:]}")):
            with self.assertRaises(HoldoutOSError) as caught:
                self.h.derive("S")
        self.assertEqual(caught.exception.errno, errno.ENOENT)
        self.assertNotIn(secret[7:], f"{caught.exception!s} {caught.exception!r}")
        self.assertIsNone(caught.exception.filename)


class RevealPerExport(ServiceCase):
    def setUp(self):
        super().setUp()
        self.h.approve("S", "derive", self.reg["preregistration"], "A-d", now_ms() + 60_000)
        self.h.derive("S")
        self.close = self.h.close("S")["close"]

    def test_each_new_destination_needs_a_live_reveal_approval(self):
        self.h.approve("S", "reveal", self.close, "A-r1", now_ms() + 2_000)
        first = self.base / "a.json"
        self.h.retire("S", first)
        later = lambda: now_ms() + 3_600_000  # noqa: E731
        with patch.object(svc, "now_ms", later):
            # Replaying the identical release to the same file discloses nothing new.
            self.assertEqual(self.h.retire("S", first)["status"], "retired")
            with self.assertRaises(HoldoutError):
                self.h.retire("S", self.base / "b.json")
        self.assertFalse((self.base / "b.json").exists())
        self.h.approve("S", "reveal", self.close, "A-r2", now_ms() + 60_000)
        self.h.retire("S", self.base / "b.json")
        self.assertEqual((self.base / "b.json").read_bytes(), first.read_bytes())
        exports = self.h.ledger.records("holdout-exports")
        self.assertEqual([Path(e["destination"]).name for e in exports], ["a.json", "b.json"])
        self.assertEqual(len(self.h.ledger.records("holdout-retirements")), 1)

    def test_release_must_be_canonical(self):
        self.h.approve("S", "reveal", self.close, "A-r", now_ms() + 60_000)
        out = self.base / "r.json"
        self.h.retire("S", out)
        raw = out.read_bytes()
        self.assertEqual(verify_release(out, self.reg["preregistration"])["release_sha256"],
                         "sha256:" + hashlib.sha256(raw).hexdigest())
        doc = json.loads(raw)
        nested = raw.replace(b'"namespace":"holdout"', b'"namespace":"holdout","namespace":"holdout"', 1)
        for name, data in (("pretty", json.dumps(doc, indent=1).encode()), ("trailing newline", raw + b"\n"),
                           ("nested duplicate key", nested), ("not an object", b"[]"),
                           ("extra key", canonical_jcs(dict(doc, note="x")))):
            with self.subTest(name):
                self.assertNotEqual(data, raw)
                path = self.base / "t.json"
                path.write_bytes(data)
                with self.assertRaises(HoldoutError):
                    verify_release(path, self.reg["preregistration"])


if __name__ == "__main__":
    unittest.main()
