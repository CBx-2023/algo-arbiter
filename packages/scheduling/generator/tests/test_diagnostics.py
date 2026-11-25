"""Tests for structural diagnostics, isomorphism detection, and Appendix A matrix audit."""
from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from packages.scheduling.generator.core import generate_batch, generate_instance
from packages.scheduling.generator.diagnostics import (
    compare_tt_triangle_modes,
    diagnose_batch,
    inspect_transport_matrix,
    job_isomorphism_hash,
)
from packages.scheduling.generator.spec import DING_27_CONFIGS, InstanceConfig, ding_replica_v0

REPO_ROOT = Path(__file__).resolve().parents[4]


class TestDiagnostics(unittest.TestCase):
    def test_appendix_a_exact_four_triangle_violations(self) -> None:
        """Cross-check triangle inequality auditor against Appendix A's documented 4 pairs."""
        app_a_path = REPO_ROOT / "spec" / "schema-v3" / "examples" / "cases" / "appendix-a-units" / "instance.json"
        app_a = json.loads(app_a_path.read_text(encoding="utf-8"))
        info = inspect_transport_matrix(app_a["transport"]["order"], app_a["transport"]["matrix"])
        self.assertTrue(info["symmetric"])
        self.assertTrue(info["diag_zero"])
        self.assertEqual(info["violating_pairs_1hop"], 4)
        self.assertEqual(info["violating_pairs_shortest_path"], 4)
        pairs = sorted(tuple(d["indices"]) for d in info["violating_pairs_detail"])
        self.assertEqual(pairs, [(0, 8), (1, 2), (4, 5), (7, 8)])

    def test_job_renumbering_isomorphism_detection(self) -> None:
        spec = ding_replica_v0()
        g = generate_instance(spec, InstanceConfig(n=6, m=3, L=2), seed=0)
        inst_perm = copy.deepcopy(g.instance)
        # Reverse job order and renumber IDs J1..J6 and J{i}.{k}
        inst_perm["jobs"] = list(reversed(inst_perm["jobs"]))
        for idx, j in enumerate(inst_perm["jobs"], start=1):
            j["id"] = f"J{idx}"
            for k, o in enumerate(j["route"], start=1):
                o["id"] = f"J{idx}.{k}"

        self.assertNotEqual(g.instance, inst_perm)
        self.assertEqual(job_isomorphism_hash(g.instance), job_isomorphism_hash(inst_perm))

    def test_sample_54_diagnostics_invariants_and_tt_comparison(self) -> None:
        spec = ding_replica_v0()
        batch = generate_batch(spec, configs=DING_27_CONFIGS, seeds=(0, 1), namespace="dev")
        diag = diagnose_batch(batch)

        self.assertEqual(diag["n_instances"], 54)
        self.assertEqual(diag["n_total_jobs"], 558)
        self.assertEqual(diag["duplicates_and_isomorphism"]["exact_unique_digests"], 54)
        self.assertEqual(diag["duplicates_and_isomorphism"]["unique_job_iso_hashes"], 54)
        self.assertTrue(diag["byte_bounds"]["all_within_abs_cap"])
        self.assertTrue(diag["transport_matrix"]["all_symmetric"])
        self.assertTrue(diag["transport_matrix"]["all_diag_zero"])
        self.assertTrue(diag["transport_matrix"]["all_offdiag_positive"])
        self.assertEqual(diag["skip_rates_by_L"]["1"]["skipped_discrete_ops"], 0)
        self.assertTrue(diag["skip_rates_by_L"]["2"]["nominal_within_95_ci"])
        self.assertTrue(diag["skip_rates_by_L"]["5"]["nominal_within_95_ci"])

        # Controlled 3-mode TT comparison on small subset for fast test runtime
        subset = [InstanceConfig(6, 3, 1), InstanceConfig(10, 6, 2), InstanceConfig(15, 10, 1)]
        cmp = compare_tt_triangle_modes(spec, configs=subset, seeds=(0, 1), namespace="dev")
        self.assertTrue(cmp["crn_non_tt_fields_identical"])
        self.assertEqual(cmp["modes"]["reject"]["transport_matrix"]["violating_pairs"], 0)
        self.assertEqual(cmp["modes"]["shortest_path_closure"]["transport_matrix"]["violating_pairs"], 0)


if __name__ == "__main__":
    unittest.main()
