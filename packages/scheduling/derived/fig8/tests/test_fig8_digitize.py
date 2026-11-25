"""Tests for Fig. 8 pixel segmentation digitization (M1-4).

Covers:
1. Committed `fig8_bars.json` schema validation, provenance, error bounds, structural
   consistency, flow conservation, and DESIGN §6.3 item 2 audit (runs without
   `LAB_PAPER_PDF` or `PIL`).
2. Anti-image copyright & personal-path redaction guard over `packages/scheduling/derived/fig8/`.
3. Pure-numpy synthetic Gantt image tests (frame + interior gridlines + bottom ticks,
   5 lanes, adjacent differently-colored direct-touch and white-bordered bars,
   internal text strokes, zero-duration M0 markers, stacked M3 batch composites,
   right-margin legend, and simulated blur -> 100% recovery within error bounds).
4. Optional live-PDF determinism test when `LAB_PAPER_PDF` and `PIL`/`pypdf` are available.
"""
from __future__ import annotations

import importlib.util
import json
import os
import unittest
from pathlib import Path

import numpy as np

from packages.scheduling.derived.fig8.digitize import (
    SCHEMA_ID,
    USAGE_RESTRICTION,
    digitize_image_array,
    digitize_pdf,
    validate_against_schema,
)

FIG8_DIR = Path(__file__).resolve().parent.parent
COMMITTED_JSON = FIG8_DIR / "fig8_bars.json"
SCHEMA_PATH = FIG8_DIR / "schema" / "fig8-bars-v1.schema.json"

FORBIDDEN_IMAGE_EXTS = frozenset(
    {
        ".jpg",
        ".jpeg",
        ".png",
        ".bmp",
        ".tif",
        ".tiff",
        ".webp",
        ".gif",
        ".pdf",
        ".ppm",
        ".pgm",
        ".pbm",
    }
)
EXPECTED_PDF_SHA256 = "sha256:de4b6b507292a16c24b61db7b1db7a7e277cd3192a2deab4b8cc7315d448b99f"


def _blur_horizontal(arr: np.ndarray, kernel: np.ndarray) -> np.ndarray:
    """Apply a 1D horizontal convolution kernel purely in numpy."""
    pad = len(kernel) // 2
    f = arr.astype(np.float64)
    padded = np.pad(f, ((0, 0), (pad, pad), (0, 0)), mode="edge")
    out = np.zeros_like(f)
    for k_i, w in enumerate(kernel):
        out += w * padded[:, k_i : k_i + arr.shape[1], :]
    return np.clip(np.round(out), 0, 255).astype(np.uint8)


