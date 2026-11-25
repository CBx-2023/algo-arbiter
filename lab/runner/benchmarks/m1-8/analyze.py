"""Recompute the M1-8 descriptive statistics from the complete per-wave JSONL files."""
import argparse
from collections import Counter, defaultdict
import gzip
import hashlib
import json
import math
from pathlib import Path
from statistics import fmean

WIDTHS = (1, 2, 4)
TOLERANCE_MS = 150
STAGGER_MS = 75
TARGET = 30


def stats(values):
    """Nearest-rank quantiles; preserve the sample count when a metric is unavailable."""
    ordered = sorted(x for x in values if x is not None)
    if not ordered:
        return {"n": 0}
    if not all(math.isfinite(x) for x in ordered):
        raise ValueError("non-finite measurement")
    size = len(ordered)
    return {
        "n": size, "min": ordered[0], "mean": fmean(ordered),
        "p50": ordered[math.ceil(0.50 * size) - 1],
        "p95": ordered[math.ceil(0.95 * size) - 1],
        "p99": ordered[math.ceil(0.99 * size) - 1], "max": ordered[-1],
    }


def row_metrics(row):
    outcome = row.get("outcome") or {}
    usage = outcome.get("usage") or {}
    tail = row.get("solver_tail") or {}
    witness = row.get("witness") or {}
    m = row.get("manifest") or {}
    p = row.get("plan") or {}
    close = row.get("close") or {}
    lifecycle_ms = (row["end_ns"] - row["start_ns"]) / 1e6
    metrics = {
        "runner_ms": lifecycle_ms, "state": outcome.get("state", "error"),
        "valid_witness": witness.get("status") == "valid" and witness.get("matches") is True,
        "memory_peak_mib": usage["memory_peak_bytes"] / 2**20 if "memory_peak_bytes" in usage else None,
        "throttled_s": usage.get("throttled_seconds"),
        "cpu_core_s": usage.get("cpu_seconds"), "solver_reported_s": tail.get("elapsed_s"),
        "reported_fe": tail.get("fe"), "backend_wall_s": usage.get("wall_seconds"),
        "instance_n": row["n"],
    }
    if tail.get("elapsed_s", 0) > 0 and tail.get("fe") is not None:
        metrics["fe_per_reported_s"] = tail["fe"] / tail["elapsed_s"]
    if m and p:
        # Runner's UTC projection of the plan's host monotonic clock. Conversion
        # is quantized at the same 1 ms resolution as the frozen score.
        seal_ns = p["monotonic_ns"] + (m["sealed_ms"] - p["start_ms"]) * 10**6
        metrics["entry_to_seal_ms"] = (seal_ns - row["start_ns"]) / 1e6
        metrics["window_ms"] = m["deadline_ms"] - m["sealed_ms"]
        if row.get("before_pacing_ns") is not None:
            metrics["entry_to_pacing_ms"] = (row["before_pacing_ns"] - row["start_ns"]) / 1e6
            metrics["pacing_to_seal_ms"] = (seal_ns - row["before_pacing_ns"]) / 1e6
        if metrics["window_ms"] > 0 and metrics["cpu_core_s"] is not None:
            metrics["cpu_cores_per_window"] = metrics["cpu_core_s"] * 1000 / metrics["window_ms"]
    if close.get("kind") == "deadline":
        d, q, f = (close[k] for k in ("deadline_ms", "requested_ms", "confirmed_ms"))
        if d != m["deadline_ms"] or not d <= q <= f:
            raise ValueError(f"invalid deadline timestamps for {row['run_id']}")
        lag = f - d
        if close["within_tolerance"] != (lag <= TOLERANCE_MS):
            raise ValueError(f"inconsistent close tolerance for {row['run_id']}")
        metrics.update(lag_ms=lag, request_lag_ms=q - d, confirmation_ms=f - q,
                       trusted=close["within_tolerance"])
        metrics["post_confirm_ms"] = lifecycle_ms - metrics["entry_to_seal_ms"] - metrics["window_ms"] - lag
    metrics["real_deadline"] = (
        "lag_ms" in metrics and outcome.get("reason") == "timeout" and row.get("solver_returned") is False
        and bool(tail.get("fe", 0)) and (metrics["cpu_core_s"] or 0) > 0
    )
    return metrics


