"""R21 §5 retirement and public verification (see docs/discussion/r21-holdout-review.md).

GREEN: verify rejects every semantic alteration of a release; reveal needs its own approval.
RED:   R21-S3 (verify accepts non-canonical release bytes: duplicate keys / extra fields),
       R21-S2 (a failed export consumes the reveal gate; later exports need no live approval).
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture import STUDY, HoldoutCase, now_ms  # noqa: E402

from lab.holdout import service as svc  # noqa: E402
from lab.holdout.service import Holdout, HoldoutError, verify_release  # noqa: E402
from packages.scheduling.generator.spec import canonical_jcs  # noqa: E402


class RetiredCase(HoldoutCase):
    def setUp(self):
        super().setUp()
        self.reg, self.batch = self.derived()
        self.close = Holdout(self.l0).close(STUDY)

    def retire_ok(self):
        self.approve("reveal", self.close["close"], "A-R21-reveal")
        out = self.base / "pub" / "release.json"
        out.parent.mkdir()
        Holdout(self.l0).retire(STUDY, out)
        return out


class VerifyRejectsAlterations(RetiredCase):
    """GREEN: the commitment, preregistration and manifest are all bound."""

    def test_genuine_release_verifies(self):
        out = self.retire_ok()
        result = verify_release(out, self.reg["preregistration"])
        self.assertEqual(result["batch"], self.batch["batch"])
        self.assertEqual(result["count"], self.batch["count"])

    def test_semantic_tampering_is_rejected(self):
        out = self.retire_ok()
        doc = json.loads(out.read_bytes())

        def mutated(fn):
            d2 = copy.deepcopy(doc)
            fn(d2)
            return d2

        salt = doc["salt_hex"]
        cases = {
            "salt bit flip": mutated(lambda x: x.update(salt_hex=("0" if salt[0] != "0" else "1") + salt[1:])),
            "uppercase salt": mutated(lambda x: x.update(salt_hex=salt.upper())),
            "salt as list": mutated(lambda x: x.update(salt_hex=list(bytes.fromhex(salt)))),
            "dropped entry": mutated(lambda x: x["manifest"]["entries"].pop()),
            "swapped entries": mutated(lambda x: x["manifest"]["entries"].reverse()),
            "duplicated entry": mutated(lambda x: x["manifest"]["entries"].append(x["manifest"]["entries"][0])),
            "foreign instance": mutated(lambda x: x["manifest"]["entries"][0].update(instance="sha256:" + "1" * 64)),
            "edited claim": mutated(lambda x: x["preregistration"].update(claim="other")),
            "edited plan count": mutated(lambda x: x["preregistration"]["plan"]["strata"][0].update(count=2)),
            "commitment replaced": mutated(lambda x: x["preregistration"].update(commitment="sha256:" + "0" * 64)),
            "wrong schema": mutated(lambda x: x.update(schema="lab/retired-holdout@2")),
        }
        for name, document in cases.items():
            with self.subTest(name):
                path = self.base / "pub" / "t.json"
                path.write_bytes(json.dumps(document).encode())
                with self.assertRaises(Exception):
                    verify_release(path, self.reg["preregistration"])
        with self.subTest("wrong anchor"):
            with self.assertRaises(HoldoutError):
                verify_release(out, "sha256:" + "0" * 64)

    def test_reveal_needs_its_own_approval(self):
        out = self.base / "release.json"
        # A derive approval for the preregistration is not a reveal approval.
        self.approve("derive", self.reg["preregistration"], "A-R21-derive-again")
        with self.assertRaises(HoldoutError):
            Holdout(self.l0).retire(STUDY, out)
        # Nor is a reveal approval naming another object.
        with self.assertRaises(HoldoutError):
            self.approve("reveal", self.reg["preregistration"], "A-R21-reveal-wrong")
        self.assertFalse(out.exists())
        # An expired reveal approval is refused (time moved past expiry).
        self.approve("reveal", self.close["close"], "A-R21-reveal-short", ttl_ms=1000)
        with patch.object(svc, "now_ms", lambda: now_ms() + 10_000):
            with self.assertRaises(HoldoutError):
                Holdout(self.l0).retire(STUDY, out)
        self.assertFalse(out.exists())


class VerifyCanonicalBytes(RetiredCase):
    """RED R21-S3: verify accepts bytes that are not the canonical release."""

    def test_duplicate_manifest_key_is_rejected(self):
        out = self.retire_ok()
        raw = out.read_bytes()
        doc = json.loads(raw)
        fake = copy.deepcopy(doc["manifest"])
        fake["entries"] = fake["entries"][:1]
        fake_text = canonical_jcs(fake).decode()
        # A first-wins JSON parser sees the fake manifest; Python's json sees the genuine one.
        forged = raw.replace(b'{"manifest":', b'{"manifest":' + fake_text.encode() + b',"manifest":', 1)
        self.assertNotEqual(forged, raw)
        path = self.base / "pub" / "dup.json"
        path.write_bytes(forged)
        with self.assertRaises(HoldoutError, msg="release with a duplicate 'manifest' key was accepted"):
            verify_release(path, self.reg["preregistration"])

    def test_extra_top_level_fields_are_rejected(self):
        out = self.retire_ok()
        doc = json.loads(out.read_bytes())
        doc["instances_note"] = "unauthenticated content riding along a verified release"
        path = self.base / "pub" / "extra.json"
        path.write_bytes(json.dumps(doc).encode())
        with self.assertRaises(HoldoutError, msg="release with an unauthenticated extra field was accepted"):
            verify_release(path, self.reg["preregistration"])


class RevealGateConsumedByFailedExport(RetiredCase):
    """RED R21-S2: the retirement receipt is written before the destination is validated."""

    def test_failed_export_then_expired_approval(self):
        self.approve("reveal", self.close["close"], "A-R21-reveal-short", ttl_ms=5_000)
        bad = self.base / "no-such-dir" / "release.json"
        with self.assertRaises(Exception):
            Holdout(self.l0).retire(STUDY, bad)
        self.assertFalse(bad.exists())
        # Nothing was disclosed, but the receipt already exists.
        receipts = Holdout(self.l0).ledger.records("holdout-retirements")
        self.assertEqual(len(receipts), 1, "precondition: receipt recorded by the failed export")
        out = self.base / "late-release.json"
        with patch.object(svc, "now_ms", lambda: now_ms() + 3_600_000):
            try:
                Holdout(self.l0).retire(STUDY, out)
            except HoldoutError:
                pass
        self.assertFalse(out.exists(), "salt exported after the only reveal approval had expired")


if __name__ == "__main__":
    unittest.main()
