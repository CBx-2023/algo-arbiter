"""PDF stream/object-level inspection and vector bar extractor for Ding et al. (2024) Fig. 8.

Inspects a PDF page (default: page 15, journal p. 347) strictly in read-only memory
via `pypdf`, never copying the PDF or writing any extracted images to disk.

Capabilities:
1. Recursively inspects page content stream and all nested `/Form` and `/Image` XObjects,
   recording exact PDF object numbers, bounding boxes, transformation matrices (CTM),
   content-stream operator histograms, image pixel dimensions, compression filters,
   color spaces, encoded byte lengths, and effective DPI.
2. Distinguishes clipping-only path rectangles (`re W / W* n`) from actual painted
   vector drawing primitives (`re / m / l / c` followed by `f / F / f* / S / s / B / b`).
3. When painted vector bars exist (e.g., on vector PDFs or synthetic verification PDFs),
   extracts their page-space bounding boxes and maps X coordinates onto the Fig. 8 time
   axis (`08:00`-`09:30` = 90.0 min = 900 ticks of 0.1 min) and Y-lane centers onto
   resource labels (`Robot`, `M0`, `M1`, `M2`, `M3`).
4. When the figure is purely an embedded raster image (as in Ding et al. 2024 p. 15),
   returns `extractable_vector=False` with complete auditable PDF object evidence.
"""
from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any, BinaryIO, Sequence

import os

import pypdf
from pypdf.generic import ContentStream

# The paper is never stored in this repository. Point LAB_PAPER_PDF at a local read-only copy to inspect it.
DEFAULT_PDF_PATH = Path(os.environ["LAB_PAPER_PDF"]) if os.environ.get("LAB_PAPER_PDF") else None

PAINT_OPS = frozenset({"f", "F", "f*", "S", "s", "B", "B*", "b", "b*"})
CLIP_OPS = frozenset({"W", "W*"})
PATH_OPS = frozenset({"m", "l", "c", "v", "y", "h", "re"})
DEFAULT_LANES = ("Robot", "M0", "M1", "M2", "M3")


def _as_float(v: Any) -> float:
    return float(v)


def _ctm_mul(
    m1: tuple[float, float, float, float, float, float],
    m2: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    """Compose 2D affine PDF matrices (row-vector convention: p' = p * m2 * m1)."""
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
    m: tuple[float, float, float, float, float, float],
    x: float,
    y: float,
) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def _rect_bbox_under_ctm(
    m: tuple[float, float, float, float, float, float],
    x: float,
    y: float,
    w: float,
    h: float,
) -> tuple[float, float, float, float]:
    pts = [
        _ctm_apply(m, x, y),
        _ctm_apply(m, x + w, y),
        _ctm_apply(m, x, y + h),
        _ctm_apply(m, x + w, y + h),
    ]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _resolve_obj(obj: Any) -> Any:
    return obj.get_object() if hasattr(obj, "get_object") else obj


def _format_ref(ref: Any) -> str | None:
    if hasattr(ref, "idnum") and hasattr(ref, "generation"):
        return f"{ref.idnum} {ref.generation} R"
    return None


