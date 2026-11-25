"""Tests for M1-1 GeneratorSpec v1, dataset partitions (dev, stress-dev, holdout), and anti-leakage."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from packages.scheduling.generator.cli import _load_ding_m0_ref
from packages.scheduling.generator.diagnostics import job_isomorphism_hash
from packages.scheduling.generator.spec import InstanceConfig, is_solo_balanceable
from packages.scheduling.generator.spec_v1 import (
    GAP_CONTRACT_KEYS,
    GENERATOR_SPEC_V1_SCHEMA_ID,
    V1_VERSION,
    VALID_EVIDENCE_STRENGTHS,
    VALID_OWNERS,
    GeneratorSpecV1,
    ding_replica_v1,
    load_generator_spec_v1_validator,
    stress_balance_capacity_conflict_v1,
    stress_staggered_batch_arrival_v1,
    validate_spec_v1,
    validate_spec_v1_dict,
)
from packages.scheduling.generator.v1_cli import verify_v1_tree_blackbox
from packages.scheduling.generator.v1_partitions import (
    generate_all_v1_partitions,
    generate_instance_v1,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
V1_DIR = Path(__file__).resolve().parents[1] / "v1"

EXPECTED_INSTANCE_KEYS = frozenset({"schema", "time_unit", "machines", "robot", "transport", "jobs"})


class TestGeneratorSpecV1AndPartitions(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ref = _load_ding_m0_ref(REPO_ROOT)

    def test_v1_schema_and_gap_contract_completeness(self) -> None:
        load_generator_spec_v1_validator()
        specs = [
            ding_replica_v1(),
            stress_balance_capacity_conflict_v1(),
            stress_staggered_batch_arrival_v1(),
        ]
        for spec in specs:
            validate_spec_v1(spec)
            d = spec.to_dict()
            self.assertEqual(d["schema"], GENERATOR_SPEC_V1_SCHEMA_ID)
            self.assertEqual(d["version"], V1_VERSION)

            # Strict integer-only JCS compatibility (zero floats!)
            raw = spec.canonical_bytes()
            parsed = self.ref.strict_loads(raw)
            self.assertEqual(self.ref.digest(parsed), spec.digest())
            rebuilt = GeneratorSpecV1.from_dict(parsed)
            self.assertEqual(rebuilt.digest(), spec.digest())

            # All G1..G12 and E1..E4 contract entries present and well-typed
            gc = d["gap_contract"]
            self.assertEqual(set(gc.keys()), set(GAP_CONTRACT_KEYS))
            for key in GAP_CONTRACT_KEYS:
                entry = gc[key]
                self.assertIn(entry["owner"], VALID_OWNERS)
                self.assertIn(entry["evidence_strength"], VALID_EVIDENCE_STRENGTHS)
                self.assertTrue(entry["decision"].strip())
                self.assertTrue(entry["basis"].strip())
                self.assertGreaterEqual(len(entry["spec_fields"]), 1)

            # D-008 / A12: default qty transport mode in v1 is enter_exit_bpm_by_q (= rules@3 per_unit_at_batch)
            self.assertEqual(d["rules_contract"]["intended_qty_transport_mode"], "enter_exit_bpm_by_q")
            self.assertIn("per_unit_at_batch", d["rules_contract"]["compatible_ding_m0_transport_times"])

        # D-008 / A12 sensitivity variant enter_bpm_by_q remains supported with distinct spec digest
        sens_spec = ding_replica_v1(intended_qty_transport_mode="enter_bpm_by_q")
        validate_spec_v1(sens_spec)
        self.assertEqual(sens_spec.rules_contract.intended_qty_transport_mode, "enter_bpm_by_q")
        self.assertNotEqual(sens_spec.digest(), ding_replica_v1().digest())

        # Verify DESIGN-v1.0 §6.2 evidence strengths and D-008 G6 contract on ding-replica-v1
        base_gc = ding_replica_v1().to_dict()["gap_contract"]
        self.assertEqual(base_gc["G1"]["evidence_strength"], "strong")
        self.assertEqual(base_gc["G2"]["evidence_strength"], "medium")
        self.assertEqual(base_gc["G3"]["evidence_strength"], "strong")
        self.assertEqual(base_gc["G4"]["evidence_strength"], "weak")
        self.assertEqual(base_gc["G5"]["evidence_strength"], "medium")
        self.assertEqual(base_gc["G6"]["evidence_strength"], "unidentifiable")
        self.assertEqual(base_gc["G6"]["owner"], "rules")
        self.assertIn("enter_exit_bpm_by_q", base_gc["G6"]["decision"])
        self.assertIn("enter_bpm_by_q", base_gc["G6"]["decision"])
        self.assertIn("outbound", base_gc["G6"]["decision"])
        self.assertIn("q=3", base_gc["G6"]["basis"])
        self.assertIn("D-008", base_gc["G6"]["basis"])
        self.assertEqual(base_gc["G7"]["evidence_strength"], "medium")
        self.assertEqual(base_gc["G8"]["evidence_strength"], "weak")
        self.assertEqual(base_gc["G8"]["owner"], "rules")
        self.assertEqual(base_gc["G9"]["evidence_strength"], "design_choice")
        self.assertEqual(base_gc["G10"]["evidence_strength"], "medium")
        self.assertEqual(base_gc["G10"]["owner"], "instance+rules")
        self.assertEqual(base_gc["G11"]["evidence_strength"], "unidentifiable")
        self.assertEqual(base_gc["G11"]["owner"], "rules")
        self.assertEqual(base_gc["G12"]["evidence_strength"], "medium")
        self.assertEqual(base_gc["E1"]["owner"], "instance+rules")
        self.assertEqual(base_gc["E2"]["evidence_strength"], "strong")
        self.assertEqual(base_gc["E3"]["owner"], "protocol")
        self.assertEqual(base_gc["E4"]["owner"], "instance")

    def test_v1_invalid_specs_rejected(self) -> None:
        base = ding_replica_v1().to_dict()

        # Missing gap contract key
        missing_g11 = copy.deepcopy(base)
        del missing_g11["gap_contract"]["G11"]
        with self.assertRaises(ValueError):
            validate_spec_v1_dict(missing_g11)

        # Invalid evidence strength
        bad_ev = copy.deepcopy(base)
        bad_ev["gap_contract"]["G6"]["evidence_strength"] = "guessed"
        with self.assertRaises(ValueError):
            validate_spec_v1_dict(bad_ev)

        # Invalid owner
        bad_owner = copy.deepcopy(base)
        bad_owner["gap_contract"]["G1"]["owner"] = "solver"
        with self.assertRaises(ValueError):
            validate_spec_v1_dict(bad_owner)

        # Unknown spec field referenced in gap_contract
        bad_ref = copy.deepcopy(base)
        bad_ref["gap_contract"]["G1"]["spec_fields"].append("topology.does_not_exist")
        with self.assertRaises(ValueError):
            validate_spec_v1_dict(bad_ref)

        # Balance stress profile weights not summing to 10000
        bad_bal = stress_balance_capacity_conflict_v1().to_dict()
        bad_bal["stress_profile"]["small_lot_weights_bps"][0] += 1
        with self.assertRaises(ValueError):
            validate_spec_v1_dict(bad_bal)

        # Staggered stress profile with overlapping early/late pre-batch p ranges
        bad_stag = stress_staggered_batch_arrival_v1().to_dict()
        bad_stag["stress_profile"]["early_pre_batch_p_max_ticks"] = 45
        with self.assertRaises(ValueError):
            validate_spec_v1_dict(bad_stag)

    def test_v1_smoke_generation_and_blackbox_register(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            smoke_dir = Path(tmp) / "v1_smoke"
            gen = generate_all_v1_partitions(smoke_dir, smoke=True)
            self.assertEqual(gen["dev_count"], 6)
            self.assertEqual(gen["stress_balance_count"], 2)
            self.assertEqual(gen["stress_staggered_count"], 2)
            self.assertEqual(gen["holdout_instances_generated"], 0)
            verif = verify_v1_tree_blackbox(smoke_dir, REPO_ROOT, smoke=True)
            self.assertEqual(verif["total_instances_verified"], 10)
            self.assertEqual(verif["total_register_calls_passed"], 40)
            self.assertTrue(verif["byte_exact_regeneration_passed"])
            self.assertTrue(verif["holdout_spec_only_verified"])

    def test_v1_committed_partitions_full_blackbox_and_byte_exact_regen(self) -> None:
        self.assertTrue(V1_DIR.exists(), f"missing v1 partitions directory at {V1_DIR}")
        verif = verify_v1_tree_blackbox(V1_DIR, REPO_ROOT, smoke=False)
        self.assertEqual(verif["per_partition_counts"]["dev"], 135)
        self.assertEqual(verif["per_partition_counts"]["stress_dev/balance_capacity_conflict"], 15)
        self.assertEqual(verif["per_partition_counts"]["stress_dev/staggered_batch_arrival"], 15)
        self.assertEqual(verif["total_instances_verified"], 165)
        self.assertEqual(verif["total_register_calls_passed"], 660)
        self.assertTrue(verif["strict_loads_passed"])
        self.assertTrue(verif["holdout_spec_only_verified"])
        self.assertTrue(verif["byte_exact_regeneration_passed"])

        # Confirm ZERO metadata keys leak into any committed instance@3 file
        for rel in (
            "dev",
            "stress_dev/balance_capacity_conflict",
            "stress_dev/staggered_batch_arrival",
        ):
            cat = json.loads((V1_DIR / rel / "catalog.json").read_text(encoding="utf-8"))
            for entry in cat["entries"]:
                inst = json.loads((V1_DIR / rel / entry["path"]).read_text(encoding="utf-8"))
                self.assertEqual(set(inst.keys()), EXPECTED_INSTANCE_KEYS)

    def test_v1_dev_diagnostics_and_sample54_comparison(self) -> None:
        diag = json.loads((V1_DIR / "dev" / "diagnostics.json").read_text(encoding="utf-8"))
        self.assertEqual(diag["generator_spec_id"], "ding-replica-v1")
        self.assertEqual(diag["generator_spec_version"], "1.0.0")
        self.assertEqual(diag["generator_spec_digest"], ding_replica_v1().digest())
        self.assertEqual(len(diag["per_stratum_counts"]), 27)
        self.assertTrue(all(v == 5 for v in diag["per_stratum_counts"].values()))

        summary = diag["summary"]
        self.assertEqual(summary["n_instances"], 135)
        self.assertEqual(summary["duplicates_and_isomorphism"]["exact_unique_digests"], 135)
        self.assertEqual(summary["duplicates_and_isomorphism"]["unique_job_iso_hashes"], 135)
        self.assertEqual(summary["skip_rates_by_L"]["1"]["skipped_discrete_ops"], 0)
        self.assertTrue(summary["skip_rates_by_L"]["2"]["nominal_within_95_ci"])
        self.assertTrue(summary["skip_rates_by_L"]["5"]["nominal_within_95_ci"])

        tt_cmp = diag["tt_triangle_inequality_comparison"]
        self.assertEqual(tt_cmp["n_instances_per_mode"], 135)
        self.assertTrue(tt_cmp["crn_non_tt_fields_identical"])
        self.assertEqual(tt_cmp["modes"]["reject"]["transport_matrix"]["violating_pairs"], 0)
        self.assertEqual(tt_cmp["modes"]["shortest_path_closure"]["transport_matrix"]["violating_pairs"], 0)

        cmp54 = diag["comparison_vs_wp11_sample_54"]
        self.assertEqual(cmp54["counts"]["v1_dev_instances"], 135)
        self.assertEqual(cmp54["counts"]["sample_54_instances"], 54)
        self.assertEqual(cmp54["cross_version_isolation"]["exact_digest_overlap"], 0)
        self.assertEqual(cmp54["cross_version_isolation"]["job_iso_overlap"], 0)

    def test_stress_balance_capacity_conflict_structural_predicates(self) -> None:
        pdir = V1_DIR / "stress_dev" / "balance_capacity_conflict"
        diag = json.loads((pdir / "diagnostics.json").read_text(encoding="utf-8"))
        cat = json.loads((pdir / "catalog.json").read_text(encoding="utf-8"))
        self.assertEqual(cat["count"], 15)

        sm = diag["stress_metrics"]
        self.assertEqual(set(sm["capacity_counts"].keys()), {"6", "8"})
        self.assertEqual(set(sm["layout_counts"].keys()), {"cross", "circle"})
        self.assertTrue(sm["overall"]["all_mixed_parity_not_all_odd"])
        self.assertTrue(sm["overall"]["all_solo_balanceable_with_virtual"])
        # Genuinely stressful vs dev baseline (where pair collision == 0.0 and q==c-1 == 0.0)
        self.assertGreater(sm["overall"]["pair_capacity_collision_rate_mean"], 0.45)
        self.assertEqual(sm["dev_baseline_contrast"]["pair_capacity_collision_rate_mean"], 0.0)
        self.assertGreater(sm["by_layout"]["circle"]["q_eq_c_minus_1_share_mean"], 0.20)
        self.assertGreater(sm["by_layout"]["circle"]["naturally_unbalanced_solo_share_mean"], 0.35)
        self.assertGreater(sm["overall"]["feasible_pairs_hitting_c_with_virtual_rate_mean"], 0.15)
        self.assertLess(sm["overall"]["odd_qty_fraction_mean"], 0.80)

        # Verify per-instance feasibility and non-degenerate structure directly on instance JSONs
        for entry in cat["entries"]:
            inst = json.loads((pdir / entry["path"]).read_text(encoding="utf-8"))
            bm = next(m for m in inst["machines"] if m["kind"] == "batch")
            cap, lay = bm["capacity"], bm["layout"]
            self.assertIn(cap, (6, 8))
            self.assertIn(lay, ("cross", "circle"))
            qtys = [j["qty"] for j in inst["jobs"]]
            self.assertTrue(all(1 <= q <= cap for q in qtys))
            self.assertTrue(all(is_solo_balanceable(lay, cap, q) for q in qtys))
            self.assertIn(cap - 1, qtys)
            self.assertIn(1, qtys)
            self.assertTrue(any(q % 2 == 0 for q in qtys) and any(q % 2 == 1 for q in qtys))

    def test_stress_staggered_batch_arrival_structural_predicates(self) -> None:
        pdir = V1_DIR / "stress_dev" / "staggered_batch_arrival"
        diag = json.loads((pdir / "diagnostics.json").read_text(encoding="utf-8"))
        cat = json.loads((pdir / "catalog.json").read_text(encoding="utf-8"))
        self.assertEqual(cat["count"], 15)

        sm = diag["stress_metrics"]
        self.assertTrue(sm["all_strictly_separated_cohorts"])
        self.assertGreaterEqual(sm["cohort_gap_ticks_min"], 100)
        self.assertGreater(sm["cohort_gap_ticks_mean"], 500.0)
        self.assertGreater(sm["bimodal_gap_ratio_mean"], 0.65)
        self.assertGreater(
            sm["bimodal_gap_ratio_mean"],
            sm["dev_baseline_contrast"]["bimodal_gap_ratio_mean"] * 1.8,
        )
        self.assertLessEqual(sm["early_pre_batch_p_mean_ticks"], 15.0)
        self.assertGreaterEqual(sm["late_pre_batch_p_mean_ticks"], 40.0)

        for entry in cat["entries"]:
            self.assertIn(entry["stratum"]["L"], (2, 5))
            inst = json.loads((pdir / entry["path"]).read_text(encoding="utf-8"))
            kinds = {m["id"]: m["kind"] for m in inst["machines"]}
            for j in inst["jobs"]:
                for o in j["route"]:
                    if kinds[o["machine"]] == "discrete":
                        self.assertGreaterEqual(o["p"], 1)
                        self.assertLessEqual(o["p"], 70)

    def test_holdout_spec_only_and_anti_leakage_isolation(self) -> None:
        holdout_dir = V1_DIR / "holdout"
        files = sorted(p.relative_to(holdout_dir).as_posix() for p in holdout_dir.rglob("*") if p.is_file())
        self.assertEqual(files, ["generator_spec.json", "holdout_spec.json"])
        self.assertFalse((holdout_dir / "instances").exists())

        hspec = self.ref.strict_loads((holdout_dir / "holdout_spec.json").read_bytes())
        self.assertEqual(hspec["namespace"], "holdout")
        self.assertEqual(hspec["instances_generated"], 0)
        self.assertEqual(hspec["instances_committed"], 0)
        self.assertEqual(hspec["strata_count"], 27)
        self.assertEqual(hspec["generator_spec_digest"], ding_replica_v1().digest())

        # Cross-partition isolation reported in stress_dev/index.json
        idx = self.ref.strict_loads((V1_DIR / "stress_dev" / "index.json").read_bytes())
        iso = idx["cross_partition_isolation"]
        self.assertEqual(iso["total_instances"], 219)
        self.assertEqual(iso["unique_exact_digests"], 219)
        self.assertEqual(iso["unique_job_iso_hashes"], 219)
        self.assertTrue(iso["zero_exact_duplicates"])
        self.assertTrue(iso["zero_job_isomorphisms"])

        # In-memory verification that holdout namespace + secret salt is disjoint from dev
        dev_cat = json.loads((V1_DIR / "dev" / "catalog.json").read_text(encoding="utf-8"))
        dev_digests = {e["instance_digest"] for e in dev_cat["entries"]}
        dev_isos = {
            job_isomorphism_hash(json.loads((V1_DIR / "dev" / e["path"]).read_text(encoding="utf-8")))
            for e in dev_cat["entries"]
        }
        probe = generate_instance_v1(
            ding_replica_v1(),
            InstanceConfig(n=6, m=3, L=1),
            seed=0,
            namespace="holdout",
            salt="test-in-memory-ephemeral-salt",
        )
        self.assertNotIn(probe.digest, dev_digests)
        self.assertNotIn(job_isomorphism_hash(probe.instance), dev_isos)


if __name__ == "__main__":
    unittest.main()
