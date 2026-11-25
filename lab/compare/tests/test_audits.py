"""Synthetic arithmetic fixtures, independent of the manuscript transcription."""
from decimal import Decimal
from pathlib import Path
import unittest

from lab.compare.audits import GRID, FIG8, audit_fig8, audit_table6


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

    def test_fig8_uses_archived_diagnostic(self):
        root = Path(__file__).resolve().parents[3]
        report = audit_fig8(root / FIG8)
        qty = report["paper_reported_batch_quantities"]
        self.assertEqual((qty["cross_sum"], qty["circle_sum"], report["difference"]), (41, 39, 2))
        self.assertIs(report["individual_q_readable_from_pixels"], False)


if __name__ == "__main__":
    unittest.main()