def _inspect_stream_recursive(
    stream_source: Any,
    resources: Any,
    reader: pypdf.PdfReader,
    base_ctm: tuple[float, float, float, float, float, float],
    scope_name: str,
    xobject_records: list[dict[str, Any]],
    painted_rects: list[dict[str, Any]],
    clip_rects: list[dict[str, Any]],
    op_hist_by_scope: dict[str, dict[str, int]],
) -> None:
    cs = ContentStream(stream_source, reader)
    res_obj = _resolve_obj(resources) if resources is not None else {}
    xobjs = _resolve_obj(res_obj.get("/XObject", {})) if isinstance(res_obj, dict) else {}

    op_counter: Counter[str] = Counter()
    ctm = base_ctm
    state_stack: list[tuple[tuple[float, float, float, float, float, float], tuple[float, ...], tuple[float, ...]]] = []
    fill_color: tuple[float, ...] = (0.0,)
    stroke_color: tuple[float, ...] = (0.0,)
    pending_rects: list[tuple[float, float, float, float]] = []
    pending_points: list[tuple[float, float]] = []
    pending_clip = False

    for operands, operator in cs.operations:
        op = operator.decode("latin1") if isinstance(operator, bytes) else str(operator)
        op_counter[op] += 1

        if op == "q":
            state_stack.append((ctm, fill_color, stroke_color))
        elif op == "Q":
            if state_stack:
                ctm, fill_color, stroke_color = state_stack.pop()
        elif op == "cm" and len(operands) == 6:
            mat = tuple(_as_float(v) for v in operands)
            ctm = _ctm_mul(ctm, mat)  # type: ignore[arg-type]
        elif op == "rg" and len(operands) == 3:
            fill_color = tuple(round(_as_float(v), 4) for v in operands)
        elif op == "RG" and len(operands) == 3:
            stroke_color = tuple(round(_as_float(v), 4) for v in operands)
        elif op == "g" and len(operands) == 1:
            fill_color = (round(_as_float(operands[0]), 4),)
        elif op == "G" and len(operands) == 1:
            stroke_color = (round(_as_float(operands[0]), 4),)
        elif op == "re" and len(operands) == 4:
            x, y, w, h = (_as_float(v) for v in operands)
            pending_rects.append(_rect_bbox_under_ctm(ctm, x, y, w, h))
        elif op in ("m", "l") and len(operands) == 2:
            pending_points.append(_ctm_apply(ctm, _as_float(operands[0]), _as_float(operands[1])))
        elif op in ("c",) and len(operands) == 6:
            pending_points.append(_ctm_apply(ctm, _as_float(operands[4]), _as_float(operands[5])))
        elif op in CLIP_OPS:
            pending_clip = True
        elif op == "n":
            if pending_clip:
                for bx0, by0, bx1, by1 in pending_rects:
                    clip_rects.append(
                        {
                            "scope": scope_name,
                            "bbox": [round(bx0, 4), round(by0, 4), round(bx1, 4), round(by1, 4)],
                        }
                    )
            pending_rects.clear()
            pending_points.clear()
            pending_clip = False
        elif op in PAINT_OPS:
            for bx0, by0, bx1, by1 in pending_rects:
                painted_rects.append(
                    {
                        "scope": scope_name,
                        "op": op,
                        "bbox": [round(bx0, 4), round(by0, 4), round(bx1, 4), round(by1, 4)],
                        "width": round(bx1 - bx0, 4),
                        "height": round(by1 - by0, 4),
                        "fill_color": list(fill_color),
                        "stroke_color": list(stroke_color),
                    }
                )
            if not pending_rects and len(pending_points) >= 3:
                xs = [p[0] for p in pending_points]
                ys = [p[1] for p in pending_points]
                bx0, by0, bx1, by1 = min(xs), min(ys), max(xs), max(ys)
                painted_rects.append(
                    {
                        "scope": scope_name,
                        "op": op,
                        "bbox": [round(bx0, 4), round(by0, 4), round(bx1, 4), round(by1, 4)],
                        "width": round(bx1 - bx0, 4),
                        "height": round(by1 - by0, 4),
                        "fill_color": list(fill_color),
                        "stroke_color": list(stroke_color),
                    }
                )
            pending_rects.clear()
            pending_points.clear()
            pending_clip = False
        elif op == "Do" and len(operands) == 1:
            xname = str(operands[0])
            xref = xobjs.get(xname) if isinstance(xobjs, dict) else None
            if xref is None:
                continue
            xobj = _resolve_obj(xref)
            subtype = str(xobj.get("/Subtype", ""))
            if subtype == "/Form":
                form_mat_raw = xobj.get("/Matrix")
                if form_mat_raw is not None and len(form_mat_raw) == 6:
                    form_mat = tuple(_as_float(v) for v in form_mat_raw)
                else:
                    form_mat = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
                child_ctm = _ctm_mul(ctm, form_mat)  # type: ignore[arg-type]
                bbox_raw = xobj.get("/BBox")
                bbox_vals = [round(_as_float(v), 4) for v in bbox_raw] if bbox_raw else None
                child_scope = f"{scope_name}>{xname}"
                xobject_records.append(
                    {
                        "name": xname,
                        "scope": child_scope,
                        "object_ref": _format_ref(xref),
                        "subtype": subtype,
                        "bbox": bbox_vals,
                        "placement_ctm": [round(v, 5) for v in child_ctm],
                        "decoded_stream_bytes": len(xobj.get_data()),
                    }
                )
                _inspect_stream_recursive(
                    xobj,
                    xobj.get("/Resources", {}),
                    reader,
                    child_ctm,
                    child_scope,
                    xobject_records,
                    painted_rects,
                    clip_rects,
                    op_hist_by_scope,
                )
            elif subtype == "/Image":
                w_px = int(xobj.get("/Width", 0))
                h_px = int(xobj.get("/Height", 0))
                # Unit square [0,1]x[0,1] transformed by CTM gives rendered size in PDF points (1 pt = 1/72 in)
                px0, py0, px1, py1 = _rect_bbox_under_ctm(ctm, 0.0, 0.0, 1.0, 1.0)
                w_pt = px1 - px0
                h_pt = py1 - py0
                dpi_x = round(w_px / (w_pt / 72.0), 2) if w_pt > 0 else None
                dpi_y = round(h_px / (h_pt / 72.0), 2) if h_pt > 0 else None
                filt = _resolve_obj(xobj.get("/Filter"))
                cs_obj = _resolve_obj(xobj.get("/ColorSpace"))
                if isinstance(cs_obj, (list, tuple)):
                    cs_desc: Any = [_format_ref(el) or str(el) for el in cs_obj]
                else:
                    cs_desc = _format_ref(cs_obj) or str(cs_obj)
                encoded_len = len(xobj._data) if hasattr(xobj, "_data") else None
                xobject_records.append(
                    {
                        "name": xname,
                        "scope": f"{scope_name}>{xname}",
                        "object_ref": _format_ref(xref),
                        "subtype": subtype,
                        "width_px": w_px,
                        "height_px": h_px,
                        "filter": str(filt),
                        "bits_per_component": int(xobj.get("/BitsPerComponent", 0)),
                        "color_space": cs_desc,
                        "encoded_bytes": encoded_len,
                        "rendered_bbox_pt": [round(px0, 4), round(py0, 4), round(px1, 4), round(py1, 4)],
                        "rendered_width_pt": round(w_pt, 4),
                        "rendered_height_pt": round(h_pt, 4),
                        "effective_dpi_x": dpi_x,
                        "effective_dpi_y": dpi_y,
                    }
                )

    op_hist_by_scope[scope_name] = dict(sorted(op_counter.items()))


