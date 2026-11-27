"""R21 section 3 determinism and no-redraw (see docs/discussion/r21-holdout-review.md).

Revised in review-holdout-2 against the holdout-fix branch. All tests here are GREEN on it:
SIGKILL before every durable step of preregister / derive / retire, ENOSPC at every fsync of
derive and concurrent derivers converge on the one batch the committed salt determines;
derivation.py is pinned (R21-M2); the spec's salt-epoch policy holds and only exhausting every
preregistered epoch is terminal (R21-M1, ruling in section 6); orphaned and zero-filled salts
are refused (R21-S1, S5); a killed export leaves no salt copy (R21-S6).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import errno
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture import CLAIM, PY, ROOT, STUDY, HoldoutCase, now_ms, small_plan  # noqa: E402

from lab.holdout import derivation as d  # noqa: E402
from lab.holdout import storage  # noqa: E402
from lab.holdout.service import Holdout, HoldoutError, StudyRejected  # noqa: E402
from lab.ledger import Ledger  # noqa: E402

# Kill the child immediately before the k-th durable step: every os.fsync and every
# ledger fault seam (object_durable, intent_committed, stream_durable:*).
CHILD = r"""
import json, os, signal, sys
root, l0, op, k = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
sys.path.insert(0, root)
count = [0]
def point():
    count[0] += 1
    if count[0] == k:
        os.kill(os.getpid(), signal.SIGKILL)
real = os.fsync
def fsync(fd):
    point()
    return real(fd)
os.fsync = fsync
from lab.ledger.store import Ledger
seam = Ledger._at
def at(self, stage):
    point()
    return seam(self, stage)
Ledger._at = at
from lab.holdout.service import Holdout
from lab.holdout.derivation import pilot_plan
h = Holdout(l0)
if op == "preregister":
    plan = pilot_plan(); plan["strata"] = [dict(s, count=1) for s in plan["strata"][:2]]
    h.preregister("R21", "R21 adversarial review fixture", plan)
elif op == "derive":
    h.derive("R21")
else:
    h.retire("R21", sys.argv[5])