def _make_synthetic_gantt(
    *,
    use_gridlines: bool = True,
    blur_kernel: np.ndarray | None = None,
) -> tuple[np.ndarray, dict[str, list[tuple[float, float, tuple[int, int, int]]]]]:
    """Build a synthetic 5-lane RGB Gantt image purely in memory with known ground truth."""
    h, w = 440, 1080
    img = np.full((h, w, 3), 255, dtype=np.uint8)

    # Frame: left spine x=[80..81], right spine x=[982..983] -> inner half-max boundaries at x=81.5 and x=981.5
    # Exact span = 900.0 px = 90.0 min => 10.0 px/min.
    origin_x = 81.5
    px_per_min = 10.0
    y_top, y_bot = 20, 372  # interior y=[22..370] -> height 349 px (~70 px/lane)

    # Draw 2-px symmetric vertical gridlines centered at origin_x + t*10.0 (e.g. 181.5 -> cols 181,182)
    # OR bottom exterior ticks centered at origin_x + t*10.0
    if use_gridlines:
        for t in range(10, 90, 10):
            gx = int(np.floor(origin_x + t * px_per_min))
            img[y_top + 2 : y_bot, gx : gx + 2, :] = 205
    else:
        for t in range(0, 91, 10):
            tx = int(np.floor(origin_x + t * px_per_min))
            img[y_bot + 1 : y_bot + 8, tx : tx + 2, :] = 0

    # Palette (5 distinct colors including a neutral medium gray!)
    c1 = (239, 85, 59)   # red
    c2 = (99, 110, 251)  # blue
    c3 = (165, 165, 165) # neutral gray
    c4 = (255, 192, 0)   # amber
    c5 = (93, 103, 92)   # dark sage

    # 5 equal-spaced lane bands inside [22..370]:
    # Robot: [32..80], M0: [102..150], M1: [172..220], M2: [242..290], M3: [312..360]
    lane_ys = {
        "Robot": (32, 80),
        "M0": (102, 150),
        "M1": (172, 220),
        "M2": (242, 290),
        "M3": (312, 360),
    }

    def x_edge(t: float) -> int:
        # Pixel index whose left half-pixel boundary (idx - 0.5) equals origin_x + t * px_per_min
        return int(round(origin_x + t * px_per_min + 0.5))

    def draw_bar(lane: str, t0: float, t1: float, color: tuple[int, int, int]) -> None:
        ya, yb = lane_ys[lane]
        img[ya : yb + 1, x_edge(t0) : x_edge(t1), :] = color

    # Ground-truth bars:
    # Robot: two DIRECT-TOUCHING differently-colored bars [2.0, 5.0] + [5.0, 8.5],
    #        plus white-separated [12.0, 15.0] and [15.2, 18.0] (2-px gap), and [30.0, 32.0]
    robot_gt = [
        (2.0, 5.0, c1),
        (5.0, 8.5, c2),
        (12.0, 15.0, c3),
        (15.2, 18.0, c4),
        (30.0, 32.0, c5),
    ]
    for t0, t1, col in robot_gt:
        draw_bar("Robot", t0, t1, col)

    # M0: two zero-duration faint pale-blue hairline markers at t=8.5 and t=32.0
    m0_gt = [(8.5, 8.5, (238, 243, 249)), (32.0, 32.0, (238, 243, 249))]
    for t0, _, col in m0_gt:
        ya, yb = lane_ys["M0"]
        x = int(round(origin_x + t0 * px_per_min))
        img[ya : yb + 1, x : x + 1, :] = col

    # M1: two discrete bars, first with an internal dark text label in its center!
    m1_gt = [(5.0, 12.0, c1), (18.0, 27.5, c4)]
    for t0, t1, col in m1_gt:
        draw_bar("M1", t0, t1, col)
    # Paint dark text stroke inside first M1 bar (centered vertically, 2 px wide)
    ya_m1, yb_m1 = lane_ys["M1"]
    mid_y = (ya_m1 + yb_m1) // 2
    txt_x = x_edge(8.5)
    img[mid_y - 6 : mid_y + 7, txt_x : txt_x + 2, :] = 15

    # M2: two discrete bars
    m2_gt = [(15.0, 24.0, c3), (32.0, 41.0, c5)]
    for t0, t1, col in m2_gt:
        draw_bar("M2", t0, t1, col)

    # M3: two 15.0-min vertically stacked batch composites!
    # Batch 1 [10.0, 25.0]: 2 stacked sub-bars (c1, c2)
    # Batch 2 [45.0, 60.0]: 3 stacked sub-bars (c3, c4, c5)
    m3_gt = [(10.0, 25.0, c1), (45.0, 60.0, c3)]
    ya_m3, yb_m3 = lane_ys["M3"]
    xa1, xb1 = x_edge(10.0), x_edge(25.0)
    mid_m3 = (ya_m3 + yb_m3) // 2
    img[ya_m3:mid_m3, xa1:xb1, :] = c1
    img[mid_m3 + 1 : yb_m3 + 1, xa1:xb1, :] = c2

    xa2, xb2 = x_edge(45.0), x_edge(60.0)
    h3 = (yb_m3 - ya_m3 + 1) // 3
    img[ya_m3 : ya_m3 + h3 - 1, xa2:xb2, :] = c3
    img[ya_m3 + h3 : ya_m3 + 2 * h3 - 1, xa2:xb2, :] = c4
    img[ya_m3 + 2 * h3 : yb_m3 + 1, xa2:xb2, :] = c5

    # Optional simulated horizontal blur inside plot interior
    if blur_kernel is not None:
        interior = img[y_top + 2 : y_bot, 82:982, :]
        img[y_top + 2 : y_bot, 82:982, :] = _blur_horizontal(interior, blur_kernel)

    # Draw crisp dark plot frame spines on top
    img[y_top : y_top + 2, 80:984, :] = 0
    img[y_bot : y_bot + 2, 80:984, :] = 0
    img[y_top : y_bot + 2, 80:82, :] = 0
    img[y_top : y_bot + 2, 982:984, :] = 0

    # Right-margin legend swatches (5 swatches matching c1..c5)
    for idx, col in enumerate([c1, c2, c3, c4, c5]):
        ly0 = 50 + idx * 45
        img[ly0 : ly0 + 16, 1005:1022, :] = col

    return img, {
        "Robot": robot_gt,
        "M0": m0_gt,
        "M1": m1_gt,
        "M2": m2_gt,
        "M3": m3_gt,
    }


