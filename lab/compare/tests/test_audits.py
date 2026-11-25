"""Synthetic arithmetic fixtures, independent of the manuscript transcription."""
from decimal import Decimal
from pathlib import Path
import json
from tempfile import TemporaryDirectory
import unittest

from lab.compare.audits import GRID, FIG8, MEANS, audit_fig8, audit_table6, collect_audits, render_audits


class ExternalAuditsTest(unittest.TestCase):
    def setUp(self):
        self.rows = []
        self.footer, self.prose = {}, {}
        for alg in ("BGA", "IGA", "MCO-GA", "IMOEA/D"):
            self.footer[alg] = "13.00"
            self.prose[alg] = "12.65"
        for i, cfg in enumerate(sorted(GRID)):
            self.rows.append((*cfg, {alg: Decimal(i) for alg in self.footer}))

    def test_recompute_including_footer_disagreement(self):
        self.footer["IGA"] = "13.10"
        result = audit_table6(self.rows, self.footer, self.prose)
        for alg, out in result["algorithms"].items():
            self.assertEqual(out["mean_6dp"], "13.000000")
            self.assertEqual(out["mean_minus_prose_6dp"], "0.350000")
            self.assertEqual(out["footer_matches"], alg != "IGA")
        self.assertEqual(result["algorithms"]["IGA"]["footer_minus_prose"], "0.45")

    def test_complete_grid_required(self):
        with self.assertRaises(ValueError):
            audit_table6(self.rows[:-1], self.footer, self.prose)
        with self.assertRaises(ValueError):
            audit_table6(self.rows[:-1] + self.rows[:1], self.footer, self.prose)

    def test_pending_and_recomputed_are_distinct(self):
        root = Path(__file__).resolve().parents[3]
        with TemporaryDirectory() as tmp:
            isolated_root = Path(tmp)
            (isolated_root / FIG8).parent.mkdir(parents=True)
            (isolated_root / FIG8).write_bytes((root / FIG8).read_bytes())
            report = collect_audits(isolated_root)
            self.assertEqual(report["table6"]["status"], "pending_m1_7a")
            self.assertIn("待核验", render_audits(report))
            def cells(values, label):
                return {key: {"value": str(values[name]), "provenance": {
                    "table": "Table 6", "row": label, "col": name, "pdf_page": 12, "journal_page": 344,
                }} for key, name in MEANS.items()}
            rows = []
            for n, m, loops, means in self.rows:
                label = f"{n}x{m}x{loops}"
                rows.append({"n": n, "m": m, "L": loops, "config": label, "cells": cells(means, label)})
            payload = {
                "schema": "fsp-bpm-lb-t/paper-tables@1", "data_class": "paper_reported",
                "usage_restriction": "external_diagnostic_only_not_for_generator_fitting",
                "table_6": {"column_labels": MEANS, "rows": rows,
                            "printed_average_row": {"cells": cells(self.footer, "Average")}},
                "section_5_3_4_prose": {"reported_averages": {
                    key: {"value": self.prose[name], "provenance": {
                        "section": "5.3.4", "field": f"average_objective.{key}",
                        "pdf_page": 14, "journal_page": 346}}
                    for key, name in MEANS.items()}},
            }
            (Path(tmp) / "tables_6_7_8.json").write_text(json.dumps(payload))
            report = collect_audits(root, tmp)
            self.assertEqual(report["table6"]["status"], "recomputed")
            self.assertIn("0.350000", render_audits(report))
            self.assertNotIn("待核验", render_audits(report))
            payload["section_5_3_4_prose"]["reported_averages"]["bga_mu"]["provenance"]["field"] = "average_objective.iga_mu"
            (Path(tmp) / "tables_6_7_8.json").write_text(json.dumps(payload))
            with self.assertRaises(ValueError):
                collect_audits(root, tmp)

    def test_explicit_directory_without_table_fails(self):
        root = Path(__file__).resolve().parents[3]
        with TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(FileNotFoundError, "tables_6_7_8.json"):
                collect_audits(root, tmp)

    def test_fig8_uses_archived_diagnostic(self):
        root = Path(__file__).resolve().parents[3]
        report = audit_fig8(root / FIG8)
        qty = report["paper_reported_batch_quantities"]
        self.assertEqual((qty["cross_sum"], qty["circle_sum"], report["difference"]), (41, 39, 2))
        self.assertIs(report["individual_q_readable_from_pixels"], False)


if __name__ == "__main__":
    unittest.main()
