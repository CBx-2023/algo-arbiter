"""R21 re-verification of the holdout-fix branch (docs/discussion/r21-holdout-review.md, section 6).

Attacks on the new code. GREEN: epoch salts, epoch replay forgeries, canonical-byte variants,
export approvals, max_salt_epochs bounds. RED (new findings, see the doc):
  R21-N1  verify_release compares manifests with Python ==, so JSON booleans stand in for 0/1;
          a release whose manifest hashes differently from the batch it reports still verifies.
  R21-N2  an unisolated run in one study's Runner reads every salt in the L0, but only that
          study fails closed; the other studies keep deriving and retiring as if undisclosed.
  R21-N3  Holdout.runner() checks the backend argument, not the Runner it returns: a
          runner_class may install another backend.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture import CLAIM, STUDY, HoldoutCase, now_ms, small_plan  # noqa: E402
from test_crash_determinism import EPOCH_PLAN, find_public_collision, plant_salt  # noqa: E402
from test_secrecy_gate import local_exfil_run  # noqa: E402

from lab.holdout import derivation as d  # noqa: E402
from lab.holdout import service as svc  # noqa: E402
from lab.holdout.service import Holdout, HoldoutError, HoldoutIntegrityError, verify_release  # noqa: E402
from lab.runner import Runner  # noqa: E402
from lab.runner.backend import LocalProcessBackend  # noqa: E402
from lab.runner.docker_backend import DockerBackend  # noqa: E402
from packages.scheduling.generator.spec import canonical_digest, canonical_jcs  # noqa: E402


class EpochSalt(unittest.TestCase):
    def test_epoch_salts_are_domain_separated(self):
        salt = hashlib.sha256(b"r21-epoch-salt").digest()
        values = [d.epoch_salt(salt, e) for e in range(d.MAX_SALT_EPOCHS)]
        self.assertEqual(len(set(values)), d.MAX_SALT_EPOCHS)
        self.assertNotIn(salt, values)
        self.assertNotIn(hashlib.sha256(salt).digest(), values)  # the public commitment
        for bad in (-1, d.MAX_SALT_EPOCHS, True, 1.0, "0"):
            with self.subTest(epoch=bad), self.assertRaises(d.DerivationError):
                d.epoch_salt(salt, bad)
        for bad in (b"", bytes(31), bytearray(32), salt.hex()):
            with self.assertRaises(d.DerivationError):
                d.epoch_salt(bad, 0)

    def test_max_salt_epochs_is_bounded_and_committed(self):
        base = small_plan()
        for bad in (0, d.MAX_SALT_EPOCHS + 1, True, 2.0, "8"):
            with self.subTest(max_salt_epochs=bad), self.assertRaises(d.DerivationError):
                d.freeze_plan(dict(base, max_salt_epochs=bad))
        default, one = d.freeze_plan(base), d.freeze_plan(dict(base, max_salt_epochs=1))
        self.assertEqual(default["max_salt_epochs"], d.DEFAULT_MAX_SALT_EPOCHS)
        self.assertNotEqual(canonical_digest(default), canonical_digest(one))
        # The same salt yields different batches under the two plans (the cap is not cosmetic).
        salt = hashlib.sha256(b"r21-epoch-cap").digest()
        self.assertNotEqual(d.derive_batch(default, salt)[0]["entries"], d.derive_batch(one, salt)[0]["entries"])


class ReleaseCase(HoldoutCase):
    def release(self, plan=None, salt=None):
        if salt is not None:
            plant_salt(self.l0, STUDY, salt)
        reg = Holdout(self.l0).preregister(STUDY, CLAIM, plan or small_plan())
        self.approve("derive", reg["preregistration"], "A-d")
        derived = Holdout(self.l0).derive(STUDY)
        close = Holdout(self.l0).close(STUDY)
        self.approve("reveal", close["close"], "A-r")
        out = self.base / "pub" / "release.json"
        out.parent.mkdir(exist_ok=True)
        Holdout(self.l0).retire(STUDY, out)
        return reg, derived, out

    def forged(self, doc, name="forged.json"):
        path = self.base / "pub" / name
        path.write_bytes(canonical_jcs(doc))
        return path


class EpochReplayForgeries(ReleaseCase):
    def test_rejected_epoch_record_cannot_be_edited(self):
        reg, derived, out = self.release(EPOCH_PLAN, find_public_collision(EPOCH_PLAN, 1))
        doc = json.loads(out.read_bytes())
        self.assertEqual(doc["manifest"]["salt_epoch"], 1)
        rej = doc["manifest"]["rejected_epochs"][0]
        variants = {
            "other reason": dict(rej, reason="duplicate_member"),
            "fewer kinds": dict(rej, kinds=rej["kinds"][:-1] or ["exact"]),
            "extra kind": dict(rej, kinds=sorted(set(rej["kinds"]) | {"shared_random_stream"})),
            "extra field": dict(rej, note="x"),
        }
        for name, record in variants.items():
            with self.subTest(name):
                forged = copy.deepcopy(doc)
                forged["manifest"]["rejected_epochs"] = [record]
                with self.assertRaises(HoldoutError):
                    verify_release(self.forged(forged), reg["preregistration"])
        with self.subTest("unwanted epoch-0 batch passed off as accepted"):
            forged = copy.deepcopy(doc)
            frozen = d.freeze_plan(EPOCH_PLAN)
            # A forger holding S can compute any epoch; replay still fixes the first accepted one.
            forged["manifest"]["salt_epoch"] = 2
            forged["manifest"]["rejected_epochs"].append(dict(rej, salt_epoch=1))
            with self.assertRaises(HoldoutError):
                verify_release(self.forged(forged), reg["preregistration"])
            self.assertEqual(frozen["max_salt_epochs"], d.DEFAULT_MAX_SALT_EPOCHS)

    def test_bool_for_int_manifest_is_rejected(self):
        """RED R21-N1: json true/false are == 1/0 in Python, so the manifest comparison accepts them."""
        reg, derived, out = self.release()
        doc = json.loads(out.read_bytes())
        forged = copy.deepcopy(doc)
        entry = forged["manifest"]["entries"][0]
        self.assertEqual((entry["index"], entry["replicate"], forged["manifest"]["salt_epoch"]), (0, 0, 0))
        entry["index"] = entry["replicate"] = False
        forged["manifest"]["salt_epoch"] = False
        path = self.forged(forged)
        self.assertNotEqual(canonical_digest(forged["manifest"]), derived["batch"])
        try:
            result = verify_release(path, reg["preregistration"])
        except HoldoutError:
            return
        self.fail(f"release whose manifest digest differs from the reported batch verified as {result['batch']}")


class CanonicalBytes(ReleaseCase):
    def test_non_canonical_encodings_are_rejected(self):
        reg, _, out = self.release()
        raw = out.read_bytes()
        doc = json.loads(raw)
        variants = {
            "trailing newline": raw + b"\n",
            "leading space": b" " + raw,
            "pretty printed": json.dumps(doc, indent=1, sort_keys=True).encode(),
            "unsorted keys": json.dumps(dict(reversed(list(doc.items()))), separators=(",", ":")).encode(),
            "escaped char": raw.replace(b'"schema":"lab/retired', b'"schema":"lab\\/retired', 1),
            "nested duplicate": raw.replace(b'"rules_id":', b'"rules_id":"x","rules_id":', 1),
            "utf-8 BOM": b"\xef\xbb\xbf" + raw,
        }
        for name, data in variants.items():
            with self.subTest(name):
                self.assertNotEqual(data, raw)
                path = self.base / "pub" / "v.json"
                path.write_bytes(data)
                with self.assertRaises(HoldoutError):
                    verify_release(path, reg["preregistration"])
        self.assertEqual(verify_release(out, reg["preregistration"])["release_sha256"],
                         "sha256:" + hashlib.sha256(raw).hexdigest())


class ExportApprovals(ReleaseCase):
    def test_every_new_destination_needs_a_live_approval(self):
        reg, _, out = self.release()
        h = Holdout(self.l0)
        late = lambda: now_ms() + 3_600_000  # noqa: E731
        with patch.object(svc, "now_ms", late):
            # Identical bytes already at the destination: replay discloses nothing new.
            h.retire(STUDY, out)
            second = self.base / "pub" / "second.json"
            with self.assertRaises(HoldoutError):
                h.retire(STUDY, second)
            self.assertFalse(second.exists())
            # A file elsewhere with the same bytes is not a licence to publish beside it.
            copy_dir = self.base / "elsewhere"
            copy_dir.mkdir()
            with self.assertRaises(HoldoutError):
                h.retire(STUDY, copy_dir / "release.json")
        exports = h.ledger.records("holdout-exports")
        self.assertEqual([e["destination"] for e in exports], [str(out)])


class IsolationAcrossStudies(HoldoutCase):
    def test_unisolated_run_poisons_every_study_in_the_l0(self):
        """RED R21-N2: the post-hoc refusal is per study; the other study's salt was read too."""
        self.derived(study="Victim")
        self.derived(study=STUDY)
        victim_salt = self.salt("Victim").hex()
        bypass = Runner(Holdout(self.l0).runner_path(STUDY))  # bypasses Holdout.runner(): local backend
        leaked = local_exfil_run(bypass, self.base / "exfil.json")
        self.assertIn(victim_salt, leaked, "precondition: an operator-UID process reads every salt")
        with self.assertRaises(HoldoutIntegrityError):
            Holdout(self.l0).derive(STUDY)  # GREEN part: this study fails closed
        try:
            Holdout(self.l0).derive("Victim")
        except HoldoutIntegrityError:
            return
        self.fail("a study whose salt an unisolated run read still derives as if undisclosed")


class FactoryReturnsIsolatedRunner(HoldoutCase):
    def test_runner_class_cannot_swap_the_backend(self):
        """RED R21-N3: the factory validates its argument, not the Runner it hands out."""
        self.derived()

        class Swapping(Runner):
            def __init__(self, root, backend=None):
                super().__init__(root, backend=LocalProcessBackend())

        try:
            runner = Holdout(self.l0).runner(STUDY, DockerBackend(), runner_class=Swapping)
        except HoldoutError:
            return
        self.assertIs(type(runner.backend), DockerBackend,
                      "Holdout.runner() returned a Runner whose backend is not DockerBackend")


if __name__ == "__main__":
    unittest.main()
