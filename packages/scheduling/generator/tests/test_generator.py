"""Tests for canonical instance@3 generation, black-box ding_m0_ref registration, and determinism."""
from __future__ import annotations

import importlib.util
import json
import unittest
from dataclasses import replace
from pathlib import Path

from packages.scheduling.generator.core import (
    count_triangle_violations,
    generate_batch,
    generate_instance,
    make_ding_m0_rules,
)
from packages.scheduling.generator.spec import (
    DING_27_CONFIGS,
    InstanceConfig,
    ding_replica_v0,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
SAMPLE_54_DIR = Path(__file__).resolve().parents[1] / "sample_54"


def _load_ref_and_validators():
    ref_path = REPO_ROOT / "spec" / "schema-v3" / "ding_m0_ref.py"
    spec = importlib.util.spec_from_file_location("ding_m0_ref_gen_test", ref_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    validators = mod.load_validators(REPO_ROOT / "spec" / "schema-v3" / "schemas")
    return mod, validators


class TestGeneratorAndSample54(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ref, cls.validators = _load_ref_and_validators()
        cls.rules_variants = [
            make_ding_m0_rules(
                rules_id=f"ding-m0-{tt.replace('_', '-')}-{ul.replace('_', '-')}",
                transport_time=tt,
                virtual_unload=ul,
            )
            for tt in ("per_trip", "per_unit_at_batch")
            for ul in ("none", "trip_to_supply")
        ]

    def _assert_registers_cleanly(self, raw_bytes: bytes, expected_digest: str) -> None:
        inst = self.ref.strict_loads(raw_bytes)
        self.assertEqual(self.ref.raw_digest(raw_bytes), expected_digest)
        self.assertEqual(self.ref.digest(inst), expected_digest)
        for rules in self.rules_variants:
            errs = self.ref.register(inst, rules, self.validators)
            self.assertEqual(errs, [], f"register errors under {rules['id']}: {errs}")

    def test_sample_54_blackbox_registration_and_byte_exact_determinism(self) -> None:
        catalog_path = SAMPLE_54_DIR / "catalog.json"
        self.assertTrue(catalog_path.exists(), f"missing draft catalog at {catalog_path}")
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        self.assertEqual(catalog["count"], 54)
        self.assertEqual(catalog["unique_digests"], 54)

        spec = ding_replica_v0()
        self.assertEqual(catalog["generator_spec_digest"], spec.digest())

        # Regenerate fresh 54 instances and verify byte-exact equality with sample_54/
        regen = generate_batch(spec, configs=DING_27_CONFIGS, seeds=(0, 1), namespace="dev")
        regen_map = {item.digest: item for item in regen}
        self.assertEqual(len(regen_map), 54)

        for entry in catalog["entries"]:
            d = entry["instance_digest"]
            inst_path = SAMPLE_54_DIR / entry["path"]
            self.assertTrue(inst_path.exists(), f"missing instance file {inst_path}")
            disk_bytes = inst_path.read_bytes()
            self._assert_registers_cleanly(disk_bytes, d)
            self.assertIn(d, regen_map)
            self.assertEqual(disk_bytes, regen_map[d].raw_bytes, f"regeneration drift on {d}")

    def test_triangle_inequality_modes_and_crn_isolation(self) -> None:
        cfg = InstanceConfig(n=10, m=10, L=2)
        base = ding_replica_v0(tt_triangle_inequality="none")
        rej = ding_replica_v0(tt_triangle_inequality="reject")
        clo = ding_replica_v0(tt_triangle_inequality="shortest_path_closure")

        g_none = generate_instance(base, cfg, seed=0)
        g_rej = generate_instance(rej, cfg, seed=0)
        g_clo = generate_instance(clo, cfg, seed=0)

        for g in (g_none, g_rej, g_clo):
            self._assert_registers_cleanly(g.raw_bytes, g.digest)

        # CRN invariance: changing tt mode must NOT alter jobs, qty, routes, skips, batch_pos, or tp!
        self.assertEqual(g_none.instance["jobs"], g_rej.instance["jobs"])
        self.assertEqual(g_none.instance["jobs"], g_clo.instance["jobs"])

        # Both reject and shortest_path_closure must yield strictly metric symmetric matrices
        for g in (g_rej, g_clo):
            triples, pairs = count_triangle_violations(g.instance["transport"]["matrix"])
            self.assertEqual(triples, 0)
            self.assertEqual(pairs, 0)

    def test_all_major_spec_variants_register_cleanly(self) -> None:
        cfg = InstanceConfig(n=6, m=6, L=2)
        variants = [
            ding_replica_v0(batch_layout="circle"),
            ding_replica_v0(batch_position_policy="uniform_interior_slots"),
            ding_replica_v0(batch_position_policy="uniform_loop_end"),
            ding_replica_v0(batch_position_policy="uniform_loop_boundary"),
            ding_replica_v0(batch_position_policy="fixed_first"),
            ding_replica_v0(batch_position_policy="fixed_last"),
            ding_replica_v0(batch_position_policy="fixed_middle"),
            ding_replica_v0(batch_insert_timing="before_skip"),
            ding_replica_v0(inter_op_buffer_return="always"),
            ding_replica_v0(inter_op_buffer_return="probabilistic", inter_op_buffer_return_bps=3000),
            ding_replica_v0(append_terminal_buffer_op=True),
            ding_replica_v0(skip_sampling_mode="fixed_count_per_job"),
            ding_replica_v0(skip_sampling_mode="fixed_count_per_instance"),
            ding_replica_v0(empty_discrete_job_policy="force_keep_one_random"),
            ding_replica_v0(discrete_p_hierarchy="per_machine"),
            ding_replica_v0(discrete_p_hierarchy="per_job_machine"),
            ding_replica_v0(discrete_p_distribution="continuous_round_half_even"),
            ding_replica_v0(tt_distribution="continuous_round_half_up", tt_symmetric=False),
        ]
        for idx, vspec in enumerate(variants):
            gen = generate_instance(vspec, cfg, seed=idx)
            self._assert_registers_cleanly(gen.raw_bytes, gen.digest)
            if vspec.route.append_terminal_buffer_op:
                for j in gen.instance["jobs"]:
                    self.assertEqual(j["route"][-1]["machine"], "M0")
                    self.assertEqual(j["route"][-1]["p"], 0)
            if vspec.batch_op.position_policy == "fixed_first":
                for j in gen.instance["jobs"]:
                    self.assertEqual(j["route"][0]["machine"], "M6")
            if vspec.batch_op.position_policy == "fixed_last":
                for j in gen.instance["jobs"]:
                    self.assertEqual(j["route"][-1]["machine"], "M6")

    def test_skip_resample_rejection_tracked(self) -> None:
        # Force 95% skip rate on m=3, L=1 (only 2 discrete ops/job -> 90.25% chance both skipped)
        base = ding_replica_v0()
        high_skip = replace(
            base,
            skip=replace(base.skip, rate_bps_override=9500, empty_discrete_job_policy="reject_and_resample_job"),
        )
        gen = generate_instance(high_skip, InstanceConfig(n=6, m=3, L=1), seed=0)
        self._assert_registers_cleanly(gen.raw_bytes, gen.digest)
        self.assertGreater(gen.provenance["skip_stats"]["skip_job_rejections"], 0)
        for j in gen.instance["jobs"]:
            disc_ops = [o for o in j["route"] if o["machine"] in ("M1", "M2")]
            self.assertGreaterEqual(len(disc_ops), 1)


if __name__ == "__main__":
    unittest.main()
