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
        salt = secrets.token_bytes(32)
        manifest, objects, rules = d.derive_batch(plan, salt)
        cfg = InstanceConfig(6, 3, 1)
        for i, entry in enumerate(manifest["entries"]):
            payload = json.dumps(["sapper-lab/holdout/derived-seed@1", canonical_digest(plan), cfg.key, i],
                                 separators=(",", ":")).encode("utf-8")
            seed = int.from_bytes(hmac.new(salt, payload, hashlib.sha256).digest()[:6], "big")
            item = generate_instance_v1(ding_replica_v1(), cfg, seed, namespace="holdout", salt=salt.hex())
            self.assertTrue(item.raw_bytes == objects[entry["instance"]])
            self.assertTrue(entry["instance"] == canonical_digest(item.instance))
            self.assertTrue(all(salt.hex() not in canonical_jcs(x).decode() for x in [manifest, item.instance, rules]))
            self.assertEqual(entry["replicate"], i)
        self.assertEqual(len(objects), 2)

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

    def test_colliding_screen_is_terminal_for_this_derivation(self):
        inputs = d.pilot_plan()
        inputs["strata"] = inputs["strata"][:1]
        plan, salt = d.freeze_plan(inputs), secrets.token_bytes(32)
        manifest, _, _ = d.derive_batch(plan, salt)
        collision = {("exact", manifest["entries"][0]["instance"])}
        with patch.object(d, "_public_signatures", return_value=collision), \
                patch.object(d, "generate_instance_v1", wraps=generate_instance_v1) as generate:
            with self.assertRaisesRegex(d.CollisionError, "^holdout batch rejected: exact$"):
                d.derive_batch(plan, salt)
            self.assertEqual(generate.call_count, 1)


if __name__ == "__main__":
    unittest.main()
