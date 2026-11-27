"""R21-M1 fix: the spec's salt epoch policy, end to end (added with the fix, not by the reviewer).

holdout_spec: on_collision_action = reject_batch_and_increment_salt_epoch_before_unblinding.
These tests replace the two reviewer tests that cannot hold under the spec (see
docs/reports/M2-0b.md): `test_natural_collision_is_terminal_without_redraw` (a collision is
terminal only once every preregistered epoch is spent) and the fixture salt of
`test_collision_follows_spec_salt_epoch_policy` (it collided only on an in-batch
parent_skeleton pair, which is not leakage and no longer rejects).

Colliding salts are searched deterministically at test time over the exact frozen plan:
every pin (including derivation.py itself) is part of the plan digest, so a hard-coded
fixture salt would silently stop colliding after any change to the pinned code.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture import CLAIM, STUDY, HoldoutCase  # noqa: E402

from lab.holdout import derivation as d  # noqa: E402
from lab.holdout import service as svc  # noqa: E402
from lab.holdout import storage  # noqa: E402
from lab.holdout.service import Holdout, HoldoutError, StudyRejected, verify_release  # noqa: E402
from lab.ledger import Ledger  # noqa: E402
from packages.scheduling.generator.spec import canonical_jcs  # noqa: E402

COUNT = 100  # n6_m3_L1 has the smallest skeleton space; ~1% of epochs collide with a public partition


def epoch_plan(max_salt_epochs=None):
    plan = {"schema": d.PLAN, "rules_id": "ding-m0-per-unit-at-batch-none",
            "strata": [{"n": 6, "m": 3, "L": 1, "count": COUNT}]}
    if max_salt_epochs is not None:
        plan["max_salt_epochs"] = max_salt_epochs
    return plan


_found = {}


def find_salt(plan, pattern):
    """First salt sha256('r21-epoch-fixture|i') whose epochs collide (True) / pass (False) as `pattern`."""
    frozen = d.freeze_plan(plan)
    key = (d.canonical_digest(frozen), pattern)
    if key not in _found:
        ctx = d._context(frozen, bytes(range(32)))
        for i in range(100_000):
            salt = hashlib.sha256(b"r21-epoch-fixture|%d" % i).digest()
            for epoch, collide in enumerate(pattern):
                try:
                    d._derive_epoch(frozen, ctx, salt, epoch)
                    got = False
                except d.CollisionError as exc:
                    got = exc.reason == "screen_collision"
                if got != collide:
                    break
            else:
                _found[key] = salt
                break
        else:
            raise AssertionError("no fixture salt found")
    return _found[key]


def plant(l0, study, salt):
    """An operator-provisioned salt: adopted and bound by the first preregistration."""
    import os
    folder = storage._study_directory(l0, study)
    fd = os.open(folder / "salt", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(salt)


class SaltEpochs(HoldoutCase):
    def start(self, plan, salt):
        plant(self.l0, STUDY, salt)
        reg = Holdout(self.l0).preregister(STUDY, CLAIM, plan)
        self.assertEqual(reg["commitment"], "sha256:" + hashlib.sha256(salt).hexdigest())
        self.approve("derive", reg["preregistration"], "A-epochs")
        return reg

    def registered(self, h):
        root = h.runner_path(STUDY) / "ledger"
        return Ledger(root).records("registered") if (root / "FORMAT").exists() else []

    def test_collision_increments_epoch_without_new_approval(self):
        salt = find_salt(epoch_plan(), (True, False))
        reg = self.start(epoch_plan(), salt)
        h = Holdout(self.l0)
        derived = h.derive(STUDY)
        self.assertEqual((derived["status"], derived["salt_epoch"], derived["rejected_epochs"]), ("derived", 1, 1))
        (rejection,) = h.ledger.records("holdout-rejections")
        self.assertEqual({k: rejection[k] for k in ("study", "preregistration", "salt_epoch", "reason", "kinds")},
                         {"study": STUDY, "preregistration": reg["preregistration"], "salt_epoch": 0,
                          "reason": "screen_collision", "kinds": rejection["kinds"]})
        self.assertTrue(rejection["kinds"] and all(k in {"parent_skeleton", "parent_one_job", "exact",
                        "job_isomorphism", "structural_multiset", "shared_random_stream"} for k in rejection["kinds"]))
        self.assertEqual(len(h.ledger.records("approvals")), 1, "a new approval was required or issued")
        # Exactly the epoch-1 batch was registered; nothing from the rejected epoch.
        manifest, objects, _ = d.derive_batch(d.freeze_plan(epoch_plan()), salt)
        self.assertEqual(d.canonical_digest(manifest), derived["batch"])
        self.assertEqual({r["instance"] for r in self.registered(h)}, set(objects))
        frozen = d.freeze_plan(epoch_plan())
        with self.assertRaises(d.CollisionError):
            d._derive_epoch(frozen, d._context(frozen, salt), salt, 0)
        heads = h.ledger.verify()
        self.assertEqual(Holdout(self.l0).derive(STUDY), derived)
        self.assertEqual(h.ledger.verify(), heads, "replay appended records")

    def test_crash_between_rejection_and_staging_converges(self):
        salt = find_salt(epoch_plan(), (True, False))
        self.start(epoch_plan(), salt)
        real = svc.Holdout._append

        def crash(self, stream, record, key=None):
            if stream == "holdout-staged":
                raise OSError(28, "injected")
            return real(self, stream, record, key)

        with patch.object(svc.Holdout, "_append", crash), self.assertRaises(OSError):
            Holdout(self.l0).derive(STUDY)
        h = Holdout(self.l0)
        self.assertEqual([r["salt_epoch"] for r in h.ledger.records("holdout-rejections")], [0])
        # A new approval (e.g. after expiry) does not duplicate or conflict with the rejection record.
        self.approve("derive", h.show(STUDY, "preregistration")["digest"], "A-epochs-2")
        self.assertEqual(h.derive(STUDY)["salt_epoch"], 1)
        self.assertEqual(len(h.ledger.records("holdout-rejections")), 1)

    def test_release_replays_every_epoch(self):
        salt = find_salt(epoch_plan(), (True, False))
        reg = self.start(epoch_plan(), salt)
        h = Holdout(self.l0)
        derived = h.derive(STUDY)
        close = h.close(STUDY)
        self.approve("reveal", close["close"], "A-epochs-reveal")
        out = self.base / "pub" / "release.json"
        out.parent.mkdir()
        h.retire(STUDY, out)
        result = verify_release(out, reg["preregistration"])
        self.assertEqual((result["batch"], result["salt_epoch"], result["rejected_epochs"]),
                         (derived["batch"], 1, 1))
        self.assertEqual(result["release_sha256"], "sha256:" + hashlib.sha256(out.read_bytes()).hexdigest())
        doc = json.loads(out.read_bytes())
        # Canonically encoded forgeries: only the epoch replay can catch them.
        epoch0 = dict(doc["manifest"], salt_epoch=0, rejected_epochs=[])
        hidden = dict(doc["manifest"], rejected_epochs=[])
        fake = dict(doc["manifest"], rejected_epochs=doc["manifest"]["rejected_epochs"] + [
            {"salt_epoch": 1, "reason": "screen_collision", "kinds": ["exact"]}], salt_epoch=2)
        for name, manifest in (("claims epoch 0", epoch0), ("hides the rejection", hidden),
                               ("invents a rejection", fake)):
            with self.subTest(name):
                path = self.base / "pub" / "forged.json"
                path.write_bytes(canonical_jcs(dict(doc, manifest=manifest)))
                with self.assertRaises(HoldoutError):
                    verify_release(path, reg["preregistration"])

    def test_exhausted_epochs_reject_the_study_permanently(self):
        """The correct form of the reviewer's 'terminal without redraw': after the last preregistered epoch."""
        plan = epoch_plan(max_salt_epochs=1)
        salt = find_salt(plan, (True,))
        reg = self.start(plan, salt)
        h = Holdout(self.l0)
        with self.assertRaises(StudyRejected):
            h.derive(STUDY)
        (final,) = h.ledger.records("holdout-study-rejections")
        self.assertEqual((final["status"], final["max_salt_epochs"]), ("salt_epochs_exhausted", 1))
        self.assertEqual([r["salt_epoch"] for r in h.ledger.records("holdout-rejections")], [0])
        self.approve("derive", reg["preregistration"], "A-epochs-again")
        with self.assertRaises(StudyRejected):
            h.derive(STUDY)
        self.assertEqual(h.preregister(STUDY, CLAIM, plan), reg)
        self.assertEqual(h.ledger.records("holdout-staged"), [])
        self.assertEqual(self.registered(h), [])
        with self.assertRaises(HoldoutError):
            h.close(STUDY)

    def test_reviewer_fixture_salt_no_longer_rejects(self):
        """The reviewer's COLLIDING_SALT collided only on an in-batch skeleton pair (not leakage), so
        under the spec's screen it derives normally; the reviewer's two collision tests need a
        collision that no longer happens."""
        from test_crash_determinism import COLLIDING_PLAN, COLLIDING_SALT
        self.start(COLLIDING_PLAN, COLLIDING_SALT)
        self.assertEqual(Holdout(self.l0).derive(STUDY)["count"], 50)


if __name__ == "__main__":
    unittest.main()
