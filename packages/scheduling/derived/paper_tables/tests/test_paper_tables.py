"""Tests for M1-7a Ding et al. (2024) paper-reported Tables 6, 7, 8 and self-consistency audits."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from packages.scheduling.derived.paper_tables.audit import (
    DATA_PATH,
    SCHEMA_ID,
    SCHEMA_PATH,
    USAGE_RESTRICTION,
    compute_self_consistency_audit,
    load_paper_tables,
    validate_paper_tables,
)

PKG_DIR = Path(__file__).resolve().parent.parent
EXPECTED_PDF_SHA256 = "sha256:de4b6b507292a16c24b61db7b1db7a7e277cd3192a2deab4b8cc7315d448b99f"
FORBIDDEN_MEDIA_EXTS = frozenset(
    {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp", ".gif", ".pdf", ".ppm", ".pgm", ".pbm"}
)


class TestPaperTablesSchemaAndProvenance(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = load_paper_tables()

    def test_schema_validation_and_metadata_invariants(self) -> None:
        self.assertTrue(DATA_PATH.exists(), "tables_6_7_8.json must exist")
        self.assertTrue(SCHEMA_PATH.exists(), "paper-tables-v1.schema.json must exist")
        validate_paper_tables(self.data, SCHEMA_PATH)

        self.assertEqual(self.data["schema"], SCHEMA_ID)
        self.assertEqual(self.data["data_class"], "paper_reported")
        self.assertEqual(self.data["usage_restriction"], USAGE_RESTRICTION)
        self.assertEqual(self.data["source"]["pdf_sha256"], EXPECTED_PDF_SHA256)
        self.assertFalse(self.data["source"]["contains_images_or_screenshots"])

        # Double-entry reconciliation guarantees
        rec = self.data["double_entry_reconciliation"]
        self.assertEqual(len(rec["transcribers"]), 2)
        self.assertEqual(rec["table_cells_compared"], 587)
        self.assertEqual(rec["table_cell_discrepancies"], 0)

    def test_every_single_cell_carries_exact_page_table_row_col_provenance(self) -> None:
        # Table 6: 27 rows + Average x 12 cols = 336 cells
        t6 = self.data["table_6"]
        self.assertEqual(len(t6["rows"]), 27)
        t6_count = 0
        for row in t6["rows"]:
            self.assertEqual(set(row["cells"].keys()), set(t6["columns"]))
            for col in t6["columns"]:
                cell = row["cells"][col]
                prov = cell["provenance"]
                self.assertEqual(prov["pdf_page"], 12)
                self.assertEqual(prov["journal_page"], 344)
                self.assertEqual(prov["table"], "Table 6")
                self.assertEqual(prov["row"], row["config"])
                self.assertEqual(prov["col"], t6["column_labels"][col])
                t6_count += 1
        for col in t6["columns"]:
            prov = t6["printed_average_row"]["cells"][col]["provenance"]
            self.assertEqual(prov["pdf_page"], 12)
            self.assertEqual(prov["journal_page"], 344)
            self.assertEqual(prov["table"], "Table 6")
            self.assertEqual(prov["row"], "Average")
            self.assertEqual(prov["col"], t6["column_labels"][col])
            t6_count += 1
        self.assertEqual(t6_count, 336)

        # Table 7: 9 rows x 3 cols = 27 cells
        t7 = self.data["table_7"]
        self.assertEqual(len(t7["rows"]), 9)
        t7_count = 0
        for row in t7["rows"]:
            self.assertEqual(set(row["cells"].keys()), set(t7["columns"]))
            for col in t7["columns"]:
                cell = row["cells"][col]
                prov = cell["provenance"]
                self.assertEqual(prov["pdf_page"], 13)
                self.assertEqual(prov["journal_page"], 345)
                self.assertEqual(prov["table"], "Table 7")
                self.assertEqual(prov["row"], row["config"])
                self.assertEqual(prov["col"], t7["column_labels"][col])
                t7_count += 1
        self.assertEqual(t7_count, 27)
        # Verify row 1 (6x3x1) has the two zero-variance blank cells
        r1 = t7["rows"][0]
        self.assertEqual(r1["config"], "6x3x1")
        self.assertEqual(r1["cells"]["imoead_vs_bga"]["relation"], "lt")
        self.assertEqual(r1["cells"]["imoead_vs_bga"]["value"], 0.01)
        self.assertEqual(r1["cells"]["mcoga_vs_bga"]["relation"], "blank")
        self.assertIsNone(r1["cells"]["mcoga_vs_bga"]["value"])
        self.assertEqual(r1["cells"]["iga_vs_bga"]["relation"], "blank")
        self.assertIsNone(r1["cells"]["iga_vs_bga"]["value"])

        # Table 8: 27 rows + Average x 8 cols = 224 cells
        t8 = self.data["table_8"]
        self.assertEqual(len(t8["rows"]), 27)
        t8_count = 0
        for row in t8["rows"]:
            self.assertEqual(set(row["cells"].keys()), set(t8["columns"]))
            for col in t8["columns"]:
                cell = row["cells"][col]
                prov = cell["provenance"]
                self.assertEqual(prov["pdf_page"], 14)
                self.assertEqual(prov["journal_page"], 346)
                self.assertEqual(prov["table"], "Table 8")
                self.assertEqual(prov["row"], row["config"])
                self.assertEqual(prov["col"], t8["column_labels"][col])
                t8_count += 1
        for col in t8["columns"]:
            prov = t8["printed_average_row"]["cells"][col]["provenance"]
            self.assertEqual(prov["pdf_page"], 14)
            self.assertEqual(prov["journal_page"], 346)
            self.assertEqual(prov["table"], "Table 8")
            self.assertEqual(prov["row"], "Average")
            self.assertEqual(prov["col"], t8["column_labels"][col])
            t8_count += 1
        self.assertEqual(t8_count, 224)

    def test_self_consistency_audit_recomputed_matches_pinned_facts(self) -> None:
        recomputed = compute_self_consistency_audit(self.data)
        self.assertEqual(recomputed, self.data["self_consistency_audit"])

        # 1. Table 6 bottom row matches 27-row column means within ±0.01 across all 12 cols
        for col, chk in recomputed["table_6_column_means_vs_printed_average"].items():
            self.assertTrue(chk["matches_within_0_01"], f"Table 6 col {col}: {chk}")

        # 2. DESIGN §6.3 ①: all four §5.3.4 prose averages are uniformly 0.35 below Table 6 bottom row
        item1 = recomputed["design_6_3_item1_table6_vs_section_5_3_4_prose"]
        self.assertTrue(item1["all_four_printed_diffs_equal_0_35"])
        self.assertTrue(item1["table_6_bottom_matches_27_rows"])
        self.assertEqual(item1["by_algorithm"]["imoead_mu"]["table_6_printed_average"], 246.61)
        self.assertEqual(item1["by_algorithm"]["imoead_mu"]["section_5_3_4_prose"], 246.26)
        self.assertEqual(item1["by_algorithm"]["mcoga_mu"]["table_6_printed_average"], 221.00)
        self.assertEqual(item1["by_algorithm"]["mcoga_mu"]["section_5_3_4_prose"], 220.65)
        self.assertEqual(item1["by_algorithm"]["iga_mu"]["table_6_printed_average"], 206.39)
        self.assertEqual(item1["by_algorithm"]["iga_mu"]["section_5_3_4_prose"], 206.04)
        self.assertEqual(item1["by_algorithm"]["bga_mu"]["table_6_printed_average"], 197.47)
        self.assertEqual(item1["by_algorithm"]["bga_mu"]["section_5_3_4_prose"], 197.12)

        # 3. DESIGN §6.3 ③: 9.18% == (16.88 + 7.65 + 3.01) / 3
        item3 = recomputed["design_6_3_item3_9_18_pct_claim"]
        self.assertTrue(item3["matches_unweighted_mean_of_three_baselines"])
        self.assertEqual(item3["reported_overall_pct"], 9.18)
        self.assertAlmostEqual(item3["unweighted_mean_of_reported_pairwise_pct"], 9.18, places=6)
        self.assertEqual(item3["strongest_baseline_reduction_pct"], 3.01)

        # 4. Row-level derived columns & cross-table BGA == c=12 identity
        rd = recomputed["table_6_row_derived_columns_check"]
        self.assertEqual(rd["anomalies_exceeding_0_015"], [])
        self.assertLess(rd["max_abs_cv_diff_pct"], 0.01)
        self.assertLess(rd["max_abs_reduction_diff_pct"], 0.01)

        cc = recomputed["table_6_bga_vs_table_8_c12_cross_check"]
        self.assertTrue(cc["all_27_rows_mu_sigma_identical"])
        self.assertTrue(cc["average_row_identical"])
        self.assertEqual(cc["mismatch_count"], 0)

        # 5. Table 8 bottom row matches 27-row column means within ±0.01 across all 8 cols
        for col, chk in recomputed["table_8_column_means_vs_printed_average"].items():
            self.assertTrue(chk["matches_within_0_01"], f"Table 8 col {col}: {chk}")

        # 6. DESIGN §6.4 Table 8 external diagnostics (pinned exact values, including L=1 sign -4.19!)
        d64 = recomputed["design_6_4_table_8_external_diagnostics"]
        self.assertEqual(d64["c24_worse_than_c12_total"], 20)
        self.assertEqual(d64["c24_better_than_c12_total"], 7)
        self.assertEqual(d64["c24_tie_c12_total"], 0)

        self.assertEqual(d64["by_L"]["1"]["c24_worse_than_c12"], 5)
        self.assertEqual(d64["by_L"]["2"]["c24_worse_than_c12"], 6)
        self.assertEqual(d64["by_L"]["5"]["c24_worse_than_c12"], 9)

        # Stratified mean(mu_24 - mu_12): -4.19 / +4.77 / +34.57
        self.assertEqual(d64["by_L"]["1"]["mean_diff_c24_minus_c12_round2"], -4.19)
        self.assertEqual(d64["by_L"]["2"]["mean_diff_c24_minus_c12_round2"], 4.77)
        self.assertEqual(d64["by_L"]["5"]["mean_diff_c24_minus_c12_round2"], 34.57)

        # Stratified mean(mu_6 - mu_12): +39.28 / +25.21 / -4.08
        self.assertEqual(d64["by_L"]["1"]["mean_diff_c6_minus_c12_round2"], 39.28)
        self.assertEqual(d64["by_L"]["2"]["mean_diff_c6_minus_c12_round2"], 25.21)
        self.assertEqual(d64["by_L"]["5"]["mean_diff_c6_minus_c12_round2"], -4.08)

        # Stratified mean(mu_circle - mu_12): -0.62 / -0.88 / -1.34
        self.assertEqual(d64["by_L"]["1"]["mean_diff_circle_minus_c12_round2"], -0.62)
        self.assertEqual(d64["by_L"]["2"]["mean_diff_circle_minus_c12_round2"], -0.88)
        self.assertEqual(d64["by_L"]["5"]["mean_diff_circle_minus_c12_round2"], -1.34)


class TestCopyrightAndRedactionGuards(unittest.TestCase):
    def test_zero_image_or_pdf_files_under_paper_tables_dir(self) -> None:
        offending = [
            str(p.relative_to(PKG_DIR))
            for p in PKG_DIR.rglob("*")
            if p.is_file() and p.suffix.lower() in FORBIDDEN_MEDIA_EXTS
        ]
        self.assertEqual(offending, [], f"Forbidden image/PDF files found: {offending}")

    def test_no_personal_paths_or_embedded_images_in_text_files(self) -> None:
        forbidden = ("/Users/", "/home/", "C:\\Users\\", "data:image/", "/9j/4AAQ", "iVBORw0KGgo")
        self_path = Path(__file__).resolve()
        for path in PKG_DIR.rglob("*"):
            if not path.is_file() or path.resolve() == self_path:
                continue
            if path.suffix.lower() not in {".py", ".json", ".txt", ".md"}:
                continue
            content = path.read_text(encoding="utf-8")
            for tok in forbidden:
                self.assertNotIn(tok, content, f"Forbidden token {tok!r} in {path.relative_to(PKG_DIR)}")


if __name__ == "__main__":
    unittest.main()
