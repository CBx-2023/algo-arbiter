#!/usr/bin/env python3
"""WP2c concurrent cgroup v2 freezer latency and zero-leak benchmark.

Measures `pause() -> confirm_paused()` latency across concurrency levels
C in {1, 4, 8}, running 30 fresh target-container freeze trials per level
while (C - 1) background containers continuously saturate CPU (1 vCPU each).

Target containers run a 100% CPU-bound Python loop (no sleep) that also
atomically emits candidate files into `/output/candidates/` every ~25 ms,
allowing direct zero-leak verification during a 250 ms post-freeze hold
window on every single trial.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lab.sandbox import (  # noqa: E402
    DEFAULT_SOLVER_IMAGE,
    DockerClient,
    SandboxHandle,
    SandboxSpec,
    ensure_solver_image,
    launch,
)

G11_DIR = REPO_ROOT / "spec" / "schema-v3" / "examples" / "cases" / "g11-none"
G11_INSTANCE = G11_DIR / "instance.json"
G11_RULES = G11_DIR / "rules.json"

BG_BUSY_CODE = """
x = 1
while True:
    x = (x * 1664525 + 1013904223) & 0xffffffff
"""

# Target runs a 100% CPU-bound loop (zero sleep) and atomically emits a tiny
# JSON candidate file every ~25 ms so any freezer leak >25 ms writes a new file.
TARGET_BUSY_WRITER_CODE = """
import os, time

cand_dir = "/output/candidates"
next_emit = time.monotonic()
seq = 0
x = 1
while True:
    for _ in range(2000):
        x = (x * 1664525 + 1013904223) & 0xffffffff
    now = time.monotonic()
    if now >= next_emit:
        seq += 1
        name = f"cand_{seq:05d}.json"
        tmp = os.path.join(cand_dir, f".{name}.tmp")
        dst = os.path.join(cand_dir, name)
        payload = f'{{"seq":{seq},"x":{x}}}\\n'.encode("ascii")
        with open(tmp, "wb") as fh:
            fh.write(payload)
            fh.flush()
        os.replace(tmp, dst)
        next_emit = now + 0.025