def summarize(width, waves):
    samples = []
    geometries = []
    wave_seconds = 0
    wave_rates = []
    matched = {}
    all_deadlines = []
    for wave in waves:
        rows = wave["rows"]
        if wave["width"] != width or len(rows) != width:
            raise ValueError(f"unexpected wave size in C{width}")
        duration = (wave["end_ns"] - wave["start_ns"]) / 1e9
        if duration <= 0:
            raise ValueError("non-positive wave duration")
        wave_seconds += duration
        batch = [row_metrics(row) for row in rows]
        samples.extend(batch)
        deadlines = sorted(r["manifest"]["deadline_ms"] for r in rows if r.get("manifest"))
        all_deadlines.extend(deadlines)
        gaps = [later - earlier for earlier, later in zip(deadlines, deadlines[1:])]
        first_live = [r["first_live_ms"] for r in rows if r.get("first_live_ms") is not None]
        overlap = min(deadlines) - max(first_live) if len(deadlines) == len(first_live) == width else None
        full_overlap = overlap is not None and overlap > 0
        geometry = full_overlap and all(g >= STAGGER_MS for g in gaps)
        qualifying = geometry and all(s["real_deadline"] and s["valid_witness"] for s in batch)
        geometries.append({"wave": wave["wave"], "observed_gaps_ms": gaps, "live_overlap_ms": overlap,
                           "qualifying": qualifying})
        normal = sum(s["state"] in ("completed", "timeout") for s in batch)
        wave_rates.append(60 * normal / duration)
        for row, sample in zip(rows, batch):
            if sample["real_deadline"] and sample["valid_witness"]:
                key = (row["instance"], row["rules"], row["bundle"], row["seed"])
                if key in matched:
                    raise ValueError(f"nonunique instance and seed under C{width}: {key}")
                matched[key] = sample
    span_seconds = (waves[-1]["end_ns"] - waves[0]["start_ns"]) / 1e9
    for previous, current in zip(waves, waves[1:]):
        if current["start_ns"] < previous["end_ns"]:
            raise ValueError("raw waves must be chronological and nonoverlapping")
    normal = sum(s["state"] in ("timeout", "completed") for s in samples)
    delays = [s["lag_ms"] for s in samples if "lag_ms" in s]
    effective = width * sum(w["qualifying"] for w in geometries)
    phases = ("entry_to_seal_ms", "window_ms", "lag_ms", "post_confirm_ms")
    complete = [s for s in samples if all(p in s for p in phases)]
    total = sum(s["runner_ms"] for s in complete)
    phase_fraction = {p: sum(s[p] for s in complete) / total for p in phases} if total else {}
    fields = (*phases, "runner_ms", "entry_to_pacing_ms", "pacing_to_seal_ms",
              "request_lag_ms", "confirmation_ms", "backend_wall_s", "solver_reported_s",
              "cpu_core_s", "cpu_cores_per_window", "throttled_s", "memory_peak_mib", "reported_fe", "fe_per_reported_s")
    timeline = sorted(all_deadlines)
    trusted = sum(s.get("trusted", False) for s in samples)
    summary = {
        "runs": len(samples), "waves": len(waves), "sum_wave_seconds": wave_seconds,
        "runs_per_min": normal * 60 / wave_seconds, "all_attempts_per_min": len(samples) * 60 / wave_seconds,
        "first_wave_start_to_last_end_seconds": span_seconds, "interwave_gap_seconds": span_seconds - wave_seconds,
        "stage_runs_per_min": normal * 60 / span_seconds,
        "trusted_deadline_runs_per_min": trusted * 60 / wave_seconds,
        "wave_runs_per_min": stats(wave_rates), "states": dict(Counter(s["state"] for s in samples)),
        "deadline_closes": len(delays), "within_150_ms": trusted, "over_150_ms": len(delays) - trusted,
        "valid_witnesses": sum(s["valid_witness"] for s in samples), "real_deadlines": sum(s["real_deadline"] for s in samples),
        "qualifying_samples": effective, "instance_n_counts": dict(Counter(s["instance_n"] for s in samples)),
        "all_deadline_gaps_ms": stats(y - x for x, y in zip(timeline, timeline[1:])),
        "within_wave_gaps_ms": stats(g for w in geometries for g in w["observed_gaps_ms"]),
        "all_members_live_before_first_deadline_ms": stats(w["live_overlap_ms"] for w in geometries),
        "phase_fraction_of_summed_run_time": {"n": len(complete), **phase_fraction},
        "quantiles": {field: stats(s.get(field) for s in samples) for field in fields},
        "by_n": {n: {field: stats(s.get(field) for s in samples if s["instance_n"] == n)
                     for field in ("lag_ms", "cpu_cores_per_window", "fe_per_reported_s", "memory_peak_mib")}
                 for n in sorted({s["instance_n"] for s in samples})},
        "observed_2x_max_ms": 2 * max(delays) if delays else None, "wave_geometry": geometries,
    }
    return summary, matched


