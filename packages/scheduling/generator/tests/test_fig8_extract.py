"""Tests for Fig. 8 PDF stream/object inspector and vector bar coordinate extractor."""
from __future__ import annotations

import io
import unittest

import pypdf
from pypdf.generic import DecodedStreamObject, NameObject

from packages.scheduling.generator.fig8_extract import DEFAULT_PDF_PATH, inspect_pdf_page


def _build_synthetic_vector_gantt_pdf() -> io.BytesIO:
    """Create an in-memory 1-page vector PDF with an axis frame (x=100..460 -> 08:00..09:30) and 5 bars."""
    writer = pypdf.PdfWriter()
    page = writer.add_blank_page(width=595.0, height=794.0)
    # Axis: x in [100, 460] => 360 pt for 90.0 min => 4.0 pt per min.
    # Lanes (bottom-to-top): Robot(y=100), M0(y=130), M1(y=160), M2(y=190), M3(y=220), bar height = 10 pt.
    stream_cmds = "\n".join(
        [
            "q",
            "0 0 0 RG",
            "100 90 360 160 re S",  # axis frame (height 160 > 40 -> detected as axis x=[100, 460])
            "0.8 0.1 0.1 rg",
            "100 95 14 10 re f",    # Robot: 0.0 - 3.5 min (35 ticks)
            "0.2 0.2 0.2 rg",
            "114 125 4 10 re f",    # M0: 3.5 - 4.5 min (10 ticks)
            "0.1 0.6 0.1 rg",
            "120 155 20 10 re f",   # M1: 5.0 - 10.0 min (50 ticks)
            "0.1 0.2 0.8 rg",
            "140 185 24 10 re f",   # M2: 10.0 - 16.0 min (60 ticks)
            "0.9 0.6 0.1 rg",
            "124 215 60 10 re f",   # M3: 6.0 - 21.0 min (150 ticks = 15 min batch!)
            "Q",
        ]
    ).encode("latin1")
    stream = DecodedStreamObject()
    stream.set_data(stream_cmds)
    page[NameObject("/Contents")] = writer._add_object(stream)

    buf = io.BytesIO()
    writer.write(buf)
    buf.seek(0)
    return buf


class TestFig8Extract(unittest.TestCase):
    def test_synthetic_vector_pdf_extracts_exact_minutes(self) -> None:
        buf = _build_synthetic_vector_gantt_pdf()
        report = inspect_pdf_page(buf, page_number=1, duration_min=90.0)
        self.assertTrue(report["extractable_vector"])
        self.assertEqual(report["reason"], "vector_bars_extracted")
        self.assertEqual(report["image_xobjects_count"], 0)
        bars = report["extracted_bars"]
        self.assertEqual(len(bars), 5)

        by_lane = {b["lane"]: b for b in bars}
        self.assertEqual(by_lane["Robot"]["start_min"], 0.0)
        self.assertEqual(by_lane["Robot"]["end_min"], 3.5)
        self.assertEqual(by_lane["Robot"]["duration_ticks"], 35)

        self.assertEqual(by_lane["M0"]["start_min"], 3.5)
        self.assertEqual(by_lane["M0"]["end_min"], 4.5)

        self.assertEqual(by_lane["M1"]["start_min"], 5.0)
        self.assertEqual(by_lane["M1"]["end_min"], 10.0)

        self.assertEqual(by_lane["M2"]["start_min"], 10.0)
        self.assertEqual(by_lane["M2"]["end_min"], 16.0)

        self.assertEqual(by_lane["M3"]["start_min"], 6.0)
        self.assertEqual(by_lane["M3"]["end_min"], 21.0)
        self.assertEqual(by_lane["M3"]["duration_ticks"], 150)

    def test_ding_2024_page15_is_embedded_raster_jpeg(self) -> None:
        if DEFAULT_PDF_PATH is None or not DEFAULT_PDF_PATH.exists():
            self.skipTest(f"External read-only paper PDF not present at {DEFAULT_PDF_PATH}")
        report = inspect_pdf_page(DEFAULT_PDF_PATH, page_number=15)
        self.assertFalse(report["extractable_vector"])
        self.assertEqual(report["reason"], "embedded_raster_image_only_no_vector_bars")
        self.assertEqual(report["total_painted_vector_ops"], 0)
        self.assertEqual(report["painted_vector_rects_count"], 0)
        self.assertEqual(report["clip_only_rects_count"], 2)
        self.assertEqual(report["image_xobjects_count"], 1)

        img = [x for x in report["xobjects"] if x["subtype"] == "/Image"][0]
        self.assertEqual(img["object_ref"], "215 0 R")
        self.assertEqual(img["width_px"], 1500)
        self.assertEqual(img["height_px"], 1607)
        self.assertEqual(img["filter"], "/DCTDecode")
        self.assertEqual(img["color_space"], ["/ICCBased", "604 0 R"])


if __name__ == "__main__":
    unittest.main()