def map_vector_bars_to_minutes(
    painted_rects: Sequence[dict[str, Any]],
    *,
    axis_x0: float,
    axis_x1: float,
    duration_min: float = 90.0,
    lane_names: Sequence[str] = DEFAULT_LANES,
    lane_y_centers: Sequence[float] | None = None,
    min_bar_height_pt: float = 1.0,
    max_bar_height_pt: float = 40.0,
) -> list[dict[str, Any]]:
    """Map painted vector Gantt bars onto [0, duration_min] (08:00-09:30) and resource lanes.

    Returns bars sorted by (lane_index, start_min, end_min) with both minute coordinates
    and quantized 0.1-min ticks.
    """
    if axis_x1 <= axis_x0:
        raise ValueError("axis_x1 must be > axis_x0")
    span_x = axis_x1 - axis_x0

    # Filter candidate bars within [axis_x0, axis_x1] with bar-like height
    bars: list[dict[str, Any]] = []
    for r in painted_rects:
        x0, y0, x1, y1 = r["bbox"]
        w = x1 - x0
        h = y1 - y0
        if w <= 0.0 or h < min_bar_height_pt or h > max_bar_height_pt:
            continue
        if x1 <= axis_x0 or x0 >= axis_x1:
            continue
        bars.append(r)

    if not bars:
        return []

    # Determine lane Y centers (sorted bottom-to-top, matching Robot, M0, M1, M2, M3 or caller-specified)
    if lane_y_centers is None:
        ys = sorted(set(round((b["bbox"][1] + b["bbox"][3]) / 2.0, 2) for b in bars))
        # Cluster nearby Y centers within 3 pt
        clusters: list[list[float]] = []
        for y in ys:
            if not clusters or abs(y - clusters[-1][-1]) > 3.0:
                clusters.append([y])
            else:
                clusters[-1].append(y)
        centers = [sum(c) / len(c) for c in clusters]
    else:
        centers = list(lane_y_centers)

    mapped: list[dict[str, Any]] = []
    for r in bars:
        x0, y0, x1, y1 = r["bbox"]
        yc = (y0 + y1) / 2.0
        best_idx = min(range(len(centers)), key=lambda i: abs(centers[i] - yc))
        lane = lane_names[best_idx] if best_idx < len(lane_names) else f"lane_{best_idx}"
        cx0 = max(axis_x0, min(axis_x1, x0))
        cx1 = max(axis_x0, min(axis_x1, x1))
        start_min = ((cx0 - axis_x0) / span_x) * duration_min
        end_min = ((cx1 - axis_x0) / span_x) * duration_min
        start_tick = int(round(start_min * 10.0))
        end_tick = int(round(end_min * 10.0))
        mapped.append(
            {
                "lane": lane,
                "lane_index": best_idx,
                "start_min": round(start_min, 3),
                "end_min": round(end_min, 3),
                "duration_min": round(end_min - start_min, 3),
                "start_tick": start_tick,
                "end_tick": end_tick,
                "duration_ticks": end_tick - start_tick,
                "fill_color": r["fill_color"],
                "bbox_pt": r["bbox"],
            }
        )

    mapped.sort(key=lambda b: (b["lane_index"], b["start_min"], b["end_min"]))
    return mapped