def verify_details(path, waves):
    """Cross-check archived receipt streams, terminal candidates and progress against each summary row."""
    with gzip.open(path, "rt", encoding="utf-8") as raw:
        for wave, line in zip(waves, raw, strict=True):
            for row, detail in zip(wave["rows"], json.loads(line), strict=True):
                key = (row["run_id"], row["index"])
                if key != (detail["run_id"], detail["index"]):
                    raise ValueError(f"{path}: mismatched attempt {key}")
                accepted = [r for r in detail["receipts"] if r["status"] == "accepted"]
                if row["accepted"] != len(accepted) or bool(row["witness"]) != bool(accepted):
                    raise ValueError(f"{key}: candidate count")
                if accepted:
                    sha = "sha256:" + hashlib.sha256(detail["final_candidate"].encode()).hexdigest()
                    if sha != accepted[-1]["raw_sha256"] or sha != row["witness"]["digest"]:
                        raise ValueError(f"{key}: terminal candidate digest")
                records = []
                progress = detail["progress"]
                lines = progress.splitlines()
                for index, entry in enumerate(lines):
                    try:
                        records.append(json.loads(entry))
                    except ValueError:
                        if index + 1 < len(lines) or progress.endswith("\n"):
                            raise ValueError(f"{key}: malformed complete progress record") from None
                if row["solver_tail"] != (records[-1] if records else None):
                    raise ValueError(f"{key}: progress tail")
                if row["solver_returned"] != any(r["event"] == "returned" for r in records):
                    raise ValueError(f"{key}: return status")


def analyze(directory):
    levels = {}
    matched = {}
    for width in WIDTHS:
        path = directory / f"raw-c{width}.jsonl"
        with path.open() as src:
            waves = [json.loads(line) for line in src if line.strip()]
        if not waves:
            raise ValueError(f"no waves in {path}")
        verify_details(directory / f"details-c{width}.jsonl.gz", waves)
        levels[width], matched[width] = summarize(width, waves)
    supported = 0
    for width in WIDTHS:
        level = levels[width]
        baseline_rate = levels[1]["runs_per_min"]
        level["throughput_speedup_vs_c1"] = level["runs_per_min"] / baseline_rate if baseline_rate else None
        keys = sorted(matched[1].keys() & matched[width].keys())
        level["paired_to_c1"] = {}
        for n in sorted({s["instance_n"] for s in matched[1].values()}):
            pairs = [(matched[width][k], matched[1][k]) for k in keys if matched[1][k]["instance_n"] == n]
            level["paired_to_c1"][n] = {
                field: stats(a[field] / b[field] for a, b in pairs if a.get(field) is not None and b.get(field, 0) > 0)
                for field in ("cpu_cores_per_window", "fe_per_reported_s")
            }
        meets_guard = (level["qualifying_samples"] >= TARGET and level["observed_2x_max_ms"] <= TOLERANCE_MS
                       and level["within_150_ms"] == level["runs"]
                       and level["all_deadline_gaps_ms"]["min"] >= STAGGER_MS)
        level["meets_d005_guard"] = meets_guard
        if meets_guard and (width == 1 or supported == width // 2):
            supported = width
    return {"concurrency": levels, "largest_tested_cap_with_150_ms_and_2x_margin": supported or None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--out", type=Path, help="defaults to summary.json under --dir")
    args = parser.parse_args()
    result = analyze(args.dir)
    destination = args.out or args.dir / "summary.json"
    destination.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