"""


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def _summarize(latencies_ms: list[float]) -> dict[str, Any]:
    s = sorted(latencies_ms)
    return {
        "trials": len(s),
        "min_ms": round(s[0], 3),
        "p50_ms": round(_percentile(s, 50), 3),
        "p95_ms": round(_percentile(s, 95), 3),
        "p99_ms": round(_percentile(s, 99), 3),
        "max_ms": round(s[-1], 3),
        "mean_ms": round(statistics.mean(s), 3),
        "stdev_ms": round(statistics.stdev(s), 3) if len(s) > 1 else 0.0,
        "all_ms": [round(v, 3) for v in latencies_ms],
    }


def _launch_bg_container(idx: int, level: int) -> tuple[SandboxHandle, Path]:
    run_dir = Path(tempfile.mkdtemp(prefix=f"wp2c-bg-c{level}-{idx:02d}-"))
    os.chmod(run_dir, 0o700)
    spec = SandboxSpec(
        entry=["python3", "-c", BG_BUSY_CODE],
        input_instance_path=G11_INSTANCE,
        input_rules_path=G11_RULES,
        output_dir=run_dir / "output",
        cpus=1.0,
        memory_bytes=128 * 1024 * 1024,
        auto_enforce=False,
        poll_interval_s=0.1,
        labels={"sapper_lab.bench": "wp2c", "sapper_lab.role": f"bg-c{level}"},
    )
    return launch(spec), run_dir


def bench_level(
    concurrency: int,
    *,
    trials: int = 30,
    warmup_s: float = 0.15,
    freeze_hold_s: float = 0.25,
) -> dict[str, Any]:
    """Run `trials` freeze measurements at total container concurrency `concurrency`."""
    bg_handles: list[tuple[SandboxHandle, Path]] = []
    latencies_ms: list[float] = []
    leak_trials = 0
    total_leaked_files = 0
    rejected_snapshot_entries = 0
    min_cands_at_freeze = 10**9
    bg_cpu_deltas: list[float] = []

    try:
        # Start (concurrency - 1) background CPU-saturating containers.
        for idx in range(concurrency - 1):
            bg_handles.append(_launch_bg_container(idx, concurrency))
        if bg_handles:
            time.sleep(0.25)
        bg_cpu_start = [h.usage().cpu_seconds for h, _ in bg_handles]
        level_t0 = time.monotonic()

        for trial in range(trials):
            run_dir = Path(tempfile.mkdtemp(prefix=f"wp2c-tgt-c{concurrency}-{trial:02d}-"))
            os.chmod(run_dir, 0o700)
            try:
                spec = SandboxSpec(
                    entry=["python3", "-c", TARGET_BUSY_WRITER_CODE],
                    input_instance_path=G11_INSTANCE,
                    input_rules_path=G11_RULES,
                    output_dir=run_dir / "output",
                    cpus=1.0,
                    memory_bytes=128 * 1024 * 1024,
                    auto_enforce=False,
                    poll_interval_s=0.05,
                    labels={"sapper_lab.bench": "wp2c", "sapper_lab.role": f"tgt-c{concurrency}"},
                )
                with launch(spec) as handle:
                    # Wait until target is warm and has emitted at least 1 candidate.
                    warm_deadline = time.monotonic() + max(warmup_s, 0.15)
                    while True:
                        cands = handle.list_live_candidates()
                        if len(cands) >= 2 and time.monotonic() >= warm_deadline:
                            break
                        if time.monotonic() >= warm_deadline + 2.0:
                            break
                        time.sleep(0.01)

                    handle.pause()
                    conf = handle.confirm_paused(timeout_s=5.0)
                    if not conf.paused or conf.basis != "cgroup_freezer":
                        raise RuntimeError(
                            f"c={concurrency} trial={trial} failed to freeze via cgroup_freezer: {conf}"
                        )
                    latencies_ms.append(conf.latency_ms)

                    # Zero-leak check: hold container frozen for freeze_hold_s (~10x emit period).
                    cands_at_freeze = handle.list_live_candidates()
                    min_cands_at_freeze = min(min_cands_at_freeze, len(cands_at_freeze))
                    time.sleep(freeze_hold_s)
                    cands_after_hold = handle.list_live_candidates()
                    leaked = len(cands_after_hold) - len(cands_at_freeze)
                    if leaked != 0 or [p.name for p in cands_after_hold] != [p.name for p in cands_at_freeze]:
                        leak_trials += 1
                        total_leaked_files += max(0, leaked)

                    # Verify snapshot() under WP2b O_NOFOLLOW works cleanly while frozen.
                    snap = handle.snapshot(run_dir / "snap")
                    rejected_snapshot_entries += len(snap.rejected)
                    if len(snap.candidates) != len(cands_at_freeze):
                        leak_trials += 1

                    handle.kill(force=True, remove=True)
            finally:
                shutil.rmtree(run_dir, ignore_errors=True)

        level_wall_s = time.monotonic() - level_t0
        bg_all_running = True
        for (h, _), cpu0 in zip(bg_handles, bg_cpu_start):
            st = h.poll()
            if not st.running or st.paused:
                bg_all_running = False
            bg_cpu_deltas.append(round(h.usage().cpu_seconds - cpu0, 3))
    finally:
        for h, rd in bg_handles:
            try:
                h.kill(force=True, remove=True)
            finally:
                shutil.rmtree(rd, ignore_errors=True)

    bg_avg_util = (
        round((sum(bg_cpu_deltas) / len(bg_cpu_deltas)) / max(level_wall_s, 1e-6), 3)
        if bg_cpu_deltas
        else None
    )
    return {
        "concurrency": concurrency,
        "background_containers": concurrency - 1,
        "background_all_running_at_end": bg_all_running,
        "background_avg_cpu_utilization_per_container": bg_avg_util,
        "level_wall_s": round(level_wall_s, 3),
        "freeze_hold_s": freeze_hold_s,
        "min_candidates_at_freeze": 0 if min_cands_at_freeze == 10**9 else min_cands_at_freeze,
        "leak_trials": leak_trials,
        "total_leaked_files": total_leaked_files,
        "rejected_snapshot_entries": rejected_snapshot_entries,
        "latency": _summarize(latencies_ms),
    }


def bench_simultaneous_burst(concurrency: int = 8, trials: int = 10) -> dict[str, Any]:
    """Bonus diagnostic: simultaneously pause ALL `concurrency` busy containers at once."""
    max_per_burst_ms: list[float] = []
    all_container_ms: list[float] = []
    leak_count = 0

    for trial in range(trials):
        handles: list[tuple[SandboxHandle, Path]] = []
        try:
            for idx in range(concurrency):
                run_dir = Path(tempfile.mkdtemp(prefix=f"wp2c-burst-c{concurrency}-{trial:02d}-{idx:02d}-"))
                os.chmod(run_dir, 0o700)
                spec = SandboxSpec(
                    entry=["python3", "-c", TARGET_BUSY_WRITER_CODE],
                    input_instance_path=G11_INSTANCE,
                    input_rules_path=G11_RULES,
                    output_dir=run_dir / "output",
                    cpus=1.0,
                    memory_bytes=128 * 1024 * 1024,
                    auto_enforce=False,
                    poll_interval_s=0.05,
                    labels={"sapper_lab.bench": "wp2c-burst"},
                )
                handles.append((launch(spec), run_dir))

            time.sleep(0.20)
            barrier = threading.Barrier(concurrency)
            trial_latencies: list[float] = [0.0] * concurrency
            trial_leaks: list[int] = [0] * concurrency
            errors: list[BaseException] = []

            def _pause_one(slot: int, h: SandboxHandle) -> None:
                try:
                    barrier.wait()
                    h.pause()
                    conf = h.confirm_paused(timeout_s=5.0)
                    if not conf.paused:
                        raise RuntimeError(f"burst slot {slot} not paused: {conf}")
                    trial_latencies[slot] = conf.latency_ms
                    c0 = len(h.list_live_candidates())
                    time.sleep(0.20)
                    c1 = len(h.list_live_candidates())
                    trial_leaks[slot] = max(0, c1 - c0)
                except BaseException as exc:
                    errors.append(exc)

            threads = [
                threading.Thread(target=_pause_one, args=(i, h))
                for i, (h, _) in enumerate(handles)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            if errors:
                raise RuntimeError(f"burst trial {trial} failed: {errors[0]}")

            max_per_burst_ms.append(max(trial_latencies))
            all_container_ms.extend(trial_latencies)
            leak_count += sum(trial_leaks)
        finally:
            for h, rd in handles:
                try:
                    h.kill(force=True, remove=True)
                finally:
                    shutil.rmtree(rd, ignore_errors=True)

    return {
        "concurrency": concurrency,
        "burst_trials": trials,
        "total_container_freezes": len(all_container_ms),
        "total_leaked_files": leak_count,
        "per_container_latency": _summarize(all_container_ms),
        "worst_in_burst_latency": _summarize(max_per_burst_ms),
    }


def _check_clean_state() -> dict[str, Any]:
    client = DockerClient()
    containers = client._request(
        "GET",
        "/containers/json",
        params={"all": "true", "filters": json.dumps({"label": ["sapper_lab.managed=true"]})},
    )
    tmp_root = Path(tempfile.gettempdir())
    leftover_staging = sorted(str(p) for p in tmp_root.glob("sapper-sandbox-in-*"))
    leftover_bench = sorted(str(p) for p in tmp_root.glob("wp2c-*"))
    return {
        "remaining_managed_containers": len(containers),
        "remaining_staging_dirs": leftover_staging,
        "remaining_bench_dirs": leftover_bench,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="WP2c concurrent freezer latency benchmark")
    parser.add_argument("--trials", type=int, default=30, help="Trials per concurrency level (default: 30)")
    parser.add_argument("--levels", type=str, default="1,4,8", help="Comma-separated concurrency levels")
    parser.add_argument("--burst-trials", type=int, default=10, help="Simultaneous 8-way burst pause trials")
    args = parser.parse_args()

    levels = [int(x.strip()) for x in args.levels.split(",") if x.strip()]
    img_id = ensure_solver_image(DEFAULT_SOLVER_IMAGE)

    t0 = time.monotonic()
    level_results = [bench_level(c, trials=args.trials) for c in levels]
    burst_result = (
        bench_simultaneous_burst(concurrency=max(levels), trials=args.burst_trials)
        if args.burst_trials > 0 and max(levels) > 1
        else None
    )
    clean_check = _check_clean_state()
    total_wall_s = round(time.monotonic() - t0, 3)

    report = {
        "image": DEFAULT_SOLVER_IMAGE,
        "image_id": img_id,
        "total_wall_s": total_wall_s,
        "levels": level_results,
        "simultaneous_burst_diagnostic": burst_result,
        "post_run_cleanup_check": clean_check,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))

    if clean_check["remaining_managed_containers"] != 0:
        return 2
    if clean_check["remaining_staging_dirs"] or clean_check["remaining_bench_dirs"]:
        return 3
    if any(r["leak_trials"] != 0 for r in level_results):
        return 4
    if burst_result and burst_result["total_leaked_files"] != 0:
        return 5
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
