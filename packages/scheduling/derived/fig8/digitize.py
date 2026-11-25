"""In-memory pixel segmentation and axis calibration for Ding et al. (2024) Fig. 8.

Copyright & safety invariants:
1. Reads the paper PDF strictly via `--pdf` or environment variable `LAB_PAPER_PDF`
   (never hardcodes personal paths).
2. Extracts the embedded page-15 raster JPEG (`215 0 R`) strictly in RAM
   (`io.BytesIO` -> `PIL.Image.open` -> `numpy.ndarray`) and NEVER writes any
   image, crop, or visual artifact derived from the paper to disk.
3. Emits purely numerical bar intervals, RGB centroids, principled uncertainty
   bounds, structural checks, and a factual audit of DESIGN §6.3 item 2.
4. Usage is strictly restricted to structural verification — never parameter
   fitting — and unobservable per-job quantities `q_i` are NEVER guessed.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
from collections import defaultdict
from pathlib import Path
from typing import Any, Sequence

import numpy as np

SCHEMA_ID = "fsp-bpm-lb-t/fig8-bars@1"
USAGE_RESTRICTION = "structural_verification_only_not_for_parameter_fitting"
METHOD_NAME = "in_memory_raster_pixel_segmentation"
METHOD_VERSION = "1.0.0"

DEFAULT_LANES = ("Robot", "M0", "M1", "M2", "M3")
DEFAULT_FIG8_PANEL_IDS = ("cross_layout", "circle_layout")
DEFAULT_FIG8_PAPER_MAKESPANS = {
    "cross_layout": 88.4,
    "circle_layout": 89.3,
}
DEFAULT_FIG8_PAPER_BATCH_QTYS = {
    "cross_layout": [10, 12, 8, 11],
    "circle_layout": [9, 10, 9, 11],
}

WHITE = np.array([255.0, 255.0, 255.0], dtype=np.float64)
PIXEL_QUANTIZATION_PX = 0.5
EDGE_TRANSITION_FACTOR = 0.5
MIN_EDGE_TRANSITION_PX = 1.0


# ---------------------------------------------------------------------------
# In-memory PDF raster extraction (pypdf + PIL -> numpy, zero disk image I/O)
# ---------------------------------------------------------------------------


def _ctm_mul(
    m1: tuple[float, float, float, float, float, float],
    m2: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a2 * a1 + b2 * c1,
        a2 * b1 + b2 * d1,
        c2 * a1 + d2 * c1,
        c2 * b1 + d2 * d1,
        e2 * a1 + f2 * c1 + e1,
        e2 * b1 + f2 * d1 + f1,
    )


def _ctm_apply(
    m: tuple[float, float, float, float, float, float], x: float, y: float
) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def _resolve_obj(obj: Any) -> Any:
    return obj.get_object() if hasattr(obj, "get_object") else obj


def _format_ref(ref: Any) -> str | None:
    if hasattr(ref, "idnum") and hasattr(ref, "generation"):
        return f"{ref.idnum} {ref.generation} R"
    return None


def _find_image_xobjects(
    stream_source: Any,
    resources: Any,
    reader: Any,
    base_ctm: tuple[float, float, float, float, float, float],
    scope_name: str,
    found: list[dict[str, Any]],
) -> None:
    from pypdf.generic import ContentStream

    cs = ContentStream(stream_source, reader)
    res_obj = _resolve_obj(resources) if resources is not None else {}
    xobjs = _resolve_obj(res_obj.get("/XObject", {})) if isinstance(res_obj, dict) else {}

    ctm = base_ctm
    stack: list[tuple[float, float, float, float, float, float]] = []

    for operands, operator in cs.operations:
        op = operator.decode("latin1") if isinstance(operator, bytes) else str(operator)
        if op == "q":
            stack.append(ctm)
        elif op == "Q":
            if stack:
                ctm = stack.pop()
        elif op == "cm" and len(operands) == 6:
            mat = tuple(float(v) for v in operands)
            ctm = _ctm_mul(ctm, mat)  # type: ignore[arg-type]
        elif op == "Do" and len(operands) == 1:
            xname = str(operands[0])
            xref = xobjs.get(xname) if isinstance(xobjs, dict) else None
            if xref is None:
                continue
            xobj = _resolve_obj(xref)
            subtype = str(xobj.get("/Subtype", ""))
            if subtype == "/Form":
                fm_raw = xobj.get("/Matrix")
                fm = (
                    tuple(float(v) for v in fm_raw)
                    if fm_raw is not None and len(fm_raw) == 6
                    else (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
                )
                child_ctm = _ctm_mul(ctm, fm)  # type: ignore[arg-type]
                _find_image_xobjects(
                    xobj,
                    xobj.get("/Resources", {}),
                    reader,
                    child_ctm,
                    f"{scope_name}>{xname}",
                    found,
                )
            elif subtype == "/Image":
                w_px = int(xobj.get("/Width", 0))
                h_px = int(xobj.get("/Height", 0))
                pts = [
                    _ctm_apply(ctm, 0.0, 0.0),
                    _ctm_apply(ctm, 1.0, 0.0),
                    _ctm_apply(ctm, 0.0, 1.0),
                    _ctm_apply(ctm, 1.0, 1.0),
                ]
                w_pt = max(p[0] for p in pts) - min(p[0] for p in pts)
                h_pt = max(p[1] for p in pts) - min(p[1] for p in pts)
                dpi_x = round(w_px / (w_pt / 72.0), 2) if w_pt > 0 else None
                dpi_y = round(h_px / (h_pt / 72.0), 2) if h_pt > 0 else None
                filt = _resolve_obj(xobj.get("/Filter"))
                raw_bytes = bytes(xobj._data) if hasattr(xobj, "_data") else bytes(xobj.get_data())
                found.append(
                    {
                        "scope": f"{scope_name}>{xname}",
                        "xobject_ref": _format_ref(xref),
                        "width_px": w_px,
                        "height_px": h_px,
                        "filter": str(filt),
                        "encoded_bytes": len(raw_bytes),
                        "effective_dpi": [dpi_x, dpi_y],
                        "data_bytes": xobj.get_data(),
                    }
                )


def extract_page_raster_in_memory(
    pdf_path: Path | str,
    *,
    page_number: int = 15,
    image_index: int = 0,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Load a PDF page's embedded raster image strictly in RAM as an RGB uint8 array."""
    import PIL
    import PIL.Image
    import pypdf

    pdf_bytes = Path(pdf_path).read_bytes()
    pdf_sha256 = "sha256:" + hashlib.sha256(pdf_bytes).hexdigest()

    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    if page_number < 1 or page_number > len(reader.pages):
        raise ValueError(f"page_number {page_number} out of range [1, {len(reader.pages)}]")
    page = reader.pages[page_number - 1]

    found: list[dict[str, Any]] = []
    _find_image_xobjects(
        page.get_contents(),
        page.get("/Resources", {}),
        reader,
        (1.0, 0.0, 0.0, 1.0, 0.0, 0.0),
        f"page_{page_number}",
        found,
    )
    if not found or image_index >= len(found):
        raise RuntimeError(f"No embedded image XObject at index {image_index} on page {page_number}")

    rec = found[image_index]
    with PIL.Image.open(io.BytesIO(rec["data_bytes"])) as img:
        rgb = np.asarray(img.convert("RGB"), dtype=np.uint8)

    provenance = {
        "pdf_sha256": pdf_sha256,
        "page_number": page_number,
        "xobject_ref": rec["xobject_ref"],
        "xobject_scope": rec["scope"],
        "image_width_px": int(rgb.shape[1]),
        "image_height_px": int(rgb.shape[0]),
        "image_filter": rec["filter"],
        "encoded_bytes": int(rec["encoded_bytes"]),
        "effective_dpi": rec["effective_dpi"],
        "method": METHOD_NAME,
        "version": METHOD_VERSION,
        "in_memory_only": True,
        "dependencies": {
            "pypdf": pypdf.__version__,
            "pillow": PIL.__version__,
            "numpy": np.__version__,
        },
    }
    return rgb, provenance


# ---------------------------------------------------------------------------
# Pure-numpy geometry, calibration, segmentation, and error-bound routines
# ---------------------------------------------------------------------------


def _contiguous_runs(indices: np.ndarray, max_gap: int = 1) -> list[np.ndarray]:
    if indices.size == 0:
        return []
    splits = np.where(np.diff(indices) > max_gap)[0] + 1
    return [seg for seg in np.split(indices, splits) if seg.size > 0]