class TestFig8CommittedOutput(unittest.TestCase):
    def test_committed_json_schema_and_invariants(self) -> None:
        self.assertTrue(COMMITTED_JSON.exists(), "fig8_bars.json must exist")
        self.assertTrue(SCHEMA_PATH.exists(), "fig8-bars-v1.schema.json must exist")

        payload = json.loads(COMMITTED_JSON.read_text(encoding="utf-8"))
        validate_against_schema(payload, SCHEMA_PATH)

        self.assertEqual(payload["schema"], SCHEMA_ID)
        self.assertEqual(payload["usage_restriction"], USAGE_RESTRICTION)

        prov = payload["provenance"]
        self.assertEqual(prov["pdf_sha256"], EXPECTED_PDF_SHA256)
        self.assertEqual(prov["page_number"], 15)
        self.assertEqual(prov["xobject_ref"], "215 0 R")
        self.assertEqual(prov["image_width_px"], 1500)
        self.assertEqual(prov["image_height_px"], 1607)
        self.assertEqual(prov["image_filter"], "/DCTDecode")
        self.assertTrue(prov["in_memory_only"])

        # Two panels: cross_layout and circle_layout
        self.assertEqual([p["panel_id"] for p in payload["panels"]], ["cross_layout", "circle_layout"])
        for panel in payload["panels"]:
            self.assertEqual(
                [ln["lane"] for ln in panel["lanes"]],
                ["Robot", "M0", "M1", "M2", "M3"],
            )
            cal = panel["calibration"]
            self.assertEqual(cal["calibration_source"], "interior_vertical_gridlines")
            self.assertGreater(cal["px_per_min"], 13.0)
            self.assertLess(cal["max_residual_px"], 0.15)
            self.assertGreater(len(panel["bars"]), 100)
            for bar in panel["bars"]:
                self.assertGreater(bar["start_error_bound_min"], 0.0)
                self.assertGreater(bar["end_error_bound_min"], 0.0)
                self.assertGreater(bar["duration_error_bound_min"], 0.0)
                self.assertGreaterEqual(bar["end_min"], bar["start_min"])
                self.assertGreaterEqual(bar["duration_min"], 0.0)

        # 11 distinct legend-matched color clusters
        self.assertEqual(len(payload["color_clusters"]), 11)
        for cl in payload["color_clusters"]:
            self.assertIsNotNone(cl["legend_index"])
            self.assertLess(cl["legend_match_rgb_dist"], 3.0)

        # Structural checks
        sc = payload["structural_checks"]
        for pid, exp_rob, exp_m0, exp_ms in [
            ("cross_layout", 69, 29, 88.4),
            ("circle_layout", 66, 26, 89.3),
        ]:
            psc = sc["by_panel"][pid]
            self.assertEqual(
                psc["per_lane_bar_counts"],
                {"Robot": exp_rob, "M0": exp_m0, "M1": 16, "M2": 13, "M3": 4},
            )
            self.assertEqual(psc["m3_stacked_sub_bars_count"], 11)
            self.assertTrue(psc["m3_batch_duration_checks"]["all_within_error_bound"])
            self.assertLess(psc["m3_batch_duration_checks"]["max_abs_residual_min"], 0.1)
            self.assertTrue(psc["makespan"]["within_error_bound_of_paper_makespan"])
            self.assertEqual(psc["makespan"]["paper_reported_makespan_min"], exp_ms)
            self.assertTrue(psc["makespan"]["final_m3_matches_overall_makespan"])
            self.assertEqual(psc["makespan"]["post_final_batch_robot_bars"], 0)
            for ln_ov in psc["non_overlap_checks"].values():
                self.assertTrue(ln_ov["all_non_overlapping_within_error_bounds"])
            fc = psc["flow_conservation_check"]
            self.assertTrue(fc["exact_count_match"])
            self.assertEqual(fc["m1_matched_to_robot_end"], {"matched": 16, "total": 16})
            self.assertEqual(fc["m2_matched_to_robot_end"], {"matched": 13, "total": 13})
            self.assertEqual(fc["m0_matched_to_robot_end"], {"matched": exp_m0, "total": exp_m0})
            self.assertEqual(fc["m3_inbound_robot_transfers_matched"], {"matched": 11, "total": 11})

        cpc = sc["cross_panel_consistency"]
        self.assertTrue(cpc["same_m1_op_count"])
        self.assertTrue(cpc["same_m2_op_count"])
        self.assertTrue(cpc["same_m3_batch_count"])
        self.assertTrue(cpc["same_m3_stacked_sub_bar_count"])
        self.assertTrue(cpc["same_distinct_color_clusters"])
        self.assertLess(cpc["m1_per_cluster_duration_max_diff_min"], 0.1)
        self.assertLess(cpc["m2_per_cluster_duration_max_diff_min"], 0.1)

        # DESIGN §6.3 item 2 audit: factual, honest, zero guessed q_i
        audit = payload["design_6_3_item2_audit"]
        self.assertIsNotNone(audit)
        self.assertFalse(audit["unreadable_from_pixels"]["individual_q_readable_from_pixels"])
        self.assertIsNone(audit["unreadable_from_pixels"]["inferred_q_values"])
        alg = audit["readable_from_pixels"]["algebraic_consistency_checks"]
        self.assertFalse(alg["mutually_consistent"])
        self.assertEqual(alg["total_sum_discrepancy"], 2)
        self.assertTrue(alg["batch1_strict_subset_cross_in_circle"])
        self.assertEqual(alg["batch1_extra_cluster_in_circle"], "C03")
        self.assertEqual(alg["batch1_implied_q_extra_cluster"], -1)
        self.assertEqual(alg["batches2_3_extra_cluster_in_cross"], "C03")
        self.assertEqual(alg["batches2_3_implied_q_extra_cluster"], 1)