def inspect_pdf_page(
    pdf_source: Path | str | BinaryIO,
    *,
    page_number: int = 15,
    axis_x0: float | None = None,
    axis_x1: float | None = None,
    duration_min: float = 90.0,
    lane_names: Sequence[str] = DEFAULT_LANES,
    lane_y_centers: Sequence[float] | None = None,
) -> dict[str, Any]:
    """Inspect a PDF page at stream/object level and extract vector bars if present."""
    reader = pypdf.PdfReader(pdf_source)
    num_pages = len(reader.pages)
    if page_number < 1 or page_number > num_pages:
        raise ValueError(f"page_number {page_number} out of range [1, {num_pages}]")
    page = reader.pages[page_number - 1]

    media_box = [round(float(v), 4) for v in page.mediabox]
    crop_box = [round(float(v), 4) for v in page.cropbox]
    contents_ref = _format_ref(page.get("/Contents"))

    xobject_records: list[dict[str, Any]] = []
    painted_rects: list[dict[str, Any]] = []
    clip_rects: list[dict[str, Any]] = []
    op_hist_by_scope: dict[str, dict[str, int]] = {}

    _inspect_stream_recursive(
        page.get_contents(),
        page.get("/Resources", {}),
        reader,
        (1.0, 0.0, 0.0, 1.0, 0.0, 0.0),
        f"page_{page_number}",
        xobject_records,
        painted_rects,
        clip_rects,
        op_hist_by_scope,
    )

    image_xobjs = [x for x in xobject_records if x["subtype"] == "/Image"]
    form_xobjs = [x for x in xobject_records if x["subtype"] == "/Form"]

    total_paint_ops = sum(
        cnt
        for hist in op_hist_by_scope.values()
        for op, cnt in hist.items()
        if op in PAINT_OPS
    )

    extracted_bars: list[dict[str, Any]] = []
    extractable_vector = False
    reason = "no_vector_or_image_graphics_found"

    if painted_rects:
        # Auto-detect axis frame if caller did not supply axis_x0 / axis_x1:
        # look for wide frame rectangle or fall back to min/max bar X extent.
        if axis_x0 is None or axis_x1 is None:
            # Prefer a stroked frame box if one exists with height > 40 pt
            frame_cands = [r for r in painted_rects if r["op"] in ("S", "s") and r["height"] > 40.0 and r["width"] > 50.0]
            if frame_cands:
                frame = max(frame_cands, key=lambda r: r["width"] * r["height"])
                ax0, ax1 = frame["bbox"][0], frame["bbox"][2]
            else:
                ax0 = min(r["bbox"][0] for r in painted_rects)
                ax1 = max(r["bbox"][2] for r in painted_rects)
        else:
            ax0, ax1 = axis_x0, axis_x1
        extracted_bars = map_vector_bars_to_minutes(
            painted_rects,
            axis_x0=ax0,
            axis_x1=ax1,
            duration_min=duration_min,
            lane_names=lane_names,
            lane_y_centers=lane_y_centers,
        )
        if extracted_bars:
            extractable_vector = True
            reason = "vector_bars_extracted"
        else:
            reason = "painted_vector_paths_present_but_no_bars_matched"
    elif image_xobjs:
        extractable_vector = False
        reason = "embedded_raster_image_only_no_vector_bars"

    return {
        "pypdf_version": pypdf.__version__,
        "num_pages": num_pages,
        "page_number": page_number,
        "contents_object_ref": contents_ref,
        "media_box_pt": media_box,
        "crop_box_pt": crop_box,
        "extractable_vector": extractable_vector,
        "reason": reason,
        "total_painted_vector_ops": total_paint_ops,
        "painted_vector_rects_count": len(painted_rects),
        "clip_only_rects_count": len(clip_rects),
        "clip_only_rects": clip_rects,
        "form_xobjects_count": len(form_xobjs),
        "image_xobjects_count": len(image_xobjs),
        "xobjects": xobject_records,
        "operator_histograms_by_scope": op_hist_by_scope,
        "extracted_bars": extracted_bars,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect Ding et al. (2024) PDF page 15 (Fig. 8) at PDF object/stream level."
    )
    parser.add_argument(
        "--pdf",
        type=Path,
        default=DEFAULT_PDF_PATH,
        help="Path to read-only source PDF (never copied into repo).",
    )
    parser.add_argument("--page", type=int, default=15, help="1-indexed PDF page number (default: 15).")
    parser.add_argument("--out-json", type=Path, default=None, help="Optional JSON output path.")
    args = parser.parse_args(argv)

    if args.pdf is None:
        parser.error("pass --pdf or set LAB_PAPER_PDF to a local copy of the paper")
    if not args.pdf.exists():
        raise FileNotFoundError(f"PDF not found at {args.pdf}")

    report = inspect_pdf_page(args.pdf, page_number=args.page)
    text = json.dumps(report, sort_keys=True, indent=2) + "\n"
    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