def detect_panels(arr: np.ndarray) -> list[dict[str, Any]]:
    """Detect rectangular plot frames (panels) via dark horizontal and vertical spines."""
    h, w, _ = arr.shape
    dark = (arr < 100).all(axis=2)

    # Candidate horizontal spine rows: >40% of image width is dark
    row_frac = dark.mean(axis=1)
    h_rows = np.where(row_frac > 0.40)[0]
    h_groups = _contiguous_runs(h_rows, max_gap=2)

    # For each horizontal spine group, find its contiguous dark X span
    h_spines: list[tuple[int, int, int, int]] = []
    for grp in h_groups:
        ya, yb = int(grp[0]), int(grp[-1])
        col_dark = dark[ya : yb + 1, :].any(axis=0)
        xs = np.where(col_dark)[0]
        # Take longest contiguous run of dark pixels along this horizontal spine
        x_runs = _contiguous_runs(xs, max_gap=2)
        if not x_runs:
            continue
        longest = max(x_runs, key=lambda r: int(r[-1] - r[0]))
        if int(longest[-1] - longest[0] + 1) >= int(0.40 * w):
            h_spines.append((ya, yb, int(longest[0]), int(longest[-1])))

    # Pair consecutive horizontal spines that share matching left/right vertical spines
    panels: list[dict[str, Any]] = []
    used = set()
    for i in range(len(h_spines)):
        if i in used:
            continue
        ty0, ty1, tx0, tx1 = h_spines[i]
        for j in range(i + 1, len(h_spines)):
            if j in used:
                continue
            by0, by1, bx0, bx1 = h_spines[j]
            if by0 - ty1 < 40:
                continue
            if abs(tx0 - bx0) > 6 or abs(tx1 - bx1) > 6:
                continue
            lx = min(tx0, bx0)
            rx = max(tx1, bx1)
            # Verify vertical left and right spines connect ty1..by0
            left_band = dark[ty1 : by0 + 1, max(0, lx - 1) : min(w, lx + 5)].any(axis=1)
            right_band = dark[ty1 : by0 + 1, max(0, rx - 4) : min(w, rx + 2)].any(axis=1)
            if left_band.mean() > 0.85 and right_band.mean() > 0.85:
                # Find exact inner boundary (first bright/non-spine pixel moving inward)
                mid_y0 = ty1 + max(4, (by0 - ty1) // 6)
                mid_y1 = by0 - max(4, (by0 - ty1) // 6)
                # Left spine inner edge: last column around lx..lx+6 with >50% dark
                l_dark_cols = [
                    x for x in range(max(0, lx), min(w, lx + 8))
                    if dark[mid_y0:mid_y1, x].mean() > 0.50
                ]
                r_dark_cols = [
                    x for x in range(max(0, rx - 7), min(w, rx + 1))
                    if dark[mid_y0:mid_y1, x].mean() > 0.50
                ]
                inner_x0 = (max(l_dark_cols) + 1) if l_dark_cols else (lx + 1)
                inner_x1 = (min(r_dark_cols) - 1) if r_dark_cols else (rx - 1)
                inner_y0 = ty1 + 1
                inner_y1 = by0 - 1

                panels.append(
                    {
                        "frame_bbox_px": [lx, ty0, rx, by1],
                        "plot_interior_bbox_px": [inner_x0, inner_y0, inner_x1, inner_y1],
                        "left_spine_cols": l_dark_cols,
                        "right_spine_cols": r_dark_cols,
                    }
                )
                used.add(i)
                used.add(j)
                break

    if not panels:
        raise RuntimeError("Failed to detect any rectangular plot frame in image")
    return panels


def _find_clean_background_strip(
    arr: np.ndarray,
    inner_bbox: Sequence[int],
    lane_count: int,
) -> tuple[int, int]:
    """Locate a clean horizontal inter-lane strip containing only background + gridlines."""
    ix0, iy0, ix1, iy1 = [int(v) for v in inner_bbox]
    sub = arr[iy0 : iy1 + 1, ix0 : ix1 + 1].astype(np.float64)
    # Exclude columns that are neutral gray across most rows (gridlines)
    d_white = np.linalg.norm(sub - WHITE, axis=2)
    chroma = sub.max(axis=2) - sub.min(axis=2)
    # A bar pixel is either colored (chroma > 15) or darker neutral (mean < 190)
    bar_like = (chroma > 15.0) | ((d_white > 25.0) & (sub.mean(axis=2) < 190.0))
    row_bar_frac = bar_like.mean(axis=1)

    clean_rows = np.where(row_bar_frac < 0.005)[0]
    runs = _contiguous_runs(clean_rows, max_gap=1)
    # Prefer interior runs (not hugging top/bottom spine) of height >= 6
    interior_runs = [r for r in runs if int(r[0]) > 5 and int(r[-1]) < (iy1 - iy0 - 5) and len(r) >= 6]
    if interior_runs:
        # Pick longest clean interior band; avoid the middle 50% of a potentially sparse lane like M0
        # by taking a 10-row strip near the top of the clean band (just below lane 0)
        best = max(interior_runs, key=len)
        s0 = iy0 + int(best[0]) + 2
        s1 = min(iy0 + int(best[-1]) - 1, s0 + 14)
        if s1 > s0:
            return (s0, s1)
    if runs:
        best = max(runs, key=len)
        s0 = iy0 + int(best[0]) + 1
        s1 = max(s0 + 1, iy0 + int(best[-1]))
        return (s0, s1)
    # Fallback: top 4 interior rows
    return (iy0 + 1, min(iy1, iy0 + 5))


def _inner_spine_halfmax_x(
    arr: np.ndarray, strip_y0: int, strip_y1: int, spine_x: int, side: str
) -> float:
    """Estimate subpixel inner half-max boundary of a black vertical spine."""
    h, w, _ = arr.shape
    prof = arr[strip_y0:strip_y1, :, :].mean(axis=(0, 2))
    if side == "left":
        # Walk right from spine_x where lum < 50 until lum > 200
        for x in range(max(0, spine_x), min(w - 1, spine_x + 6)):
            if prof[x] <= 127.5 <= prof[x + 1] and (prof[x + 1] - prof[x]) > 1e-3:
                return float(x) + (127.5 - prof[x]) / (prof[x + 1] - prof[x])
        return float(spine_x) + 0.5
    else:
        # Walk left from spine_x where lum < 50 until lum > 200
        for x in range(min(w - 1, spine_x), max(1, spine_x - 6), -1):
            if prof[x - 1] >= 127.5 >= prof[x] and (prof[x - 1] - prof[x]) > 1e-3:
                return float(x - 1) + (prof[x - 1] - 127.5) / (prof[x - 1] - prof[x])
        return float(spine_x) - 0.5


def calibrate_x_axis(
    arr: np.ndarray,
    panel: dict[str, Any],
    *,
    time_span_min: float = 90.0,
    tick_step_min: float = 10.0,
    time_origin_label: str = "08:00",
    time_end_label: str = "09:30",
    lane_count: int = 5,
) -> dict[str, Any]:
    """Calibrate pixel X -> minutes via linear regression over detected gridlines or ticks."""
    h, w, _ = arr.shape
    lx, ty0, rx, by1 = panel["frame_bbox_px"]
    ix0, iy0, ix1, iy1 = panel["plot_interior_bbox_px"]

    strip_y0, strip_y1 = _find_clean_background_strip(arr, panel["plot_interior_bbox_px"], lane_count)
    left_inner_hm = _inner_spine_halfmax_x(arr, strip_y0, strip_y1, lx, "left")
    right_inner_hm = _inner_spine_halfmax_x(arr, strip_y0, strip_y1, rx, "right")

    n_intervals = int(round(time_span_min / tick_step_min))
    expected_interior_ticks = max(0, n_intervals - 1)

    # Strategy 1: detect interior vertical neutral gridlines across the clean inter-lane strip
    band = arr[strip_y0:strip_y1, ix0 + 3 : ix1 - 2, :].mean(axis=0)  # (N, 3)
    lum = band.mean(axis=1)
    chroma = band.max(axis=1) - band.min(axis=1)
    grid_mask = (lum < 250.0) & (chroma < 15.0)
    grid_runs = _contiguous_runs(np.where(grid_mask)[0], max_gap=2)

    grid_centroids: list[float] = []
    for run in grid_runs:
        if len(run) > 8:
            continue
        weights = 255.0 - lum[run]
        if float(weights.sum()) < 8.0:
            continue
        xc = float(np.sum((run + ix0 + 3) * weights) / np.sum(weights))
        grid_centroids.append(xc)

    # Check if detected interior gridlines match expected interior ticks uniformly
    source = "frame_inner_bounds"
    tick_minutes: list[float] = []
    detected_x: list[float] = []

    if expected_interior_ticks >= 2 and len(grid_centroids) >= expected_interior_ticks:
        # Match each expected interior tick position linearly from inner spine bounds
        approx_step = (right_inner_hm - left_inner_hm) / n_intervals
        matched_t: list[float] = []
        matched_x: list[float] = []
        for k in range(1, n_intervals):
            expected_x = left_inner_hm + k * approx_step
            best_c = min(grid_centroids, key=lambda c: abs(c - expected_x))
            if abs(best_c - expected_x) <= max(4.0, 0.15 * approx_step):
                matched_t.append(k * tick_step_min)
                matched_x.append(best_c)
        if len(matched_x) == expected_interior_ticks:
            source = "interior_vertical_gridlines"
            tick_minutes = matched_t
            detected_x = matched_x

    # Strategy 2: detect exterior vertical tick marks below the bottom spine
    if source == "frame_inner_bounds" and by1 + 3 < h:
        tick_band = arr[by1 + 1 : min(h, by1 + 10), max(0, lx - 3) : min(w, rx + 4), :].mean(axis=2)
        dark_tick_cols = (tick_band < 120.0).mean(axis=0) > 0.35
        t_runs = _contiguous_runs(np.where(dark_tick_cols)[0], max_gap=2)
        t_centroids: list[float] = []
        x_off = max(0, lx - 3)
        for run in t_runs:
            if len(run) > 8:
                continue
            weights = 255.0 - tick_band[:, run].mean(axis=0)
            t_centroids.append(float(np.sum((run + x_off) * weights) / np.sum(weights)))
        if len(t_centroids) >= n_intervals + 1:
            approx_step = (right_inner_hm - left_inner_hm) / n_intervals
            matched_t = []
            matched_x = []
            for k in range(0, n_intervals + 1):
                expected_x = left_inner_hm + k * approx_step
                best_c = min(t_centroids, key=lambda c: abs(c - expected_x))
                if abs(best_c - expected_x) <= max(4.0, 0.15 * approx_step):
                    matched_t.append(k * tick_step_min)
                    matched_x.append(best_c)
            if len(matched_x) >= 3:
                source = "bottom_axis_ticks"
                tick_minutes = matched_t
                detected_x = matched_x

    # Strategy 3: fallback to inner spine half-max bounds
    if source == "frame_inner_bounds":
        tick_minutes = [0.0, float(time_span_min)]
        detected_x = [left_inner_hm, right_inner_hm]

    t_arr = np.array(tick_minutes, dtype=np.float64)
    x_arr = np.array(detected_x, dtype=np.float64)
    slope, intercept = np.polyfit(t_arr, x_arr, 1)
    fitted = intercept + slope * t_arr
    residuals = x_arr - fitted

    max_res_px = float(np.max(np.abs(residuals)))
    rms_res_px = float(np.sqrt(np.mean(residuals ** 2)))
    origin_x = float(intercept)
    end_x = float(intercept + slope * time_span_min)

    return {
        "calibration_source": source,
        "origin_x_px": round(origin_x, 4),
        "end_x_px": round(end_x, 4),
        "time_span_min": float(time_span_min),
        "time_origin_label": time_origin_label,
        "time_end_label": time_end_label,
        "px_per_min": round(float(slope), 5),
        "tick_minutes": [round(float(t), 3) for t in t_arr],
        "detected_tick_x_px": [round(float(x), 3) for x in x_arr],
        "fitted_tick_x_px": [round(float(x), 3) for x in fitted],
        "tick_residuals_px": [round(float(r), 4) for r in residuals],
        "max_residual_px": round(max_res_px, 4),
        "rms_residual_px": round(rms_res_px, 4),
        "max_residual_min": round(max_res_px / float(slope), 5),
        "spine_agreement_px": [
            round(origin_x - left_inner_hm, 3),
            round(end_x - right_inner_hm, 3),
        ],
        "_clean_strip_y": (strip_y0, strip_y1),
    }


def detect_lanes(
    arr: np.ndarray,
    panel: dict[str, Any],
    lane_names: Sequence[str] = DEFAULT_LANES,
    clean_strip_y: tuple[int, int] | None = None,
) -> list[dict[str, Any]]:
    """Detect vertical [y0, y1] pixel bands for each resource lane top-to-bottom."""
    ix0, iy0, ix1, iy1 = panel["plot_interior_bbox_px"]
    n_lanes = len(lane_names)
    if clean_strip_y is None:
        clean_strip_y = _find_clean_background_strip(arr, panel["plot_interior_bbox_px"], n_lanes)
    gy0, gy1 = clean_strip_y
    gap_prof = arr[gy0:gy1, ix0 : ix1 + 1, :].mean(axis=0).astype(np.float64)

    sub = arr[iy0 : iy1 + 1, ix0 : ix1 + 1, :].astype(np.float64)
    d_gap = np.linalg.norm(sub - gap_prof[None, :, :], axis=2)

    # Active bar rows have >3% of columns differing from background+gridlines by >20 RGB
    row_occ = (d_gap > 20.0).mean(axis=1)
    slot_h = (iy1 - iy0 + 1) / float(n_lanes)

    # First pass: find detected bar band in each equal vertical slot
    # Exclude 2-px margin adjacent to top/bottom dark spines to avoid JPEG spine bleed
    safe_y0 = iy0 + 2
    safe_y1 = iy1 - 2
    detected_bands: list[tuple[int, int] | None] = []
    heights: list[int] = []
    for idx in range(n_lanes):
        sy0 = max(safe_y0, int(round(iy0 + idx * slot_h)))
        sy1 = min(safe_y1, int(round(iy0 + (idx + 1) * slot_h)) - 1)
        local_occ = row_occ[sy0 - iy0 : sy1 - iy0 + 1]
        active = np.where(local_occ > 0.03)[0]
        active_runs = [r for r in _contiguous_runs(active, max_gap=2) if len(r) >= 4]
        if active_runs:
            best_run = max(active_runs, key=len)
            by0 = sy0 + int(best_run[0])
            by1 = sy0 + int(best_run[-1])
            detected_bands.append((by0, by1))
            heights.append(by1 - by0 + 1)
        else:
            # Check for faint vertical hairlines (e.g. M0 zero-duration markers: d_gap > 10)
            hair_occ = (d_gap[sy0 - iy0 : sy1 - iy0 + 1] > 10.0).mean(axis=1)
            h_active = np.where(hair_occ > 0.005)[0]
            h_runs = [r for r in _contiguous_runs(h_active, max_gap=2) if len(r) >= 8]
            if h_runs:
                best_run = max(h_runs, key=len)
                by0 = sy0 + int(best_run[0])
                by1 = sy0 + int(best_run[-1])
                detected_bands.append((by0, by1))
                heights.append(by1 - by0 + 1)
            else:
                detected_bands.append(None)

    med_h = int(round(float(np.median(heights)))) if heights else max(8, int(round(0.75 * slot_h)))

    lanes: list[dict[str, Any]] = []
    for idx, lname in enumerate(lane_names):
        band = detected_bands[idx]
        if band is None:
            center = iy0 + (idx + 0.5) * slot_h
            by0 = max(iy0, int(round(center - med_h / 2.0)))
            by1 = min(iy1, by0 + med_h - 1)
        else:
            by0, by1 = band
        lanes.append(
            {
                "lane": lname,
                "lane_index": idx,
                "y_band_px": [int(by0), int(by1)],
                "height_px": int(by1 - by0 + 1),
            }
        )
    return lanes


def detect_right_margin_legend(
    arr: np.ndarray, panel: dict[str, Any]
) -> list[dict[str, Any]]:
    """Detect optional right-margin legend color swatches (strictly from pixel geometry)."""
    h, w, _ = arr.shape
    lx, ty0, rx, by1 = panel["frame_bbox_px"]
    x_start = rx + 2
    if w - x_start < 30:
        return []

    sub = arr[ty0 : by1 + 1, x_start:w, :]
    nw = (sub < 225).any(axis=2)
    row_has = np.where(nw.sum(axis=1) > 3)[0]
    y_segs = _contiguous_runs(row_has, max_gap=6)
    swatches: list[dict[str, Any]] = []
    for seg in y_segs:
        ya = ty0 + int(seg[0])
        yb = ty0 + int(seg[-1])
        if yb - ya + 1 < 8:
            continue
        # Look for a solid rectangular color swatch in the left 60% of the right margin
        sw_w = min(w - x_start, max(40, int(0.6 * (w - x_start))))
        band = arr[ya : yb + 1, x_start : x_start + sw_w, :]
        col_nw = ((band < 225).any(axis=2)).mean(axis=0) > 0.35
        sx = np.where(col_nw)[0]
        sx_runs = _contiguous_runs(sx, max_gap=2)
        if not sx_runs:
            continue
        # Swatch is the leftmost solid horizontal block of width >= 8 px
        sw_run = next((r for r in sx_runs if int(r[-1] - r[0] + 1) >= 8), None)
        if sw_run is None:
            continue
        xa = x_start + int(sw_run[0])
        xb = x_start + int(sw_run[-1])
        row_nw = ((arr[ya : yb + 1, xa + 2 : max(xa + 3, xb - 1), :] < 225).any(axis=2)).mean(axis=1) > 0.5
        sy = np.where(row_nw)[0]
        if sy.size < 6:
            continue
        y0s = ya + int(sy[0])
        y1s = ya + int(sy[-1])
        # Interior patch avoiding 2-px JPEG boundary
        patch = arr[y0s + 2 : max(y0s + 3, y1s - 1), xa + 3 : max(xa + 4, xb - 2), :]
        if patch.size == 0:
            continue
        # Reject pure black text strokes (low std solid swatch has std < 15)
        if float(patch.std(axis=(0, 1)).max()) > 15.0:
            continue
        rgb = [round(float(v), 2) for v in patch.mean(axis=(0, 1))]
        swatches.append(
            {
                "legend_index": len(swatches) + 1,
                "bbox_px": [xa, y0s, xb, y1s],
                "rgb": rgb,
            }
        )
    return swatches


def _compute_error_bounds(
    tw_left_px: float,
    tw_right_px: float,
    px_per_min: float,
    axis_max_residual_px: float,
) -> tuple[float, float, float]:
    tw_l = max(MIN_EDGE_TRANSITION_PX, float(tw_left_px))
    tw_r = max(MIN_EDGE_TRANSITION_PX, float(tw_right_px))
    err_l_px = PIXEL_QUANTIZATION_PX + EDGE_TRANSITION_FACTOR * tw_l + axis_max_residual_px
    err_r_px = PIXEL_QUANTIZATION_PX + EDGE_TRANSITION_FACTOR * tw_r + axis_max_residual_px
    err_l_min = err_l_px / px_per_min
    err_r_min = err_r_px / px_per_min
    err_dur_min = err_l_min + err_r_min
    return (round(err_l_min, 4), round(err_r_min, 4), round(err_dur_min, 4))


def _measure_transition_width(
    alpha_fn: Any,
    edge_x: float,
    core_lo: int,
    core_hi: int,
    n_cols: int,
    side: str,
) -> float:
    """Measure pixel span where coverage alpha transitions between 0.10 and 0.90."""
    c_min = max(0, int(math.floor(edge_x)) - 4)
    c_max = min(n_cols - 1, int(math.ceil(edge_x)) + 4)

    def _find_crossing(target: float, start_k: int, stop_k: int, step: int) -> float | None:
        prev_k = start_k
        prev_a = alpha_fn(prev_k)
        k = start_k + step
        while (step > 0 and k <= stop_k) or (step < 0 and k >= stop_k):
            cur_a = alpha_fn(k)
            if (prev_a - target) * (cur_a - target) <= 0.0 and abs(cur_a - prev_a) > 1e-4:
                frac = (target - prev_a) / (cur_a - prev_a)
                return float(prev_k) + frac * step
            prev_k, prev_a = k, cur_a
            k += step
        return None

    if side == "left":
        # alpha increases from 0 -> 1 as x increases
        k_mid = max(0, min(n_cols - 1, int(round(edge_x))))
        x10 = _find_crossing(0.10, min(core_lo, k_mid + 1), c_min, -1)
        x90 = _find_crossing(0.90, max(c_min, k_mid - 1), min(core_hi, c_max), +1)
        if x10 is None:
            x10 = edge_x - 0.5
        if x90 is None:
            x90 = edge_x + 0.5
        return max(MIN_EDGE_TRANSITION_PX, abs(x90 - x10))
    else:
        # alpha decreases from 1 -> 0 as x increases
        k_mid = max(0, min(n_cols - 1, int(round(edge_x))))
        x90 = _find_crossing(0.90, min(c_max, k_mid + 1), max(core_lo, c_min), -1)
        x10 = _find_crossing(0.10, max(core_hi, k_mid - 1), c_max, +1)
        if x90 is None:
            x90 = edge_x - 0.5
        if x10 is None:
            x10 = edge_x + 0.5
        return max(MIN_EDGE_TRANSITION_PX, abs(x10 - x90))


def _segment_stacked_block(
    arr: np.ndarray,
    y0: int,
    y1: int,
    x_abs_a: int,
    x_abs_b: int,
) -> list[dict[str, Any]]:
    """Check if a horizontal bar block consists of >=2 vertically stacked colored sub-bars."""
    w = x_abs_b - x_abs_a + 1
    if w < 10 or (y1 - y0 + 1) < 18:
        return []
    margin_x = min(5, max(2, w // 6))
    y_prof = np.median(
        arr[y0 : y1 + 1, x_abs_a + margin_x : x_abs_b - margin_x + 1, :], axis=1
    ).astype(np.float64)
    h_l = len(y_prof)
    ydw = np.linalg.norm(y_prof - WHITE, axis=1)
    ygl = np.full(h_l, 999.0)
    ygr = np.full(h_l, 999.0)
    ygl[1:] = np.linalg.norm(y_prof[1:] - y_prof[:-1], axis=1)
    ygr[:-1] = np.linalg.norm(y_prof[1:] - y_prof[:-1], axis=1)

    y_core = [r for r in range(h_l) if ydw[r] >= 25.0 and min(ygl[r], ygr[r]) < 15.0]
    y_segs: list[list[int]] = []
    for r in y_core:
        if not y_segs or r > y_segs[-1][-1] + 1:
            y_segs.append([r])
        else:
            med = np.median(y_prof[y_segs[-1]], axis=0)
            if float(np.linalg.norm(y_prof[r] - med)) > 25.0:
                y_segs.append([r])
            else:
                y_segs[-1].append(r)

    valid = [ys for ys in y_segs if len(ys) >= 6]
    if len(valid) < 2:
        return []

    # Verify sub-bars have genuinely distinct colors (not just a single bar split by text)
    rgbs = [np.median(y_prof[ys[2:-2] if len(ys) >= 6 else ys], axis=0) for ys in valid]
    distinct_pairs = any(
        float(np.linalg.norm(rgbs[i] - rgbs[j])) > 25.0
        for i in range(len(rgbs))
        for j in range(i + 1, len(rgbs))
    )
    if not distinct_pairs:
        return []

    sub_bars: list[dict[str, Any]] = []
    for idx, (ys, rgb) in enumerate(zip(valid, rgbs)):
        sub_bars.append(
            {
                "sub_index": idx,
                "y0": y0 + int(ys[0]),
                "y1": y0 + int(ys[-1]),
                "height_px": int(ys[-1] - ys[0] + 1),
                "mean_rgb": [round(float(v), 2) for v in rgb],
            }
        )
    return sub_bars


def segment_lane_bars(
    arr: np.ndarray,
    panel_id: str,
    lane_info: dict[str, Any],
    panel: dict[str, Any],
    calibration: dict[str, Any],
    gap_prof: np.ndarray,
) -> list[dict[str, Any]]:
    """Segment bars (single-color, stacked batch composites, or zero-duration hairlines) in one lane."""
    ix0, _, ix1, _ = panel["plot_interior_bbox_px"]
    y0, y1 = lane_info["y_band_px"]
    lname = lane_info["lane"]
    h_lane = y1 - y0 + 1
    margin_y = min(8, max(2, h_lane // 10))
    int_y0 = y0 + margin_y
    int_y1 = max(int_y0 + 1, y1 - margin_y)

    x_start = ix0
    x_end = ix1 + 1
    sub_int = arr[int_y0 : int_y1 + 1, x_start:x_end, :].astype(np.float64)
    n_cols = sub_int.shape[1]

    origin_x = float(calibration["origin_x_px"])
    px_per_min = float(calibration["px_per_min"])
    axis_res_px = float(calibration["max_residual_px"])

    # 1. Check whether this lane contains vertically stacked composite blocks (e.g., M3 batches)
    d_gap_2d = np.linalg.norm(sub_int - gap_prof[None, :, :], axis=2)
    col_occ = (d_gap_2d > 18.0).mean(axis=0)
    occ_runs = [r for r in _contiguous_runs(np.where(col_occ > 0.50)[0], max_gap=2) if len(r) >= 12]

    stacked_candidates: list[tuple[int, int, list[dict[str, Any]]]] = []
    for run in occ_runs:
        xa, xb = int(run[0]), int(run[-1])
        subs = _segment_stacked_block(arr, y0, y1, x_start + xa, x_start + xb)
        if len(subs) >= 2:
            stacked_candidates.append((xa, xb, subs))

    if stacked_candidates and len(stacked_candidates) == len(occ_runs):
        # All foreground blocks in this lane are stacked batch composites (M3)
        d_white_col = np.linalg.norm(sub_int - WHITE[None, None, :], axis=2).mean(axis=0)
        bars: list[dict[str, Any]] = []
        for b_idx, (xa, xb, subs) in enumerate(stacked_candidates, start=1):
            plat = float(np.median(d_white_col[xa + 4 : max(xa + 5, xb - 3)]))

            def frac_fn(k: int, _plat: float = plat) -> float:
                if k < 0 or k >= n_cols:
                    return 0.0
                if col_occ[k] < 0.05 or float(d_gap_2d[:, k].mean()) < 12.0:
                    return 0.0
                return float(d_white_col[k] / _plat) if _plat > 1.0 else 0.0

            xl = float(xa) - 0.5
            for k in range(xa + 1, max(-1, xa - 4), -1):
                fl, fr = frac_fn(k - 1), frac_fn(k)
                if fl <= 0.5 <= fr and (fr - fl) > 1e-3:
                    xl = (k - 1) + (0.5 - fl) / (fr - fl)
                    break

            xr = float(xb) + 0.5
            for k in range(xb - 1, min(n_cols - 1, xb + 4)):
                fl, fr = frac_fn(k), frac_fn(k + 1)
                if fl >= 0.5 >= fr and (fl - fr) > 1e-3:
                    xr = k + (fl - 0.5) / (fl - fr)
                    break

            tw_l = _measure_transition_width(frac_fn, xl, xa, xb, n_cols, "left")
            tw_r = _measure_transition_width(frac_fn, xr, xa, xb, n_cols, "right")
            err_l, err_r, err_d = _compute_error_bounds(tw_l, tw_r, px_per_min, axis_res_px)

            abs_xl = x_start + xl
            abs_xr = x_start + xr
            t0 = (abs_xl - origin_x) / px_per_min
            t1 = (abs_xr - origin_x) / px_per_min
            comp_rgb = [
                round(float(v), 2)
                for v in arr[int_y0 : int_y1 + 1, x_start + xa + 4 : max(x_start + xa + 5, x_start + xb - 3), :].mean(axis=(0, 1))
            ]

            stacked_out = [
                {
                    "sub_index": s["sub_index"],
                    "bbox_px": [round(abs_xl, 2), s["y0"], round(abs_xr, 2), s["y1"]],
                    "height_px": s["height_px"],
                    "mean_rgb": s["mean_rgb"],
                    "color_cluster_id": "",
                    "legend_index": None,
                }
                for s in subs
            ]
            bars.append(
                {
                    "bar_id": f"{panel_id}:{lname}:{b_idx:03d}",
                    "panel": panel_id,
                    "lane": lname,
                    "bar_kind": "batch_composite",
                    "start_min": round(t0, 4),
                    "end_min": round(t1, 4),
                    "duration_min": round(max(0.0, t1 - t0), 4),
                    "start_error_bound_min": err_l,
                    "end_error_bound_min": err_r,
                    "duration_error_bound_min": err_d,
                    "bbox_px": [round(abs_xl, 2), int(y0), round(abs_xr, 2), int(y1)],
                    "edge_transition_px": [round(tw_l, 3), round(tw_r, 3)],
                    "mean_rgb": comp_rgb,
                    "color_cluster_id": None,
                    "legend_index": None,
                    "stacked_sub_bars": stacked_out,
                }
            )
        return bars

    # 2. Standard 1D median profile segmentation (cancels small centered text & JPEG Y-noise)
    prof = np.median(sub_int, axis=0)  # (N, 3)
    d_gap = np.linalg.norm(prof - gap_prof, axis=1)
    d_white = np.linalg.norm(prof - WHITE, axis=1)

    # Check if lane has NO filled bars (d_white > 35 excluding gridlines), only faint hairlines (like M0)
    non_grid_filled = (d_gap > 20.0) & (d_white > 35.0)
    if int(non_grid_filled.sum()) == 0:
        # Detect zero-duration vertical hairline markers via gap-subtracted mean profile
        lane_mean = arr[int_y0 : int_y1 + 1, x_start:x_end, :].mean(axis=0).astype(np.float64)
        diff = gap_prof - lane_mean
        # Only positive darkening relative to clean background+gridline profile
        dnorm = np.linalg.norm(np.maximum(diff, 0.0), axis=1)
        h_xs = np.where(dnorm > 8.0)[0]
        h_runs = _contiguous_runs(h_xs, max_gap=2)
        markers: list[dict[str, Any]] = []
        for m_idx, run in enumerate(h_runs, start=1):
            weights = dnorm[run]
            xc = float(np.sum(run * weights) / np.sum(weights))
            abs_xc = x_start + xc
            t_c = (abs_xc - origin_x) / px_per_min
            tw = max(MIN_EDGE_TRANSITION_PX, float(len(run)))
            err_l, err_r, err_d = _compute_error_bounds(tw, tw, px_per_min, axis_res_px)
            peak_k = int(run[int(np.argmax(weights))])
            rgb = [round(float(v), 2) for v in lane_mean[peak_k]]
            markers.append(
                {
                    "bar_id": f"{panel_id}:{lname}:{m_idx:03d}",
                    "panel": panel_id,
                    "lane": lname,
                    "bar_kind": "zero_duration_marker",
                    "start_min": round(t_c, 4),
                    "end_min": round(t_c, 4),
                    "duration_min": 0.0,
                    "start_error_bound_min": err_l,
                    "end_error_bound_min": err_r,
                    "duration_error_bound_min": err_d,
                    "bbox_px": [
                        round(x_start + float(run[0]) - 0.5, 2),
                        int(y0),
                        round(x_start + float(run[-1]) + 0.5, 2),
                        int(y1),
                    ],
                    "edge_transition_px": [round(tw, 3), round(tw, 3)],
                    "mean_rgb": rgb,
                    "color_cluster_id": "M0_HAIRLINE",
                    "legend_index": None,
                }
            )
        return markers

    # 3. Single-color bar segmentation (handles both white-bordered & direct-touching bars)
    fg = (d_gap > 16.0) & (d_white > 16.0)
    grad_l = np.full(n_cols, 999.0)
    grad_r = np.full(n_cols, 999.0)
    grad_l[1:] = np.linalg.norm(prof[1:] - prof[:-1], axis=1)
    grad_r[:-1] = np.linalg.norm(prof[1:] - prof[:-1], axis=1)

    is_core = np.zeros(n_cols, dtype=bool)
    for i in range(n_cols):
        if not fg[i]:
            continue
        # Reject white-border dip/valley between two touching bars (relative drop >= 22% & >= 15 RGB)
        left_max = float(d_white[max(0, i - 2) : i].max()) if i > 0 else 0.0
        right_max = float(d_white[i + 1 : min(n_cols, i + 3)].max()) if i + 1 < n_cols else 0.0
        m_lr = min(left_max, right_max)
        if m_lr > 0.0 and d_white[i] < 0.78 * m_lr and (m_lr - d_white[i]) > 15.0:
            continue
        # Reject high-gradient ramp pixels unless strict local contrast peak (narrow 2-3 px bar)
        is_peak = (
            d_white[i] >= (d_white[i - 1] if i > 0 else 0.0)
            and d_white[i] >= (d_white[i + 1] if i + 1 < n_cols else 0.0)
        )
        if min(grad_l[i], grad_r[i]) > 26.0 and not (is_peak and d_white[i] > 35.0):
            continue
        # Reject anti-aliased linear blend pixels lying strictly between left and right neighbors
        if 0 < i < n_cols - 1 and min(grad_l[i], grad_r[i]) > 15.0:
            ab = prof[i + 1] - prof[i - 1]
            ab_len = float(np.linalg.norm(ab))
            if ab_len > 30.0:
                t_proj = float(np.dot(prof[i] - prof[i - 1], ab) / (ab_len * ab_len))
                perp = float(np.linalg.norm((prof[i] - prof[i - 1]) - t_proj * ab))
                if 0.15 < t_proj < 0.85 and perp < 15.0:
                    continue
        is_core[i] = True

    core_xs = np.where(is_core)[0]
    segs: list[list[int]] = []
    for idx in core_xs:
        ii = int(idx)
        if not segs or ii > segs[-1][-1] + 1:
            segs.append([ii])
        else:
            cur_med = np.median(prof[segs[-1]], axis=0)
            if float(np.linalg.norm(prof[ii] - cur_med)) > 30.0:
                segs.append([ii])
            else:
                segs[-1].append(ii)

    # Filter out low-contrast fragments
    clean_segs = [s for s in segs if float(d_white[s].max()) >= 35.0]

    # Optional internal tall dark-text gap bridging: merge two same-color segments separated by <=3 dark neutral columns
    merged_segs: list[list[int]] = []
    for seg in clean_segs:
        if merged_segs:
            prev = merged_segs[-1]
            gap_len = seg[0] - prev[-1] - 1
            if 1 <= gap_len <= 3:
                c_prev = np.median(prof[prev], axis=0)
                c_cur = np.median(prof[seg], axis=0)
                gap_slice = prof[prev[-1] + 1 : seg[0]]
                gap_is_dark_text = bool(
                    np.all(gap_slice.mean(axis=1) < 60.0)
                    and np.all((gap_slice.max(axis=1) - gap_slice.min(axis=1)) < 20.0)
                )
                if gap_is_dark_text and float(np.linalg.norm(c_prev - c_cur)) < 20.0:
                    prev.extend(range(prev[-1] + 1, seg[0]))
                    prev.extend(seg)
                    continue
        merged_segs.append(list(seg))

    # Precompute representative interior RGBs for all segments
    rep_rgbs = [
        np.median(prof[s[1:-1] if len(s) >= 3 else s], axis=0)
        for s in merged_segs
    ]

    # Refine subpixel left/right edges and measure transition widths
    bars = []
    for s_idx, seg in enumerate(merged_segs):
        xa, xb = seg[0], seg[-1]
        c_rgb = rep_rgbs[s_idx]

        # Determine if left/right boundary is direct-touching another bar (no white gap) or white-bordered
        def _is_direct_touch(left_seg: list[int], right_seg: list[int], c_l: np.ndarray, c_r: np.ndarray) -> bool:
            gap_start = left_seg[-1]
            gap_end = right_seg[0]
            if gap_end - gap_start > 5:
                return False
            # If any pixel between cores is close to WHITE or dips strongly toward WHITE -> white border!
            mid_slice = prof[gap_start : gap_end + 1]
            min_dw = float(np.linalg.norm(mid_slice - WHITE, axis=1).min())
            min_end_dw = min(float(np.linalg.norm(c_l - WHITE)), float(np.linalg.norm(c_r - WHITE)))
            if min_dw < 0.78 * min_end_dw and (min_end_dw - min_dw) > 15.0:
                return False
            # Also check that intermediate pixels lie near the segment c_l -> c_r rather than white
            v_lr = c_r - c_l
            n2 = float(np.dot(v_lr, v_lr))
            if n2 < 400.0:
                return False
            for p in mid_slice:
                t = float(np.clip(np.dot(p - c_l, v_lr) / n2, 0.0, 1.0))
                if float(np.linalg.norm(p - (c_l + t * v_lr))) > 30.0:
                    return False
            return True

        left_direct = (
            s_idx > 0
            and _is_direct_touch(merged_segs[s_idx - 1], seg, rep_rgbs[s_idx - 1], c_rgb)
        )
        right_direct = (
            s_idx + 1 < len(merged_segs)
            and _is_direct_touch(seg, merged_segs[s_idx + 1], c_rgb, rep_rgbs[s_idx + 1])
        )

        def _make_alpha_fn(ref_color: np.ndarray, direct_touch: bool) -> Any:
            v = c_rgb - ref_color
            n2 = float(np.dot(v, v))

            def _alpha(k: int) -> float:
                if k < 0 or k >= n_cols:
                    return 0.0
                if not direct_touch and float(np.linalg.norm(prof[k] - gap_prof[k])) < 12.0:
                    return 0.0
                diff = prof[k] - ref_color
                a = float(np.dot(diff, v) / n2) if n2 > 1.0 else 0.0
                perp = float(np.linalg.norm(diff - np.clip(a, 0.0, 1.0) * v))
                if perp > 30.0:
                    return 0.0
                return a

            return _alpha

        left_alpha = _make_alpha_fn(rep_rgbs[s_idx - 1] if left_direct else WHITE, left_direct)
        right_alpha = _make_alpha_fn(rep_rgbs[s_idx + 1] if right_direct else WHITE, right_direct)

        left_limit = max(0, xa - 5)
        if s_idx > 0:
            left_limit = max(left_limit, merged_segs[s_idx - 1][-1])
        xl = float(xa) - 0.5
        for k in range(xa, left_limit - 1, -1):
            a_r = left_alpha(k)
            a_l = left_alpha(k - 1) if k > left_limit else 0.0
            if a_l <= 0.5 <= a_r and (a_r - a_l) > 1e-3:
                xl = (k - 1) + (0.5 - a_l) / (a_r - a_l)
                break
            if a_r < 0.5:
                xl = float(k) + 0.5
                break

        right_limit = min(n_cols - 1, xb + 5)
        if s_idx + 1 < len(merged_segs):
            right_limit = min(right_limit, merged_segs[s_idx + 1][0])
        xr = float(xb) + 0.5
        for k in range(xb, right_limit + 1):
            a_l = right_alpha(k)
            a_r = right_alpha(k + 1) if k < right_limit else 0.0
            if a_l >= 0.5 >= a_r and (a_l - a_r) > 1e-3:
                xr = k + (a_l - 0.5) / (a_l - a_r)
                break
            if a_l < 0.5:
                xr = float(k) - 0.5
                break

        tw_l = _measure_transition_width(left_alpha, xl, xa, xb, n_cols, "left")
        tw_r = _measure_transition_width(right_alpha, xr, xa, xb, n_cols, "right")
        err_l, err_r, err_d = _compute_error_bounds(tw_l, tw_r, px_per_min, axis_res_px)

        abs_xl = x_start + xl
        abs_xr = x_start + xr
        t0 = (abs_xl - origin_x) / px_per_min
        t1 = (abs_xr - origin_x) / px_per_min

        bars.append(
            {
                "bar_id": f"{panel_id}:{lname}:{s_idx + 1:03d}",
                "panel": panel_id,
                "lane": lname,
                "bar_kind": "single_color",
                "start_min": round(t0, 4),
                "end_min": round(t1, 4),
                "duration_min": round(max(0.0, t1 - t0), 4),
                "start_error_bound_min": err_l,
                "end_error_bound_min": err_r,
                "duration_error_bound_min": err_d,
                "bbox_px": [round(abs_xl, 2), int(y0), round(abs_xr, 2), int(y1)],
                "edge_transition_px": [round(tw_l, 3), round(tw_r, 3)],
                "mean_rgb": [round(float(v), 2) for v in c_rgb],
                "color_cluster_id": "",
                "legend_index": None,
            }
        )
    return bars


def cluster_bar_colors(
    panels_out: list[dict[str, Any]],
    legend_swatches: Sequence[dict[str, Any]],
    *,
    cluster_radius_rgb: float = 25.0,
) -> list[dict[str, Any]]:
    """Deterministically cluster RGB values across all panels and match optional legend swatches."""
    # Collect all color references (single_color bars + stacked_sub_bars)
    refs: list[dict[str, Any]] = []
    for p in panels_out:
        for b in p["bars"]:
            if b["bar_kind"] == "single_color":
                refs.append(b)
            elif b["bar_kind"] == "batch_composite":
                for sb in b.get("stacked_sub_bars", []):
                    refs.append(sb)

    # Sort RGB observations deterministically before greedy clustering so cluster formation is order-stable
    indexed_rgbs = sorted(
        [(i, np.array(r["mean_rgb"], dtype=np.float64)) for i, r in enumerate(refs)],
        key=lambda item: (round(item[1][0], 1), round(item[1][1], 1), round(item[1][2], 1), item[0]),
    )

    clusters: list[dict[str, Any]] = []
    assignment: dict[int, int] = {}
    for orig_idx, rgb in indexed_rgbs:
        best_c = None
        best_d = cluster_radius_rgb
        for ci, cl in enumerate(clusters):
            d = float(np.linalg.norm(rgb - cl["centroid"]))
            if d < best_d:
                best_d = d
                best_c = ci
        if best_c is None:
            ci = len(clusters)
            clusters.append({"members": [rgb], "centroid": rgb.copy()})
            assignment[orig_idx] = ci
        else:
            cl = clusters[best_c]
            cl["members"].append(rgb)
            cl["centroid"] = np.mean(cl["members"], axis=0)
            assignment[orig_idx] = best_c

    # Match clusters to legend swatches (if present) using nearest distance < 18.0 RGB
    used_legend = set()
    cluster_meta: list[dict[str, Any]] = []
    for ci, cl in enumerate(clusters):
        cent = cl["centroid"]
        leg_idx = None
        leg_rgb = None
        leg_dist = None
        if legend_swatches:
            cands = [
                (float(np.linalg.norm(cent - np.array(sw["rgb"], dtype=np.float64))), sw)
                for sw in legend_swatches
                if sw["legend_index"] not in used_legend
            ]
            if cands:
                cands.sort(key=lambda t: t[0])
                if cands[0][0] < 18.0:
                    leg_dist = round(cands[0][0], 3)
                    leg_idx = int(cands[0][1]["legend_index"])
                    leg_rgb = [round(float(v), 2) for v in cands[0][1]["rgb"]]
                    used_legend.add(leg_idx)
        cluster_meta.append(
            {
                "raw_ci": ci,
                "centroid_rgb": [round(float(v), 2) for v in cent],
                "sample_count": len(cl["members"]),
                "legend_index": leg_idx,
                "legend_swatch_rgb": leg_rgb,
                "legend_match_rgb_dist": leg_dist,
            }
        )

    # Sort deterministically: legend-matched clusters by legend_index first, then unmatched by RGB
    cluster_meta.sort(
        key=lambda m: (
            0 if m["legend_index"] is not None else 1,
            m["legend_index"] if m["legend_index"] is not None else 9999,
            m["centroid_rgb"][0],
            m["centroid_rgb"][1],
            m["centroid_rgb"][2],
        )
    )

    ci_to_id: dict[int, tuple[str, int | None]] = {}
    final_clusters: list[dict[str, Any]] = []
    for rank, m in enumerate(cluster_meta, start=1):
        cid = f"C{m['legend_index']:02d}" if m["legend_index"] is not None else f"C{rank:02d}"
        ci_to_id[m["raw_ci"]] = (cid, m["legend_index"])
        final_clusters.append(
            {
                "color_cluster_id": cid,
                "centroid_rgb": m["centroid_rgb"],
                "sample_count": m["sample_count"],
                "legend_index": m["legend_index"],
                "legend_swatch_rgb": m["legend_swatch_rgb"],
                "legend_match_rgb_dist": m["legend_match_rgb_dist"],
            }
        )

    for orig_idx, ref in enumerate(refs):
        cid, lidx = ci_to_id[assignment[orig_idx]]
        ref["color_cluster_id"] = cid
        ref["legend_index"] = lidx

    return final_clusters


# ---------------------------------------------------------------------------
# Structural verification & DESIGN §6.3 item 2 factual audit
# ---------------------------------------------------------------------------


def _build_structural_checks(
    panels_out: list[dict[str, Any]],
    paper_makespans: dict[str, float] | None,
    expected_batch_duration_min: float = 15.0,
) -> dict[str, Any]:
    by_panel: dict[str, Any] = {}
    panel_inbound_m3: dict[str, list[dict[str, Any]]] = {}

    for p in panels_out:
        pid = p["panel_id"]
        px_per_min = float(p["calibration"]["px_per_min"])
        bars_by_lane: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for b in p["bars"]:
            bars_by_lane[b["lane"]].append(b)

        per_lane_counts = {ln["lane"]: len(bars_by_lane[ln["lane"]]) for ln in p["lanes"]}
        per_lane_filled = {
            ln["lane"]: sum(1 for b in bars_by_lane[ln["lane"]] if b["bar_kind"] != "zero_duration_marker")
            for ln in p["lanes"]
        }
        m0_markers = [b for b in bars_by_lane.get("M0", []) if b["bar_kind"] == "zero_duration_marker"]
        m3_bars = bars_by_lane.get("M3", [])
        m3_stacked_total = sum(len(b.get("stacked_sub_bars", [])) for b in m3_bars)

        # M3 batch duration check vs 15.0 min
        batch_checks = []
        for idx, b in enumerate(m3_bars, start=1):
            res = round(b["duration_min"] - expected_batch_duration_min, 4)
            within = abs(res) <= b["duration_error_bound_min"]
            subs = b.get("stacked_sub_bars", [])
            batch_checks.append(
                {
                    "bar_id": b["bar_id"],
                    "batch_index": idx,
                    "start_min": b["start_min"],
                    "end_min": b["end_min"],
                    "duration_min": b["duration_min"],
                    "residual_from_15_min": res,
                    "duration_error_bound_min": b["duration_error_bound_min"],
                    "within_error_bound": bool(within),
                    "stacked_job_count": len(subs) if subs else 1,
                    "stacked_color_clusters": (
                        [s["color_cluster_id"] for s in subs]
                        if subs
                        else ([b["color_cluster_id"]] if b["color_cluster_id"] else [])
                    ),
                    "stacked_legend_indices": (
                        [s["legend_index"] for s in subs]
                        if subs
                        else [b["legend_index"]]
                    ),
                    "stacked_heights_px": (
                        [int(s["height_px"]) for s in subs]
                        if subs
                        else [int(round(b["bbox_px"][3] - b["bbox_px"][1] + 1))]
                    ),
                }
            )
        m3_duration_summary = {
            "expected_batch_duration_min": expected_batch_duration_min,
            "batch_count": len(batch_checks),
            "all_within_error_bound": all(bc["within_error_bound"] for bc in batch_checks) if batch_checks else True,
            "max_abs_residual_min": (
                round(max(abs(bc["residual_from_15_min"]) for bc in batch_checks), 4)
                if batch_checks
                else None
            ),
            "batches": batch_checks,
        }

        # Makespan checks
        all_bars = p["bars"]
        if all_bars:
            last_bar = max(all_bars, key=lambda b: b["end_min"])
            max_end = last_bar["end_min"]
            max_end_err = last_bar["end_error_bound_min"]
        else:
            max_end = None
            max_end_err = None

        if m3_bars:
            last_m3 = max(m3_bars, key=lambda b: b["end_min"])
            m3_end = last_m3["end_min"]
            m3_end_err = last_m3["end_error_bound_min"]
            m3_matches_overall = (
                abs(max_end - m3_end) <= (max_end_err + m3_end_err)
                if max_end is not None and max_end_err is not None
                else None
            )
            post_m3_robot = sum(
                1 for b in bars_by_lane.get("Robot", [])
                if b["start_min"] > m3_end - m3_end_err
            )
        else:
            m3_end = None
            m3_end_err = None
            m3_matches_overall = None
            post_m3_robot = None

        paper_ms = paper_makespans.get(pid) if paper_makespans else None
        if paper_ms is not None and max_end is not None and max_end_err is not None:
            ms_res = round(max_end - paper_ms, 4)
            ms_within = abs(ms_res) <= max_end_err
        else:
            ms_res = None
            ms_within = None

        # Non-overlap checks per lane
        non_overlap: dict[str, Any] = {}
        for ln in p["lanes"]:
            lname = ln["lane"]
            lbars = sorted(bars_by_lane[lname], key=lambda b: (b["start_min"], b["end_min"]))
            max_ov_min = 0.0
            all_ok = True
            for a, b in zip(lbars, lbars[1:]):
                ov = a["end_min"] - b["start_min"]
                if ov > max_ov_min:
                    max_ov_min = ov
                if ov > (a["end_error_bound_min"] + b["start_error_bound_min"]):
                    all_ok = False
            non_overlap[lname] = {
                "bar_count": len(lbars),
                "max_overlap_px": round(max_ov_min * px_per_min, 3),
                "max_overlap_min": round(max_ov_min, 4),
                "all_non_overlapping_within_error_bounds": all_ok,
            }

        # Flow conservation: match Robot transfer ends to M1, M2, M0, and M3 inbound
        rob_bars = bars_by_lane.get("Robot", [])
        m1_bars = bars_by_lane.get("M1", [])
        m2_bars = bars_by_lane.get("M2", [])
        tol_min = 0.25
        used_rob: set[int] = set()

        def _match_rob_end(target_t: float, cid: str | None) -> int | None:
            cands = []
            for ridx, rb in enumerate(rob_bars):
                if ridx in used_rob:
                    continue
                if cid is not None and rb["color_cluster_id"] != cid:
                    continue
                err = abs(rb["end_min"] - target_t)
                if err <= tol_min:
                    cands.append((err, ridx))
            if not cands:
                return None
            cands.sort()
            used_rob.add(cands[0][1])
            return cands[0][1]

        m1_m = sum(_match_rob_end(b["start_min"], b["color_cluster_id"]) is not None for b in m1_bars)
        m2_m = sum(_match_rob_end(b["start_min"], b["color_cluster_id"]) is not None for b in m2_bars)
        m0_m = sum(_match_rob_end(b["start_min"], None) is not None for b in m0_markers)

        remaining_rob = [rob_bars[i] for i in range(len(rob_bars)) if i not in used_rob]
        panel_inbound_m3[pid] = remaining_rob

        # Match remaining Robot transfers to M3 stacked sub-bars (arriving <= batch start + tol)
        m3_matched = 0
        used_rem: set[int] = set()
        for b in m3_bars:
            subs = b.get("stacked_sub_bars", [])
            cids = [s["color_cluster_id"] for s in subs] if subs else ([b["color_cluster_id"]] if b["color_cluster_id"] else [])
            for cid in cids:
                cands = [
                    (b["start_min"] - rb["end_min"], ridx)
                    for ridx, rb in enumerate(remaining_rob)
                    if ridx not in used_rem
                    and rb["color_cluster_id"] == cid
                    and rb["end_min"] <= b["start_min"] + tol_min
                ]
                if cands:
                    cands.sort()
                    used_rem.add(cands[0][1])
                    m3_matched += 1

        m3_arrivals_expected = m3_stacked_total if m3_stacked_total > 0 else len(m3_bars)
        expected_arrivals = len(m1_bars) + len(m2_bars) + len(m0_markers) + m3_arrivals_expected

        by_panel[pid] = {
            "per_lane_bar_counts": per_lane_counts,
            "per_lane_filled_bar_counts": per_lane_filled,
            "m0_zero_duration_markers_count": len(m0_markers),
            "m3_stacked_sub_bars_count": m3_stacked_total,
            "m3_batch_duration_checks": m3_duration_summary,
            "makespan": {
                "max_end_min_all_lanes": max_end,
                "max_end_min_all_lanes_error_bound_min": max_end_err,
                "final_m3_batch_end_min": m3_end,
                "final_m3_batch_end_error_bound_min": m3_end_err,
                "final_m3_matches_overall_makespan": m3_matches_overall,
                "paper_reported_makespan_min": paper_ms,
                "residual_from_paper_makespan_min": ms_res,
                "within_error_bound_of_paper_makespan": ms_within,
                "post_final_batch_robot_bars": post_m3_robot,
            },
            "non_overlap_checks": non_overlap,
            "flow_conservation_check": {
                "robot_bars": len(rob_bars),
                "expected_arrivals_sum": expected_arrivals,
                "exact_count_match": len(rob_bars) == expected_arrivals,
                "match_tolerance_min": tol_min,
                "m1_matched_to_robot_end": {"matched": m1_m, "total": len(m1_bars)},
                "m2_matched_to_robot_end": {"matched": m2_m, "total": len(m2_bars)},
                "m0_matched_to_robot_end": {"matched": m0_m, "total": len(m0_markers)},
                "m3_inbound_robot_transfers_matched": {
                    "matched": m3_matched,
                    "total": m3_arrivals_expected,
                },
            },
        }

    # Cross-panel consistency check when >= 2 panels exist
    cross_panel = None
    if len(panels_out) >= 2:
        p0, p1 = panels_out[0], panels_out[1]
        pid0, pid1 = p0["panel_id"], p1["panel_id"]

        def _cluster_durs(panel_obj: dict[str, Any], lane_name: str) -> dict[str, list[float]]:
            out: dict[str, list[float]] = defaultdict(list)
            for b in panel_obj["bars"]:
                if b["lane"] == lane_name and b["color_cluster_id"]:
                    out[b["color_cluster_id"]].append(b["duration_min"])
            return {k: sorted(v) for k, v in out.items()}

        def _max_multiset_diff(lane_name: str) -> float | None:
            d0 = _cluster_durs(p0, lane_name)
            d1 = _cluster_durs(p1, lane_name)
            if set(d0.keys()) != set(d1.keys()):
                return None
            diffs = []
            for k in d0:
                if len(d0[k]) != len(d1[k]):
                    return None
                for a, b in zip(d0[k], d1[k]):
                    diffs.append(abs(a - b))
            return round(max(diffs), 4) if diffs else 0.0

        def _distinct_clusters(panel_obj: dict[str, Any]) -> set[str]:
            s: set[str] = set()
            for b in panel_obj["bars"]:
                if b["bar_kind"] == "single_color" and b["color_cluster_id"]:
                    s.add(b["color_cluster_id"])
                for sb in b.get("stacked_sub_bars", []):
                    s.add(sb["color_cluster_id"])
            return s

        c0 = by_panel[pid0]
        c1 = by_panel[pid1]
        cross_panel = {
            "compared_panels": [pid0, pid1],
            "same_m1_op_count": c0["per_lane_bar_counts"].get("M1") == c1["per_lane_bar_counts"].get("M1"),
            "same_m2_op_count": c0["per_lane_bar_counts"].get("M2") == c1["per_lane_bar_counts"].get("M2"),
            "same_m3_batch_count": c0["per_lane_bar_counts"].get("M3") == c1["per_lane_bar_counts"].get("M3"),
            "same_m3_stacked_sub_bar_count": c0["m3_stacked_sub_bars_count"] == c1["m3_stacked_sub_bars_count"],
            "same_distinct_color_clusters": _distinct_clusters(p0) == _distinct_clusters(p1),
            "m1_per_cluster_duration_max_diff_min": _max_multiset_diff("M1"),
            "m2_per_cluster_duration_max_diff_min": _max_multiset_diff("M2"),
        }

    return {
        "by_panel": by_panel,
        "cross_panel_consistency": cross_panel,
        "_panel_inbound_m3": panel_inbound_m3,
    }


def _build_design_6_3_item2_audit(
    panels_out: list[dict[str, Any]],
    structural: dict[str, Any],
    legend_swatches: Sequence[dict[str, Any]],
    paper_batch_qtys: dict[str, list[int]] | None,
) -> dict[str, Any] | None:
    if not paper_batch_qtys:
        return None
    pids = [p["panel_id"] for p in panels_out]
    if "cross_layout" not in pids or "circle_layout" not in pids:
        return None

    inbound_map = structural["_panel_inbound_m3"]
    by_panel = structural["by_panel"]

    def _audit_batches(pid: str) -> list[dict[str, Any]]:
        b_checks = by_panel[pid]["m3_batch_duration_checks"]["batches"]
        rem_rob = list(inbound_map[pid])
        used: set[int] = set()
        qtys = paper_batch_qtys.get(pid, [])
        out = []
        for idx, bc in enumerate(b_checks):
            hs = bc["stacked_heights_px"]
            equal_split = (max(hs) - min(hs) <= 3) if hs else False
            inb_list = []
            for cid, lidx in zip(bc["stacked_color_clusters"], bc["stacked_legend_indices"]):
                cands = [
                    (bc["start_min"] - rb["end_min"], ridx, rb)
                    for ridx, rb in enumerate(rem_rob)
                    if ridx not in used
                    and rb["color_cluster_id"] == cid
                    and rb["end_min"] <= bc["start_min"] + 0.25
                ]
                if cands:
                    cands.sort(key=lambda t: t[0])
                    _, ridx, rb = cands[0]
                    used.add(ridx)
                    inb_list.append(
                        {
                            "bar_id": rb["bar_id"],
                            "color_cluster_id": cid,
                            "legend_index": lidx,
                            "duration_min": rb["duration_min"],
                            "duration_error_bound_min": rb["duration_error_bound_min"],
                        }
                    )
            out.append(
                {
                    "batch_index": bc["batch_index"],
                    "paper_reported_qty": qtys[idx] if idx < len(qtys) else None,
                    "color_cluster_ids": bc["stacked_color_clusters"],
                    "legend_indices": bc["stacked_legend_indices"],
                    "stacked_heights_px": hs,
                    "equal_height_split": equal_split,
                    "inbound_robot_transfers": inb_list,
                }
            )
        return out

    cross_b = _audit_batches("cross_layout")
    circle_b = _audit_batches("circle_layout")

    cross_sets = [set(b["color_cluster_ids"]) for b in cross_b]
    circle_sets = [set(b["color_cluster_ids"]) for b in circle_b]
    cross_all = set().union(*cross_sets) if cross_sets else set()
    circle_all = set().union(*circle_sets) if circle_sets else set()
    b4_identical = len(cross_sets) >= 4 and len(circle_sets) >= 4 and (cross_sets[3] == circle_sets[3])

    # Algebraic checks purely from pixel-read memberships + paper reported sums
    cross_q = paper_batch_qtys["cross_layout"]
    circle_q = paper_batch_qtys["circle_layout"]
    b1_subset = len(cross_sets) >= 1 and len(circle_sets) >= 1 and cross_sets[0].issubset(circle_sets[0]) and cross_sets[0] != circle_sets[0]
    b1_diff = sorted(circle_sets[0] - cross_sets[0]) if b1_subset else []
    b1_extra = b1_diff[0] if len(b1_diff) == 1 else None
    b1_implied_q = (circle_q[0] - cross_q[0]) if (b1_extra is not None and len(cross_q) >= 1 and len(circle_q) >= 1) else None

    b23_cross = (cross_sets[1] | cross_sets[2]) if len(cross_sets) >= 3 else set()
    b23_circle = (circle_sets[1] | circle_sets[2]) if len(circle_sets) >= 3 else set()
    b23_diff = sorted(b23_cross - b23_circle) if b23_circle.issubset(b23_cross) else []
    b23_extra = b23_diff[0] if len(b23_diff) == 1 else None
    b23_implied_q = (
        (cross_q[1] + cross_q[2]) - (circle_q[1] + circle_q[2])
        if (b23_extra is not None and len(cross_q) >= 3 and len(circle_q) >= 3)
        else None
    )

    sum_disc = sum(cross_q) - sum(circle_q)
    consistent = (
        sum_disc == 0
        and (b1_implied_q is None or b1_implied_q >= 1)
        and (b1_implied_q is None or b23_implied_q is None or b1_implied_q == b23_implied_q)
    )

    return {
        "claim_reference": "DESIGN-v1.0.md §6.3 item 2 (paper §5.4 p. 347)",
        "paper_reported_batch_quantities": {
            "cross_layout": cross_q,
            "circle_layout": circle_q,
            "cross_sum": sum(cross_q),
            "circle_sum": sum(circle_q),
        },
        "readable_from_pixels": {
            "m3_batch_count_cross": len(cross_b),
            "m3_batch_count_circle": len(circle_b),
            "distinct_legend_swatches": len(legend_swatches),
            "batch_color_membership_cross": cross_b,
            "batch_color_membership_circle": circle_b,
            "identical_real_job_set_across_layouts": (cross_all == circle_all),
            "batch_4_identical_membership": b4_identical,
            "algebraic_consistency_checks": {
                "total_sum_discrepancy": sum_disc,
                "batch1_strict_subset_cross_in_circle": b1_subset,
                "batch1_extra_cluster_in_circle": b1_extra,
                "batch1_implied_q_extra_cluster": b1_implied_q,
                "batches2_3_extra_cluster_in_cross": b23_extra,
                "batches2_3_implied_q_extra_cluster": b23_implied_q,
                "mutually_consistent": consistent,
            },
        },
        "unreadable_from_pixels": {
            "individual_q_readable_from_pixels": False,
            "batch_totals_annotated_in_image": False,
            "transport_matrix_readable_from_pixels": False,
            "m3_sub_bar_heights_proportional_to_q": False,
            "inferred_q_values": None,
            "reasons": [
                "No numeric annotations for per-job q_i, batch totals, or transport times exist in the figure pixels or legend.",
                "Vertically stacked sub-bars inside each M3 batch divide the lane height into equal fractions (1/k for k jobs), encoding job count rather than tube quantity q_i.",
                "Inbound Robot->M3 bar durations vary for the same job across layouts depending on origin machine (e.g., C01: 1.97 min vs 3.52 min; C02: 4.13 min vs 2.31 min), proving transport times TT(origin, M3) are confounded with q_i and cannot be inverted without the unpublished TT matrix.",
                "Combining the pixel-read batch memberships with the paper's reported batch sums yields an internally inconsistent system (sum 41 vs 39 on the same 10 real jobs; Batch 1 subset implies q(C03)=-1 while Batches 2+3 imply q(C03)=+1), so individual q_i values are not guessed.",
            ],
        },
    }


# ---------------------------------------------------------------------------
# Public end-to-end entrypoints
# ---------------------------------------------------------------------------


def digitize_image_array(
    arr: np.ndarray,
    *,
    provenance: dict[str, Any] | None = None,
    panel_ids: Sequence[str] | None = None,
    lane_names: Sequence[str] = DEFAULT_LANES,
    time_span_min: float = 90.0,
    tick_step_min: float = 10.0,
    time_origin_label: str = "08:00",
    time_end_label: str = "09:30",
    expected_batch_duration_min: float = 15.0,
    paper_makespans: dict[str, float] | None = None,
    paper_batch_qtys: dict[str, list[int]] | None = None,
) -> dict[str, Any]:
    """Run the full pixel-segmentation pipeline strictly in memory on an (H, W, 3) uint8 RGB array."""
    if arr.ndim != 3 or arr.shape[2] != 3:
        raise ValueError(f"Expected (H, W, 3) RGB array, got shape {arr.shape}")
    rgb = np.asarray(arr, dtype=np.uint8)

    detected_panels = detect_panels(rgb)
    if panel_ids is None:
        if len(detected_panels) == 2:
            resolved_ids = list(DEFAULT_FIG8_PANEL_IDS)
        else:
            resolved_ids = [f"panel_{i}" for i in range(len(detected_panels))]
    else:
        resolved_ids = list(panel_ids)
        if len(resolved_ids) < len(detected_panels):
            resolved_ids.extend(f"panel_{i}" for i in range(len(resolved_ids), len(detected_panels)))

    # Detect right-margin legend swatches from the first panel that has them
    legend_swatches: list[dict[str, Any]] = []
    for p in detected_panels:
        sw = detect_right_margin_legend(rgb, p)
        if len(sw) > len(legend_swatches):
            legend_swatches = sw

    panels_out: list[dict[str, Any]] = []
    for idx, p in enumerate(detected_panels):
        pid = resolved_ids[idx]
        cal = calibrate_x_axis(
            rgb,
            p,
            time_span_min=time_span_min,
            tick_step_min=tick_step_min,
            time_origin_label=time_origin_label,
            time_end_label=time_end_label,
            lane_count=len(lane_names),
        )
        gy0, gy1 = cal.pop("_clean_strip_y")
        ix0, _, ix1, _ = p["plot_interior_bbox_px"]
        gap_prof = rgb[gy0:gy1, ix0 : ix1 + 1, :].mean(axis=0).astype(np.float64)

        lanes = detect_lanes(rgb, p, lane_names=lane_names, clean_strip_y=(gy0, gy1))
        panel_bars: list[dict[str, Any]] = []
        lanes_out: list[dict[str, Any]] = []
        for ln in lanes:
            lbars = segment_lane_bars(rgb, pid, ln, p, cal, gap_prof)
            panel_bars.extend(lbars)
            lanes_out.append(
                {
                    "lane": ln["lane"],
                    "lane_index": ln["lane_index"],
                    "y_band_px": ln["y_band_px"],
                    "height_px": ln["height_px"],
                    "bar_count": len(lbars),
                    "filled_bar_count": sum(1 for b in lbars if b["bar_kind"] != "zero_duration_marker"),
                    "zero_duration_marker_count": sum(1 for b in lbars if b["bar_kind"] == "zero_duration_marker"),
                }
            )

        panels_out.append(
            {
                "panel_id": pid,
                "panel_index": idx,
                "frame_bbox_px": p["frame_bbox_px"],
                "plot_interior_bbox_px": p["plot_interior_bbox_px"],
                "calibration": cal,
                "lanes": lanes_out,
                "bars": panel_bars,
            }
        )

    color_clusters = cluster_bar_colors(panels_out, legend_swatches)

    # Summarize error bounds across all digitized bars
    all_bars = [b for p in panels_out for b in p["bars"]]
    edge_errs = [e for b in all_bars for e in (b["start_error_bound_min"], b["end_error_bound_min"])]
    dur_errs = [b["duration_error_bound_min"] for b in all_bars]
    error_bound_model = {
        "model_name": "conservative_l1_quantization_transition_calibration_v1",
        "pixel_quantization_px": PIXEL_QUANTIZATION_PX,
        "edge_transition_factor": EDGE_TRANSITION_FACTOR,
        "min_edge_transition_px": MIN_EDGE_TRANSITION_PX,
        "formulas": {
            "start_error_bound_min": "(0.5 + 0.5 * max(1.0, edge_transition_px[0]) + calibration.max_residual_px) / calibration.px_per_min",
            "end_error_bound_min": "(0.5 + 0.5 * max(1.0, edge_transition_px[1]) + calibration.max_residual_px) / calibration.px_per_min",
            "duration_error_bound_min": "start_error_bound_min + end_error_bound_min",
        },
        "summary_across_all_bars": {
            "total_bars": len(all_bars),
            "edge_error_bound_min_range": [round(min(edge_errs), 4), round(max(edge_errs), 4)] if edge_errs else [0.0, 0.0],
            "edge_error_bound_min_median": round(float(np.median(edge_errs)), 4) if edge_errs else 0.0,
            "duration_error_bound_min_range": [round(min(dur_errs), 4), round(max(dur_errs), 4)] if dur_errs else [0.0, 0.0],
            "duration_error_bound_min_median": round(float(np.median(dur_errs)), 4) if dur_errs else 0.0,
        },
    }

    structural = _build_structural_checks(
        panels_out,
        paper_makespans=paper_makespans,
        expected_batch_duration_min=expected_batch_duration_min,
    )
    audit = _build_design_6_3_item2_audit(
        panels_out,
        structural,
        legend_swatches,
        paper_batch_qtys=paper_batch_qtys,
    )
    structural.pop("_panel_inbound_m3", None)

    if provenance is None:
        provenance = {
            "pdf_sha256": None,
            "page_number": None,
            "xobject_ref": None,
            "xobject_scope": None,
            "image_width_px": int(rgb.shape[1]),
            "image_height_px": int(rgb.shape[0]),
            "image_filter": None,
            "encoded_bytes": None,
            "effective_dpi": None,
            "method": METHOD_NAME,
            "version": METHOD_VERSION,
            "in_memory_only": True,
            "dependencies": {
                "pypdf": None,
                "pillow": None,
                "numpy": np.__version__,
            },
        }

    return {
        "schema": SCHEMA_ID,
        "usage_restriction": USAGE_RESTRICTION,
        "provenance": provenance,
        "error_bound_model": error_bound_model,
        "color_clusters": color_clusters,
        "panels": panels_out,
        "structural_checks": structural,
        "design_6_3_item2_audit": audit,
    }


def digitize_pdf(
    pdf_path: Path | str,
    *,
    page_number: int = 15,
    image_index: int = 0,
) -> dict[str, Any]:
    """Digitize Fig. 8 directly from a read-only local PDF strictly in memory."""
    rgb, provenance = extract_page_raster_in_memory(
        pdf_path, page_number=page_number, image_index=image_index
    )
    return digitize_image_array(
        rgb,
        provenance=provenance,
        panel_ids=DEFAULT_FIG8_PANEL_IDS,
        lane_names=DEFAULT_LANES,
        time_span_min=90.0,
        tick_step_min=10.0,
        time_origin_label="08:00",
        time_end_label="09:30",
        expected_batch_duration_min=15.0,
        paper_makespans=DEFAULT_FIG8_PAPER_MAKESPANS,
        paper_batch_qtys=DEFAULT_FIG8_PAPER_BATCH_QTYS,
    )


def validate_against_schema(payload: dict[str, Any], schema_path: Path | None = None) -> None:
    """Validate a digitized payload against fig8-bars-v1.schema.json."""
    import jsonschema

    if schema_path is None:
        schema_path = Path(__file__).resolve().parent / "schema" / "fig8-bars-v1.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(payload)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Digitize Ding et al. (2024) Fig. 8 strictly in memory (zero disk image writes) "
            "and emit purely numerical JSON coordinates with error bounds."
        )
    )
    env_pdf = os.environ.get("LAB_PAPER_PDF")
    parser.add_argument(
        "--pdf",
        type=Path,
        default=Path(env_pdf) if env_pdf else None,
        help="Path to local read-only paper PDF (or set LAB_PAPER_PDF).",
    )
    parser.add_argument("--page", type=int, default=15, help="1-indexed PDF page number (default: 15).")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).resolve().parent / "fig8_bars.json",
        help="Output path for pure numerical JSON (default: fig8_bars.json).",
    )
    parser.add_argument(
        "--no-validate",
        action="store_true",
        help="Skip JSON Schema validation after digitization.",
    )
    args = parser.parse_args(argv)

    if args.pdf is None:
        parser.error("pass --pdf or set LAB_PAPER_PDF to a local copy of the paper")
    if not args.pdf.exists():
        raise FileNotFoundError(f"PDF not found at {args.pdf}")

    result = digitize_pdf(args.pdf, page_number=args.page)
    if not args.no_validate:
        validate_against_schema(result)

    text = json.dumps(result, indent=2, sort_keys=False) + "\n"
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")

    summary = {
        "out": str(args.out.name),
        "pdf_sha256": result["provenance"]["pdf_sha256"],
        "panels": [
            {
                "panel_id": p["panel_id"],
                "calibration_source": p["calibration"]["calibration_source"],
                "px_per_min": p["calibration"]["px_per_min"],
                "max_residual_px": p["calibration"]["max_residual_px"],
                "per_lane_bar_counts": result["structural_checks"]["by_panel"][p["panel_id"]]["per_lane_bar_counts"],
                "m3_all_within_error_bound": result["structural_checks"]["by_panel"][p["panel_id"]]["m3_batch_duration_checks"]["all_within_error_bound"],
                "m3_max_abs_residual_min": result["structural_checks"]["by_panel"][p["panel_id"]]["m3_batch_duration_checks"]["max_abs_residual_min"],
                "makespan_min": result["structural_checks"]["by_panel"][p["panel_id"]]["makespan"]["max_end_min_all_lanes"],
            }
            for p in result["panels"]
        ],
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