class TestCopyrightAndRedactionGuards(unittest.TestCase):
    def test_zero_image_or_pdf_files_under_fig8_dir(self) -> None:
        offending: list[str] = []
        for path in FIG8_DIR.rglob("*"):
            if path.is_file() and path.suffix.lower() in FORBIDDEN_IMAGE_EXTS:
                offending.append(str(path.relative_to(FIG8_DIR)))
        self.assertEqual(offending, [], f"Forbidden image/PDF files found: {offending}")

    def test_no_personal_paths_or_embedded_images_in_text_files(self) -> None:
        forbidden_tokens = [
            "/Users/",
            "/home/",
            "C:\\Users\\",
            "data:image/",
            "/9j/4AAQ",
            "iVBORw0KGgo",
        ]
        # Exclude this test file itself (which lists forbidden tokens as literals)
        self_path = Path(__file__).resolve()
        for path in FIG8_DIR.rglob("*"):
            if not path.is_file() or path.resolve() == self_path:
                continue
            if path.suffix.lower() not in {".py", ".json", ".txt", ".md"}:
                continue
            content = path.read_text(encoding="utf-8")
            for tok in forbidden_tokens:
                self.assertNotIn(
                    tok,
                    content,
                    f"Forbidden token {tok!r} found in {path.relative_to(FIG8_DIR)}",
                )


