#!/usr/bin/env python3
"""Toy anytime solver following the sapper-lab v3.1.1 solver I/O contract.

Reads `/input/params.json` and `/input/resources/template_schedule.json`
(defaulting to the g11-none schedule supplied as a resource) and atomically
writes one candidate per interval into `/output/candidates/cand_NNNN.json`.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path


def main() -> int:
    input_dir = Path("/input")
    output_dir = Path("/output")
    cand_dir = output_dir / "candidates"
    cand_dir.mkdir(parents=True, exist_ok=True)

    params_doc = json.loads((input_dir / "params.json").read_text(encoding="utf-8"))
    params = params_doc.get("params") or {}
    interval_s = float(params.get("interval_s", 1.0))
    max_emit = int(params.get("max_emit", 1000))
    template_rel = params.get("template_resource", "template_schedule.json")
    template_bytes = (input_dir / "resources" / template_rel).read_bytes()

    progress_path = output_dir / "progress.jsonl"
    start = time.monotonic()

    for seq in range(1, max_emit + 1):
        tmp_path = cand_dir / f".cand_{seq:04d}.tmp"
        final_path = cand_dir / f"cand_{seq:04d}.json"
        with open(tmp_path, "wb") as fh:
            fh.write(template_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, final_path)

        with open(progress_path, "a", encoding="utf-8") as pfh:
            rec = {
                "seq": seq,
                "file": final_path.name,
                "elapsed_s": round(time.monotonic() - start, 4),
                "bytes": len(template_bytes),
            }
            pfh.write(json.dumps(rec, separators=(",", ":")) + "\n")
            pfh.flush()

        target = start + seq * interval_s
        sleep_s = target - time.monotonic()
        if sleep_s > 0:
            time.sleep(sleep_s)

    return 0


if __name__ == "__main__":
    sys.exit(main())
