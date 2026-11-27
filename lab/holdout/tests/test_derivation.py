"""Check the public replay recipe without writing holdout bytes or test salts to disk."""
from copy import deepcopy
import hashlib
import hmac
import json
import secrets
import unittest
from unittest.mock import patch

from lab.holdout import derivation as d
from packages.scheduling.generator.spec import InstanceConfig, canonical_digest, canonical_jcs
from packages.scheduling.generator.spec_v1 import ding_replica_v1
from packages.scheduling.generator.v1_partitions import generate_instance_v1


class DerivationTest(unittest.TestCase):
    def test_coordinates_and_pins(self):
        inputs = d.pilot_plan()
        frozen = d.freeze_plan(inputs)
        self.assertEqual(len(frozen["strata"]), 9)
        self.assertEqual(d.freeze_plan(dict(inputs, strata=inputs["strata"][::-1])), frozen)
        self.assertEqual(d.freeze_plan(frozen), frozen)
        for invalid in (dict(inputs, strata=[]),
                        dict(inputs, strata=inputs["strata"] * 2),
                        dict(inputs, strata=[dict(inputs["strata"][0], count=True)]),
                        dict(inputs, extra=True), dict(frozen, holdout_spec="changed")):
            with self.assertRaises(ValueError):
                d.freeze_plan(invalid)

    def test_independent_seed_mapping_and_safe_manifest(self):
        inputs = d.pilot_plan()
        inputs["strata"] = [{"n": 6, "m": 3, "L": 1, "count": 2}]
        plan = d.freeze_plan(inputs)
        self.assertEqual(plan["max_salt_epochs"], d.DEFAULT_MAX_SALT_EPOCHS)
        salt = secrets.token_bytes(32)
        manifest, objects, rules = d.derive_batch(plan, salt)
        self.assertEqual((manifest["salt_epoch"], manifest["rejected_epochs"]), (0, []))
        # Independent re-implementation of the documented protocol (derivation.py docstring).
        epoch = hmac.new(salt, json.dumps(["sapper-lab/holdout/salt-epoch@1", 0], separators=(",", ":")).encode(),
                         hashlib.sha256).digest()
        cfg = InstanceConfig(6, 3, 1)
        for i, entry in enumerate(manifest["entries"]):
            payload = json.dumps(["sapper-lab/holdout/derived-seed@1", canonical_digest(plan), cfg.key, i],
                                 separators=(",", ":")).encode("utf-8")
            seed = int.from_bytes(hmac.new(epoch, payload, hashlib.sha256).digest()[:6], "big")
            item = generate_instance_v1(ding_replica_v1(), cfg, seed, namespace="holdout", salt=epoch.hex())
            self.assertTrue(item.raw_bytes == objects[entry["instance"]])
            self.assertTrue(entry["instance"] == canonical_digest(item.instance))
            for secret in (salt.hex(), epoch.hex()):
                self.assertTrue(all(secret not in canonical_jcs(x).decode() for x in [manifest, item.instance, rules]))
            self.assertEqual(entry["replicate"], i)
        self.assertEqual(len(objects), 2)

    def test_epoch_salts_are_domain_separated(self):
        salt = secrets.token_bytes(32)
        keys = {d.epoch_salt(salt, e) for e in range(d.MAX_SALT_EPOCHS)}
        self.assertEqual(len(keys), d.MAX_SALT_EPOCHS)
        self.assertNotIn(salt, keys)
        for bad in (-1, d.MAX_SALT_EPOCHS, True, 1.0):
            with self.assertRaises(ValueError):
                d.epoch_salt(salt, bad)

    def test_derivation_code_is_pinned(self):
        frozen = d.freeze_plan(d.pilot_plan())
        self.assertEqual(set(frozen["derivation_sources"]), {"lab/holdout/derivation.py", "lab/dataset/verify.py"})
        changed = dict(frozen, derivation_sources=dict(frozen["derivation_sources"],
                                                       **{"lab/holdout/derivation.py": "sha256:" + "0" * 64}))
        with self.assertRaises(ValueError):
            d.freeze_plan(changed)
        with self.assertRaises(ValueError):
            d.derive_batch(changed, secrets.token_bytes(32))
        for epochs in (0, 65, True, "8"):
            with self.assertRaises(ValueError):
                d.freeze_plan(dict(d.pilot_plan(), max_salt_epochs=epochs))
        self.assertEqual(d.freeze_plan(dict(d.pilot_plan(), max_salt_epochs=3))["max_salt_epochs"], 3)

    def test_timing_perturbation_detected_without_equal_exact_digest(self):
        raw = (d.GEN / d.PUBLIC[0] / "catalog.json").read_bytes()
        item = json.loads(raw)["entries"][0]
        parent = json.loads((d.GEN / d.PUBLIC[0] / item["path"]).read_bytes())
        variant = deepcopy(parent)
        for job in variant["jobs"]:
            for op in job["route"]:
                if op["p"] > 0:
                    op["p"] += 1
        overlap = set(d._signatures(parent, {})) & set(d._signatures(variant, {}))
        self.assertIn("parent_skeleton", {kind for kind, _ in overlap})
        self.assertNotIn("exact", {kind for kind, _ in overlap})

    def test_collision_rejects_the_epoch_and_draws_the_next(self):
        inputs = d.pilot_plan()
        inputs["strata"] = inputs["strata"][:1]
        plan, salt = d.freeze_plan(inputs), secrets.token_bytes(32)
        manifest, _, _ = d.derive_batch(plan, salt)
        collision = {("exact", manifest["entries"][0]["instance"])}
        with patch.object(d, "_public_signatures", return_value=collision), \
                patch.object(d, "generate_instance_v1", wraps=generate_instance_v1) as generate:
            moved, _, _ = d.derive_batch(plan, salt)
            # Epoch 0 stops at its first (colliding) draw; epoch 1 draws once.
            self.assertEqual(generate.call_count, 2)
        self.assertEqual(moved["salt_epoch"], 1)
        self.assertEqual(moved["rejected_epochs"], [{"salt_epoch": 0, "reason": "screen_collision", "kinds": ["exact"]}])
        self.assertNotEqual(moved["entries"], manifest["entries"])

    def test_exhausted_epochs_reject_the_study(self):
        plan = d.freeze_plan(dict(d.pilot_plan(), max_salt_epochs=3))

        class Everything(set):
            def __and__(self, other):
                return {m for m in other if m[0] == "parent_skeleton"}

        with patch.object(d, "_public_signatures", return_value=Everything()):
            with self.assertRaises(d.EpochsExhausted) as caught:
                d.derive_batch(plan, secrets.token_bytes(32))
        self.assertEqual([r["salt_epoch"] for r in caught.exception.rejections], [0, 1, 2])
        self.assertTrue(isinstance(caught.exception, d.CollisionError))

    # Found offline (test-only): epoch 0 of SIBLINGS_PLAN under this salt holds two
    # independent members that share a parent_skeleton and nothing with the public partitions.
    SIBLINGS_SALT = bytes.fromhex("ca639de408db9da646b393c60bdd9ee8028618bb398f363e60ea7664ac549200")
    SIBLINGS_PLAN = {"schema": d.PLAN, "rules_id": "ding-m0-per-unit-at-batch-none",
                     "strata": [{"n": 6, "m": 3, "L": 1, "count": 50}]}

    def test_within_batch_skeleton_siblings_are_not_rejected(self):
        """Two independent holdout draws sharing a skeleton are not leakage (holdout_spec screens public partitions)."""
        plan = d.freeze_plan(self.SIBLINGS_PLAN)
        manifest, objects, _ = d.derive_batch(plan, self.SIBLINGS_SALT)
        self.assertEqual((manifest["salt_epoch"], len(objects)), (0, 50))
        skeletons = [dict(d._signatures(json.loads(raw), {}))["parent_skeleton"] for raw in objects.values()]
        self.assertLess(len(set(skeletons)), len(skeletons), "fixture no longer contains a skeleton-sharing pair")

    def test_within_batch_duplicate_member_rejects_the_epoch(self):
        # Treat the skeleton as the duplicate criterion to exercise the within-batch path on real draws.
        plan = d.freeze_plan(self.SIBLINGS_PLAN)
        with patch.object(d, "DUPLICATE_KINDS", frozenset({"exact", "job_isomorphism", "parent_skeleton"})):
            manifest, _, _ = d.derive_batch(plan, self.SIBLINGS_SALT)
        self.assertEqual(manifest["rejected_epochs"][0],
                         {"salt_epoch": 0, "reason": "duplicate_member", "kinds": ["parent_skeleton"]})
        self.assertGreaterEqual(manifest["salt_epoch"], 1)


if __name__ == "__main__":
    unittest.main()