class TestSyntheticGanttPureNumpy(unittest.TestCase):
    def test_synthetic_gantt_sharp_and_blurred_recovery(self) -> None:
        # 1. Sharp synthetic Gantt with interior gridlines
        sharp_img, gt = _make_synthetic_gantt(use_gridlines=True, blur_kernel=None)
        res_sharp = digitize_image_array(sharp_img)
        validate_against_schema(res_sharp, SCHEMA_PATH)

        # 2. Blurred synthetic Gantt (5-tap Gaussian-like horizontal blur)
        blur_k = np.array([0.08, 0.22, 0.40, 0.22, 0.08], dtype=np.float64)
        blur_img, _ = _make_synthetic_gantt(use_gridlines=True, blur_kernel=blur_k)
        res_blur = digitize_image_array(blur_img)
        validate_against_schema(res_blur, SCHEMA_PATH)

        for label, res in [("sharp", res_sharp), ("blur", res_blur)]:
            self.assertEqual(len(res["panels"]), 1, label)
            panel = res["panels"][0]
            cal = panel["calibration"]
            self.assertEqual(cal["calibration_source"], "interior_vertical_gridlines", label)
            self.assertAlmostEqual(cal["px_per_min"], 10.0, places=2)
            self.assertLess(cal["max_residual_px"], 0.2)

            # 5 legend-matched color clusters
            self.assertEqual(len(res["color_clusters"]), 5, label)

            # Verify 100% bar recovery per lane and strict containment within reported error bounds
            by_lane: dict[str, list[dict]] = {}
            for b in panel["bars"]:
                by_lane.setdefault(b["lane"], []).append(b)

            for lane, expected_bars in gt.items():
                got = by_lane.get(lane, [])
                self.assertEqual(len(got), len(expected_bars), f"{label} lane={lane}")
                for rec, (t0_true, t1_true, _) in zip(got, expected_bars):
                    dur_true = t1_true - t0_true
                    self.assertLessEqual(
                        abs(rec["start_min"] - t0_true),
                        rec["start_error_bound_min"],
                        f"{label} {lane} start err: got {rec['start_min']} vs {t0_true} (bound {rec['start_error_bound_min']})",
                    )
                    self.assertLessEqual(
                        abs(rec["end_min"] - t1_true),
                        rec["end_error_bound_min"],
                        f"{label} {lane} end err: got {rec['end_min']} vs {t1_true} (bound {rec['end_error_bound_min']})",
                    )
                    self.assertLessEqual(
                        abs(rec["duration_min"] - dur_true),
                        rec["duration_error_bound_min"],
                        f"{label} {lane} dur err: got {rec['duration_min']} vs {dur_true} (bound {rec['duration_error_bound_min']})",
                    )

            # Verify stacked M3 sub-bars (2 in batch 1, 3 in batch 2) and 15.0 min check
            m3_bars = by_lane["M3"]
            self.assertEqual([len(b["stacked_sub_bars"]) for b in m3_bars], [2, 3], label)
            m3_chk = res["structural_checks"]["by_panel"][panel["panel_id"]]["m3_batch_duration_checks"]
            self.assertTrue(m3_chk["all_within_error_bound"], label)

        # Verify blur measurably widens transition widths and error bounds relative to sharp image
        sharp_med = res_sharp["error_bound_model"]["summary_across_all_bars"]["edge_error_bound_min_median"]
        blur_med = res_blur["error_bound_model"]["summary_across_all_bars"]["edge_error_bound_min_median"]
        self.assertGreater(blur_med, sharp_med)

    def test_synthetic_bottom_ticks_calibration(self) -> None:
        img, gt = _make_synthetic_gantt(use_gridlines=False, blur_kernel=None)
        res = digitize_image_array(img)
        validate_against_schema(res, SCHEMA_PATH)

        cal = res["panels"][0]["calibration"]
        self.assertEqual(cal["calibration_source"], "bottom_axis_ticks")
        self.assertAlmostEqual(cal["px_per_min"], 10.0, places=2)
        self.assertLess(cal["max_residual_px"], 0.2)

        by_lane: dict[str, list[dict]] = {}
        for b in res["panels"][0]["bars"]:
            by_lane.setdefault(b["lane"], []).append(b)
        for lane, expected_bars in gt.items():
            self.assertEqual(len(by_lane.get(lane, [])), len(expected_bars), lane)


class TestLivePdfDeterminism(unittest.TestCase):
    @unittest.skipUnless(
        bool(os.environ.get("LAB_PAPER_PDF"))
        and Path(os.environ.get("LAB_PAPER_PDF", "")).exists()
        and importlib.util.find_spec("PIL") is not None
        and importlib.util.find_spec("pypdf") is not None,
        "Requires LAB_PAPER_PDF pointing to local read-only paper plus PIL and pypdf",
    )
    def test_live_pdf_matches_committed_fig8_bars_exactly(self) -> None:
        pdf_path = Path(os.environ["LAB_PAPER_PDF"])
        live = digitize_pdf(pdf_path, page_number=15)
        validate_against_schema(live, SCHEMA_PATH)

        committed = json.loads(COMMITTED_JSON.read_text(encoding="utf-8"))
        self.assertEqual(live, committed)

        # Re-verify zero image files were written to disk under FIG8_DIR
        for path in FIG8_DIR.rglob("*"):
            if path.is_file():
                self.assertNotIn(path.suffix.lower(), FORBIDDEN_IMAGE_EXTS)


if __name__ == "__main__":
    unittest.main()
