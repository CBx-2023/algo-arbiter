"""Offline unit tests for M1-11 CRN verification and preregistered D1/D2 statistics."""
from __future__ import annotations

import importlib.util
import math
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_mod(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


run_batch = _load_mod("m1_11_run_batch", "experiments/m1-replication/run_batch.py")
analyze = _load_mod("m1_11_analyze", "experiments/m1-replication/analyze.py")


class ReplicationPlanUnitTests(unittest.TestCase):
    def test_d1_loads_54_verified_dev_instances(self):
        cases = run_batch.load_d1_cases()
        self.assertEqual(len(cases), 54)
        configs = {c["config"] for c in cases}
        self.assertEqual(len(configs), 27)
        for cfg in configs:
            seeds = sorted(c["instance_seed"] for c in cases if c["config"] == cfg)
            self.assertEqual(seeds, [0, 1])

    def test_d2_crn_capacity_variants_are_strictly_byte_identical_except_capacity(self):
        cases, check = run_batch.build_d2_crn_cases()
        self.assertEqual(len(cases), 27)
        self.assertEqual(check["verified_configs"], 9)
        self.assertTrue(check["c12_matches_dev_catalog"])
        self.assertTrue(check["raw_jcs_byte_identical_except_batch_capacity"])
        self.assertEqual({c["m"] for c in cases}, {6})
        self.assertEqual({c["batch_capacity"] for c in cases}, {6, 12, 24})

    def test_spearman_rho_exact_and_ties(self):
        self.assertAlmostEqual(analyze.spearman_rho([1, 2, 3, 4], [10, 20, 30, 40]), 1.0, places=12)
        self.assertAlmostEqual(analyze.spearman_rho([1, 2, 3, 4], [40, 30, 20, 10]), -1.0, places=12)
        # Tied values use average ranks cleanly without crashing.
        r_tie = analyze.spearman_rho([1, 1, 3, 4], [1, 2, 3, 4])
        self.assertGreater(r_tie, 0.9)
        rho, lo, hi, skipped = analyze.bootstrap_spearman_ci(
            list(range(27)), [x * 2.0 + 1.0 for x in range(27)], n_resamples=500, seed=42
        )
        self.assertAlmostEqual(rho, 1.0, places=12)
        self.assertAlmostEqual(lo, 1.0, places=12)
        self.assertAlmostEqual(hi, 1.0, places=12)
        self.assertEqual(skipped, 0)

    def test_paper_tables_match_preregistered_d2_reference_numbers(self):
        paper = analyze.load_paper_tables(analyze.DEFAULT_PAPER_TABLES)
        self.assertEqual(len(paper["table_6"]), 27)
        self.assertEqual(len(paper["table_8"]), 27)
        # Verify synthetic compute_diagnostics reproduces exact plan Table 8 reference numbers
        # AND properly excludes wall-truncated runs from main analysis.
        rows = []
        # Populate 162 D1 rows + 81 D2 rows, marking 1 D1 run truncated.
        idx = 0
        for cfg, p6 in sorted(paper["table_6"].items()):
            for iseed in (0, 1):
                for seed in (1001, 1002, 1003):
                    idx += 1
                    # s0 = paper - 5.0 min, s1 = paper + 5.0 min => mean = paper, sd(ddof=1) = sqrt(50) ~ 7.071
                    val_min = p6["bga_mu"] + (-5.0 if iseed == 0 else 5.0)
                    trunc = (cfg == "15x10x5" and iseed == 1 and seed == 1003)
                    rows.append({
                        "cohort": "diag1", "name": f"{cfg}_s{iseed}", "config": cfg,
                        "n": p6["n"], "m": p6["m"], "L": p6["L"], "instance_seed": iseed,
                        "batch_capacity": 12, "instance_digest": f"sha256:{idx:064x}",
                        "seed": seed, "run_id": f"r-{idx:032x}", "status": "valid",
                        "outcome_state": "completed", "selection_outcome": "selected",
                        "objective_ticks": int(round(val_min * 10)), "objective_min": val_min,
                        "objective_matches_claim": True, "accepted_count": 1, "signed_verdict_count": 1,
                        "iterations_completed": 96 if trunc else 100,
                        "stop_reason": "deadline" if trunc else "max_iter",
                        "wall_truncated": trunc, "solver_elapsed_ms": 59000 if trunc else 1000,
                        "cpu_seconds": 1.0, "wall_seconds": 1.0,
                        "sealed_ms": idx * 200, "deadline_ms": idx * 200 + 180000,
                        "close_confirmed_ms": idx * 200 + 1000, "close_kind": "natural",
                    })
        for n in (6, 10, 15):
            for L in (1, 2, 5):
                cfg = f"{n}x6x{L}"
                p8 = paper["table_8"][cfg]
                for cap, col in ((6, "c6_mu"), (12, "c12_mu"), (24, "c24_mu")):
                    for seed in (1001, 1002, 1003):
                        idx += 1
                        val_min = p8[col]
                        rows.append({
                            "cohort": "diag2", "name": f"{cfg}_s0_c{cap}", "config": cfg,
                            "n": n, "m": 6, "L": L, "instance_seed": 0,
                            "batch_capacity": cap, "instance_digest": f"sha256:{idx:064x}",
                            "seed": seed, "run_id": f"r-{idx:032x}", "status": "valid",
                            "outcome_state": "completed", "selection_outcome": "selected",
                            "objective_ticks": int(round(val_min * 10)), "objective_min": val_min,
                            "objective_matches_claim": True, "accepted_count": 1, "signed_verdict_count": 1,
                            "iterations_completed": 100, "stop_reason": "max_iter",
                            "wall_truncated": False, "solver_elapsed_ms": 1000,
                            "cpu_seconds": 1.0, "wall_seconds": 1.0,
                            "sealed_ms": idx * 200, "deadline_ms": idx * 200 + 180000,
                            "close_confirmed_ms": idx * 200 + 1000, "close_kind": "natural",
                        })

        diag = analyze.compute_diagnostics(rows, paper)
        self.assertEqual(len(diag["truncated_or_excluded_runs"]), 1)
        self.assertEqual(diag["valid_complete_runs"], 242)
        self.assertAlmostEqual(diag["d1a"]["spearman_rho"], 1.0, places=12)
        self.assertEqual(diag["d1b"]["in_interval_count"], 27)
        row_0 = diag["d1b"]["rows"][0]
        self.assertAlmostEqual(row_0["our_sd_ddof1"], math.sqrt(50.0), places=9)
        by_L = {s["L"]: s for s in diag["d2"]["by_L"]}
        self.assertEqual(by_L[1]["paper_all9_worse"], "5/9")
        self.assertEqual(by_L[2]["paper_all9_worse"], "6/9")
        self.assertEqual(by_L[5]["paper_all9_worse"], "9/9")
        self.assertAlmostEqual(by_L[1]["paper_all9_d24_12"], -4.19, places=2)
        self.assertAlmostEqual(by_L[2]["paper_all9_d24_12"], +4.77, places=2)
        self.assertAlmostEqual(by_L[5]["paper_all9_d24_12"], +34.57, places=2)
        self.assertAlmostEqual(by_L[1]["paper_all9_d6_12"], +39.28, places=2)
        self.assertAlmostEqual(by_L[2]["paper_all9_d6_12"], +25.21, places=2)
        self.assertAlmostEqual(by_L[5]["paper_all9_d6_12"], -4.08, places=2)


if __name__ == "__main__":
    unittest.main()