print(json.dumps({"points": count[0]}))
"""


def run_child(l0, op, k, *extra):
    return subprocess.run([PY, "-B", "-c", CHILD, str(ROOT), str(l0), op, str(k), *map(str, extra)],
                          cwd=ROOT, capture_output=True, timeout=120)


class KillSeries(HoldoutCase):
    def copy_l0(self, name):
        target = self.base / name
        shutil.copytree(self.l0, target / "l0", symlinks=True)
        (target).chmod(0o700)
        return target / "l0"

    def total_points(self, l0, op, *extra):
        result = run_child(l0, op, 10**9, *extra)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        return json.loads(result.stdout)["points"]

    def test_preregister_killed_at_every_step(self):
        template = self.l0
        n = self.total_points(self.copy_l0("probe"), "preregister")
        self.assertGreater(n, 5)
        for k in range(1, n + 1):
            with self.subTest(k=k):
                l0 = self.copy_l0(f"p{k}")
                self.assertEqual(run_child(l0, "preregister", k).returncode, -signal.SIGKILL)
                h = Holdout(l0)
                durable = h._record("holdout-preregistrations", STUDY)
                before = h.salt_path(STUDY).read_bytes() if durable else None
                reg = h.preregister(STUDY, CLAIM, small_plan())
                after = h.salt_path(STUDY).read_bytes()
                self.assertEqual(reg["commitment"], "sha256:" + hashlib.sha256(after).hexdigest())
                if durable:
                    self.assertTrue(before == after and durable["commitment"] == reg["commitment"],
                                    "salt or commitment changed after the commitment became durable")
                self.assertEqual(Holdout(l0).preregister(STUDY, CLAIM, small_plan()), reg)
        self.assertTrue(template.exists())

    def test_derive_killed_at_every_step(self):
        reg = self.preregister()
        self.approve("derive", reg["preregistration"], "A-kill")
        salt = self.salt()
        manifest, objects, _ = d.derive_batch(d.freeze_plan(small_plan()), salt)
        batch = d.canonical_digest(manifest)
        n = self.total_points(self.copy_l0("probe"), "derive")
        self.assertGreater(n, 10)
        for k in range(1, n + 1):
            with self.subTest(k=k):
                l0 = self.copy_l0(f"d{k}")
                self.assertEqual(run_child(l0, "derive", k).returncode, -signal.SIGKILL)
                h = Holdout(l0)
                self.assertEqual(h.derive(STUDY)["batch"], batch)
                self.assertTrue(h.salt_path(STUDY).read_bytes() == salt, "salt changed")
                runner = Ledger(h.runner_path(STUDY) / "ledger")
                self.assertEqual({r["instance"] for r in runner.records("registered")}, set(objects))
                self.assertEqual(len(runner.records("registered")), len(objects))
                heads = h.ledger.verify()
                self.assertEqual(Holdout(l0).derive(STUDY)["batch"], batch)
                self.assertEqual(h.ledger.verify(), heads, "replay appended records")
                self.assertEqual(len(h.ledger.records("holdout-batches")), 1)

    def test_retire_killed_at_every_step(self):
        reg, _ = self.derived()
        close = Holdout(self.l0).close(STUDY)
        self.approve("reveal", close["close"], "A-reveal")
        ref_l0 = self.copy_l0("ref")
        (self.base / "ref" / "pub").mkdir()
        Holdout(ref_l0).retire(STUDY, self.base / "ref" / "pub" / "release.json")
        reference = (self.base / "ref" / "pub" / "release.json").read_bytes()
        pub = self.base / "probe" / "pub"
        n = self.total_points(self.copy_l0("probe"), "retire", pub.parent / "release.json")
        leftovers = 0
        for k in range(1, n + 1):
            with self.subTest(k=k):
                l0 = self.copy_l0(f"r{k}")
                out = l0.parent / "release.json"
                self.assertEqual(run_child(l0, "retire", k, out).returncode, -signal.SIGKILL)
                Holdout(l0).retire(STUDY, out)
                self.assertTrue(out.read_bytes() == reference, "retry published different bytes")
                leftovers += len(list(l0.parent.glob(".retirement-*")))
        self.leftovers = leftovers

    def test_killed_export_leaves_no_salt_copy(self):
        """RED R21-S6: SIGKILL inside export_release leaves a 0644 staging copy of the salt."""
        reg, _ = self.derived()
        close = Holdout(self.l0).close(STUDY)
        self.approve("reveal", close["close"], "A-reveal")
        secret = self.salt()
        n = self.total_points(self.copy_l0("probe"), "retire", self.base / "probe" / "release.json")
        stray = []
        for k in range(1, n + 1):
            l0 = self.copy_l0(f"s{k}")
            out = l0.parent / "release.json"
            self.assertEqual(run_child(l0, "retire", k, out).returncode, -signal.SIGKILL)
            Holdout(l0).retire(STUDY, out)  # the operator's retry succeeds ...
            for f in l0.parent.glob(".retirement-*"):  # ... but never removes the earlier stage
                stray.append((k, oct(f.stat().st_mode & 0o777), secret.hex().encode() in f.read_bytes()))
        self.assertEqual(stray, [], "staging copies of the salt left beside the release")


class FaultsAndConcurrency(HoldoutCase):
    def setUp(self):
        super().setUp()
        self.reg = self.preregister()
        self.approve("derive", self.reg["preregistration"], "A-faults")
        manifest, self.objects, _ = d.derive_batch(d.freeze_plan(small_plan()), self.salt())
        self.batch = d.canonical_digest(manifest)

    def test_enospc_at_every_fsync_then_retry(self):
        template = self.base / "template"
        shutil.copytree(self.l0, template)
        k = 0
        while True:
            k += 1
            l0 = self.base / f"e{k}" / "l0"
            shutil.copytree(template, l0)
            calls, real = [0], os.fsync

            def failing(fd):
                calls[0] += 1
                if calls[0] == k:
                    raise OSError(errno.ENOSPC, "No space left on device (injected)")
                return real(fd)

            with patch.object(os, "fsync", failing):
                try:
                    Holdout(l0).derive(STUDY)
                    finished = True
                except OSError:
                    finished = False
            with self.subTest(k=k):
                self.assertEqual(Holdout(l0).derive(STUDY)["batch"], self.batch)
                runner = Ledger(Holdout(l0).runner_path(STUDY) / "ledger")
                self.assertEqual({r["instance"] for r in runner.records("registered")}, set(self.objects))
            if finished:
                break
        self.assertGreater(k, 10)

    def test_concurrent_cli_derivers_agree(self):
        args = ["--l0", self.l0, "derive", STUDY]
        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(lambda _: self.cli(*args), range(6)))
        self.assertTrue(all(r.returncode == 0 for r in results), [r.stderr for r in results])
        outputs = {json.loads(r.stdout)["batch"] for r in results}
        self.assertEqual(outputs, {self.batch})
        runner = Ledger(Holdout(self.l0).runner_path(STUDY) / "ledger")
        self.assertEqual(len(runner.records("registered")), len(self.objects))


# Pre-fix fixture (test-only): under the original derivation this salt collided only on an
# in-batch parent_skeleton pair. Kept because test_salt_epochs.py imports it and because
# CollisionPolicy checks that such a pair no longer rejects (r21 doc, section 6).
COLLIDING_SALT = bytes.fromhex("8346e69daac4dd5a45e93b7bc0d033088b2a49282dbdb143ab81ca15f2b129ad")
COLLIDING_PLAN = {"schema": d.PLAN, "rules_id": "ding-m0-per-unit-at-batch-none",
                  "strata": [{"n": 6, "m": 3, "L": 1, "count": 50}]}


def plant_salt(l0, study, salt):
    folder = storage._study_directory(l0, study)
    fd = os.open(folder / "salt", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(salt)


def find_public_collision(plan, accepted_epoch):
    """First salt sha256('r21-review-2|i') whose batch is accepted at `accepted_epoch` after every
    earlier epoch collided with a *public* partition (or, with accepted_epoch=None, whose every
    preregistered epoch collided). Searched at test time: the frozen plan digest includes the
    pinned derivation code, so a hard-coded salt goes stale with any change to that code."""
    frozen = d.freeze_plan(plan)
    key = (d.canonical_digest(frozen), accepted_epoch)
    if key not in _FOUND:
        for i in range(20_000):
            salt = hashlib.sha256(b"r21-review-2|%d" % i).digest()
            try:
                manifest, _, _ = d.derive_batch(frozen, salt)
            except d.EpochsExhausted as exc:
                if accepted_epoch is None and all(r["reason"] == "screen_collision" for r in exc.rejections):
                    _FOUND[key] = salt
                    break
                continue
            if (accepted_epoch is not None and manifest["salt_epoch"] == accepted_epoch
                    and all(r["reason"] == "screen_collision" for r in manifest["rejected_epochs"])):
                _FOUND[key] = salt
                break
        else:
            raise AssertionError("no fixture salt found")
    return _FOUND[key]


_FOUND = {}
EPOCH_PLAN = {"schema": d.PLAN, "rules_id": "ding-m0-per-unit-at-batch-none",
              "strata": [{"n": 6, "m": 3, "L": 1, "count": 100}]}


class CollisionPolicy(HoldoutCase):
    """R21-M1 as ruled in r21 §6: the spec's anti-leakage screen is against the public partitions;
    a rejected epoch is replaced by the next salt epoch; only exhausting every preregistered epoch
    is terminal. (Revised in review-holdout-2; the first version asserted the pre-fix behaviour.)"""

    def start(self, plan, salt):
        plant_salt(self.l0, STUDY, salt)
        reg = Holdout(self.l0).preregister(STUDY, CLAIM, plan)
        self.assertEqual(reg["commitment"], "sha256:" + hashlib.sha256(salt).hexdigest())
        self.approve("derive", reg["preregistration"], "A-collide")
        return reg

    def test_natural_collision_is_terminal_without_redraw(self):
        """Terminal only when the last preregistered epoch collides; then no redraw by any route."""
        plan = dict(EPOCH_PLAN, max_salt_epochs=1)
        salt = find_public_collision(plan, None)
        reg = self.start(plan, salt)
        h = Holdout(self.l0)
        with self.assertRaises(StudyRejected):
            h.derive(STUDY)
        (rejection,) = h.ledger.records("holdout-rejections")
        self.assertEqual((rejection["salt_epoch"], rejection["reason"]), (0, "screen_collision"))
        self.approve("derive", reg["preregistration"], "A-collide-2")
        with self.assertRaises(StudyRejected):
            h.derive(STUDY)
        self.assertEqual(h.preregister(STUDY, CLAIM, plan), reg)
        with self.assertRaises(HoldoutError):
            h.preregister(STUDY, CLAIM, dict(plan, max_salt_epochs=2))
        self.assertEqual(h.ledger.records("holdout-staged"), [])
        root = h.runner_path(STUDY) / "ledger"
        self.assertFalse((root / "FORMAT").exists() and Ledger(root).records("registered"))
        with self.assertRaises(HoldoutError):
            h.close(STUDY)

    def test_collision_follows_spec_salt_epoch_policy(self):
        spec = json.loads((d.HOLD / "holdout_spec.json").read_bytes())
        self.assertEqual(spec["anti_leakage_requirements"]["on_collision_action"],
                         "reject_batch_and_increment_salt_epoch_before_unblinding")
        salt = find_public_collision(EPOCH_PLAN, 1)
        reg = self.start(EPOCH_PLAN, salt)
        h = Holdout(self.l0)
        derived = h.derive(STUDY)
        self.assertEqual((derived["salt_epoch"], derived["rejected_epochs"]), (1, 1))
        (rejection,) = h.ledger.records("holdout-rejections")
        self.assertEqual((rejection["salt_epoch"], rejection["reason"], rejection["preregistration"]),
                         (0, "screen_collision", reg["preregistration"]))
        self.assertEqual(len(h.ledger.records("approvals")), 1, "the next epoch needed a new approval")
        manifest, objects, _ = d.derive_batch(d.freeze_plan(EPOCH_PLAN), salt)
        self.assertEqual(d.canonical_digest(manifest), derived["batch"])
        root = h.runner_path(STUDY) / "ledger"
        self.assertEqual({r["instance"] for r in Ledger(root).records("registered")}, set(objects))
        # The pre-fix fixture collided only on an in-batch parent_skeleton pair (members 21/43 and
        # 28/39, verified on the old code). Two unseen holdout draws sharing a skeleton are not
        # leakage under screen_against_partitions, so that salt must now derive at epoch 0.
        plant_salt(self.l0, "Sibling", COLLIDING_SALT)
        sib = Holdout(self.l0).preregister("Sibling", CLAIM, COLLIDING_PLAN)
        self.approve("derive", sib["preregistration"], "A-sibling", study="Sibling")
        self.assertEqual(Holdout(self.l0).derive("Sibling")["salt_epoch"], 0)


class UnpinnedDerivationCode(HoldoutCase):
    """RED R21-M2: the frozen plan pins generator sources but not lab/holdout/derivation.py."""

    def test_changed_seed_mapping_is_refused(self):
        shadow = self.base / "shadow"
        shutil.copytree(d.GEN, shadow / "packages/scheduling/generator",
                        ignore=shutil.ignore_patterns("__pycache__", "tests"))
        source = (ROOT / "lab/holdout/derivation.py").read_text()
        mutated = source.replace('[:6], "big")', '[:7], "big")')
        self.assertNotEqual(mutated, source)
        target = shadow / "lab/holdout/derivation.py"
        target.parent.mkdir(parents=True)

        def load(text):
            target.write_text(text)
            module = types.ModuleType("r21_shadow_derivation")
            module.__file__ = str(target)
            exec(compile(text, str(target), "exec"), module.__dict__)
            return module

        plan = d.freeze_plan(small_plan())
        salt = secrets.token_bytes(32)
        # Control (added in review-holdout-2): an unmodified shadow copy accepts the plan, so a
        # refusal below is caused by the changed code and not by the shadow setup.
        self.assertEqual(load(source).derive_batch(plan, salt)[0], d.derive_batch(plan, salt)[0])
        mutant = load(mutated)
        original, _, _ = d.derive_batch(plan, salt)
        try:
            changed, _, _ = mutant.derive_batch(plan, salt)
        except ValueError:
            return  # the frozen plan binds the derivation code: fixed
        self.assertEqual(changed["plan"], original["plan"])
        self.assertNotEqual(changed["entries"], original["entries"])
        self.fail("a different seed mapping accepted the same frozen plan and produced a different batch")


class SaltBinding(HoldoutCase):
    def test_orphaned_salt_is_not_rebound_to_another_plan(self):
        """RED R21-S1: after the holdout ledger is lost, the old salt is reused for a new plan."""
        first = self.preregister()
        shutil.rmtree(self.l0 / "ledger")
        try:
            second = Holdout(self.l0).preregister(STUDY, CLAIM + " v2", small_plan(count=2))
        except Exception:
            return
        self.assertNotEqual(second["preregistration"], first["preregistration"])
        self.assertNotEqual(second["commitment"], first["commitment"],
                            "one published commitment now opens two different preregistrations")

    def test_zero_filled_staged_salt_is_not_adopted(self):
        """RED R21-S5: a staged salt.preparing is trusted byte-for-byte, even if all zero."""
        folder = storage._study_directory(self.l0, STUDY)
        fd = os.open(folder / "salt.preparing", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(bytes(32))
        salt = storage.read_salt(self.l0, STUDY, create=True)
        self.assertNotEqual(salt, bytes(32), "an all-zero staged salt was committed as the study secret")


if __name__ == "__main__":
    unittest.main()
