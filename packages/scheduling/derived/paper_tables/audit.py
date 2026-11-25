"""Loader, JSON Schema validator, and deterministic self-consistency auditor for Ding et al. (2024) Tables 6, 7, 8.

All data in `tables_6_7_8.json` is strictly `paper_reported` numerical data for
DESIGN-v1.0 §6.4 external diagnostics — NEVER for generator parameter fitting.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DATA_PATH = HERE / "tables_6_7_8.json"
SCHEMA_PATH = HERE / "schema" / "paper-tables-v1.schema.json"
SCHEMA_ID = "fsp-bpm-lb-t/paper-tables@1"
USAGE_RESTRICTION = "external_diagnostic_only_not_for_generator_fitting"


def load_paper_tables(path: Path | None = None) -> dict[str, Any]:
    target = path or DATA_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def validate_paper_tables(payload: dict[str, Any], schema_path: Path | None = None) -> None:
    import jsonschema

    sp = schema_path or SCHEMA_PATH
    schema = json.loads(sp.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(payload)


def compute_self_consistency_audit(payload: dict[str, Any]) -> dict[str, Any]:
    """Deterministically recompute all M1-7a / DESIGN §6.3 ①③ / §6.4 checks from transcribed cells.

    Records facts strictly without altering any printed paper value.
    """
    t6 = payload["table_6"]
    t8 = payload["table_8"]
    prose = payload["section_5_3_4_prose"]

    t6_rows = t6["rows"]
    t6_avg_cells = t6["printed_average_row"]["cells"]
    t8_rows = t8["rows"]
    t8_avg_cells = t8["printed_average_row"]["cells"]

    # 1. Table 6: 27-row recomputed means vs printed Average row
    t6_col_checks: dict[str, dict[str, Any]] = {}
    for col in t6["columns"]:
        mean_v = sum(float(r["cells"][col]["value"]) for r in t6_rows) / len(t6_rows)
        printed = float(t6_avg_cells[col]["value"])
        diff = printed - mean_v
        t6_col_checks[col] = {
            "recomputed_mean": round(mean_v, 6),
            "recomputed_round2": round(mean_v, 2),
            "printed_average": printed,
            "printed_minus_recomputed": round(diff, 6),
            "matches_within_0_01": abs(diff) <= 0.01,
        }

    # 2. DESIGN §6.3 ①: Table 6 vs Section 5.3.4 prose averages
    by_alg: dict[str, dict[str, Any]] = {}
    for col in ("imoead_mu", "mcoga_mu", "iga_mu", "bga_mu"):
        recomp = t6_col_checks[col]["recomputed_mean"]
        pr_t6 = float(t6_avg_cells[col]["value"])
        pr_prose = float(prose["reported_averages"][col]["value"])
        by_alg[col] = {
            "recomputed_27_rows": round(recomp, 4),
            "table_6_printed_average": pr_t6,
            "section_5_3_4_prose": pr_prose,
            "table_6_minus_prose": round(pr_t6 - pr_prose, 2),
            "recomputed_minus_prose": round(recomp - pr_prose, 4),
        }
    item1 = {
        "by_algorithm": by_alg,
        "all_four_printed_diffs_equal_0_35": all(
            abs(v["table_6_minus_prose"] - 0.35) < 1e-9 for v in by_alg.values()
        ),
        "table_6_bottom_matches_27_rows": all(
            t6_col_checks[c]["matches_within_0_01"] for c in ("imoead_mu", "mcoga_mu", "iga_mu", "bga_mu")
        ),
    }

    # 3. DESIGN §6.3 ③: 9.18% = (16.88 + 7.65 + 3.01) / 3
    rep_pair = [
        float(prose["reported_reductions_pct"]["vs_imoead"]["value"]),
        float(prose["reported_reductions_pct"]["vs_mcoga"]["value"]),
        float(prose["reported_reductions_pct"]["vs_iga"]["value"]),
    ]
    rep_overall = float(prose["reported_reductions_pct"]["overall"]["value"])
    unweighted_rep = sum(rep_pair) / 3.0
    unweighted_recomp = (
        t6_col_checks["red_imoead_pct"]["recomputed_mean"]
        + t6_col_checks["red_mcoga_pct"]["recomputed_mean"]
        + t6_col_checks["red_iga_pct"]["recomputed_mean"]
    ) / 3.0
    item3 = {
        "reported_overall_pct": rep_overall,
        "reported_pairwise_pct": rep_pair,
        "unweighted_mean_of_reported_pairwise_pct": round(unweighted_rep, 6),
        "unweighted_mean_of_recomputed_27_rows_pct": round(unweighted_recomp, 6),
        "matches_unweighted_mean_of_three_baselines": abs(round(unweighted_rep, 2) - rep_overall) < 1e-9,
        "strongest_baseline_name": "IGA",
        "strongest_baseline_reduction_pct": float(prose["reported_reductions_pct"]["vs_iga"]["value"]),
    }

    # 4. Table 6 row-level derived columns (cv and makespan reductions)
    max_cv_diff = 0.0
    max_red_diff = 0.0
    anomalies: list[dict[str, Any]] = []
    for r in t6_rows:
        c = r["cells"]
        bga_mu = float(c["bga_mu"]["value"])
        bga_sig = float(c["bga_sigma"]["value"])
        cv_pr = float(c["bga_cv_pct"]["value"])
        cv_calc = 100.0 * bga_sig / bga_mu
        cv_err = abs(cv_calc - cv_pr)
        if cv_err > max_cv_diff:
            max_cv_diff = cv_err
        if cv_err > 0.015:
            anomalies.append({"config": r["config"], "col": "bga_cv_pct", "printed": cv_pr, "recomputed": round(cv_calc, 4)})
        for alg_col, red_col in (
            ("imoead_mu", "red_imoead_pct"),
            ("mcoga_mu", "red_mcoga_pct"),
            ("iga_mu", "red_iga_pct"),
        ):
            alg_mu = float(c[alg_col]["value"])
            red_pr = float(c[red_col]["value"])
            red_calc = 100.0 * (alg_mu - bga_mu) / alg_mu
            r_err = abs(red_calc - red_pr)
            if r_err > max_red_diff:
                max_red_diff = r_err
            if r_err > 0.015:
                anomalies.append({"config": r["config"], "col": red_col, "printed": red_pr, "recomputed": round(red_calc, 4)})

    row_derived = {
        "max_abs_cv_diff_pct": round(max_cv_diff, 4),
        "max_abs_reduction_diff_pct": round(max_red_diff, 4),
        "anomalies_exceeding_0_015": anomalies,
    }

    # 5. Cross-table BGA (Table 6) vs c=12 (Table 8)
    mismatches = 0
    for r6, r8 in zip(t6_rows, t8_rows):
        if (
            r6["config"] != r8["config"]
            or r6["cells"]["bga_mu"]["value"] != r8["cells"]["c12_mu"]["value"]
            or r6["cells"]["bga_sigma"]["value"] != r8["cells"]["c12_sigma"]["value"]
        ):
            mismatches += 1
    avg_identical = (
        t6_avg_cells["bga_mu"]["value"] == t8_avg_cells["c12_mu"]["value"]
        and t6_avg_cells["bga_sigma"]["value"] == t8_avg_cells["c12_sigma"]["value"]
    )
    cross_check = {
        "all_27_rows_mu_sigma_identical": mismatches == 0,
        "average_row_identical": avg_identical,
        "mismatch_count": mismatches,
    }

    # 6. Table 8: 27-row recomputed means vs printed Average row
    t8_col_checks: dict[str, dict[str, Any]] = {}
    for col in t8["columns"]:
        mean_v = sum(float(r["cells"][col]["value"]) for r in t8_rows) / len(t8_rows)
        printed = float(t8_avg_cells[col]["value"])
        diff = printed - mean_v
        t8_col_checks[col] = {
            "recomputed_mean": round(mean_v, 6),
            "recomputed_round2": round(mean_v, 2),
            "printed_average": printed,
            "printed_minus_recomputed": round(diff, 6),
            "matches_within_0_01": abs(diff) <= 0.01,
        }

    # 7. DESIGN §6.4: Table 8 external diagnostics
    by_L: dict[str, dict[str, Any]] = {}
    total_worse = 0
    total_better = 0
    total_tie = 0
    for L_val in (1, 2, 5):
        sub = [r for r in t8_rows if r["L"] == L_val]
        worse_cfgs = [r["config"] for r in sub if float(r["cells"]["c24_mu"]["value"]) > float(r["cells"]["c12_mu"]["value"])]
        better_cnt = sum(1 for r in sub if float(r["cells"]["c24_mu"]["value"]) < float(r["cells"]["c12_mu"]["value"]))
        tie_cnt = sum(1 for r in sub if float(r["cells"]["c24_mu"]["value"]) == float(r["cells"]["c12_mu"]["value"]))
        total_worse += len(worse_cfgs)
        total_better += better_cnt
        total_tie += tie_cnt

        d24_12 = sum(float(r["cells"]["c24_mu"]["value"]) - float(r["cells"]["c12_mu"]["value"]) for r in sub) / len(sub)
        d6_12 = sum(float(r["cells"]["c6_mu"]["value"]) - float(r["cells"]["c12_mu"]["value"]) for r in sub) / len(sub)
        dcir_12 = sum(float(r["cells"]["circle_mu"]["value"]) - float(r["cells"]["c12_mu"]["value"]) for r in sub) / len(sub)
        by_L[str(L_val)] = {
            "count": len(sub),
            "c24_worse_than_c12": len(worse_cfgs),
            "c24_better_than_c12": better_cnt,
            "c24_tie_c12": tie_cnt,
            "c24_worse_configs": worse_cfgs,
            "mean_diff_c24_minus_c12": round(d24_12, 6),
            "mean_diff_c24_minus_c12_round2": round(d24_12, 2),
            "mean_diff_c6_minus_c12": round(d6_12, 6),
            "mean_diff_c6_minus_c12_round2": round(d6_12, 2),
            "mean_diff_circle_minus_c12": round(dcir_12, 6),
            "mean_diff_circle_minus_c12_round2": round(dcir_12, 2),
        }

    overall_d24 = sum(float(r["cells"]["c24_mu"]["value"]) - float(r["cells"]["c12_mu"]["value"]) for r in t8_rows) / len(t8_rows)
    overall_d6 = sum(float(r["cells"]["c6_mu"]["value"]) - float(r["cells"]["c12_mu"]["value"]) for r in t8_rows) / len(t8_rows)
    overall_dcir = sum(float(r["cells"]["circle_mu"]["value"]) - float(r["cells"]["c12_mu"]["value"]) for r in t8_rows) / len(t8_rows)

    design_6_4 = {
        "c24_worse_than_c12_total": total_worse,
        "c24_better_than_c12_total": total_better,
        "c24_tie_c12_total": total_tie,
        "total_configs": len(t8_rows),
        "overall_mean_diff_c24_minus_c12": round(overall_d24, 6),
        "overall_mean_diff_c6_minus_c12": round(overall_d6, 6),
        "overall_mean_diff_circle_minus_c12": round(overall_dcir, 6),
        "by_L": by_L,
    }

    return {
        "policy": "record_facts_only_never_modify_printed_paper_values",
        "table_6_column_means_vs_printed_average": t6_col_checks,
        "design_6_3_item1_table6_vs_section_5_3_4_prose": item1,
        "design_6_3_item3_9_18_pct_claim": item3,
        "table_6_row_derived_columns_check": row_derived,
        "table_6_bga_vs_table_8_c12_cross_check": cross_check,
        "table_8_column_means_vs_printed_average": t8_col_checks,
        "design_6_4_table_8_external_diagnostics": design_6_4,
    }


def main() -> int:
    data = load_paper_tables()
    validate_paper_tables(data)
    recomputed = compute_self_consistency_audit(data)
    if recomputed != data["self_consistency_audit"]:
        print("ERROR: committed self_consistency_audit differs from recomputed audit!", file=sys.stderr)
        return 1
    print(json.dumps(recomputed, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
