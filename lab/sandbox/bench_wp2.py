#!/usr/bin/env python3
"""Reproducible WP2 small-batch empirical measurements.

Runs the 3 required measurements from docs/tasks/agy-batch1.md (WP2):
1. Toy anytime solver (1s interval, g11-none schedule): live visibility,
   deadline pause -> confirm_paused -> snapshot -> black-box ding_m0_ref.judge.
2. 30-trial cgroup v2 freezer latency distribution (pause request -> confirm):
   min / P50 / P95 / max in ms.
3. 5-second CPU busy-loop accuracy test: container time.process_time() vs
   host cgroup v2 cpu.stat usage_usec (absolute and relative error).
"""
from __future__ import annotations

import json
import math
import os
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
SPEC_DIR = REPO_ROOT / "spec" / "schema-v3"
if str(SPEC_DIR) not in sys.path:
    sys.path.insert(0, str(SPEC_DIR))

import ding_m0_ref  # noqa: E402
from lab.sandbox import DEFAULT_SOLVER_IMAGE, SandboxSpec, ensure_solver_image, launch  # noqa: E402

G11_DIR = REPO_ROOT / "spec" / "schema-v3" / "examples" / "cases" / "g11-none"
G11_INSTANCE = G11_DIR / "instance.json"
G11_RULES = G11_DIR / "rules.json"
G11_SCHEDULE = G11_DIR / "schedule.json"


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def bench_toy_anytime() -> dict:
    run_dir = Path(tempfile.mkdtemp(prefix="wp2-bench-toy-"))
    os.chmod(run_dir, 0o700)
    validators = ding_m0_ref.load_validators(SPEC_DIR / "schemas")
    inst_obj = json.loads(G11_INSTANCE.read_text(encoding="utf-8"))
    rules_obj = json.loads(G11_RULES.read_text(encoding="utf-8"))

    try:
        spec = SandboxSpec(
            entry=["python3", "/solver/toy_solver.py"],
            input_instance_path=G11_INSTANCE,
            input_rules_path=G11_RULES,
            output_dir=run_dir / "output",
            solver_bundle_dir=REPO_ROOT / "sandbox",
            resources={"template_schedule.json": G11_SCHEDULE},
            params={
                "params": {"interval_s": 1.0, "template_resource": "template_schedule.json"},
                "seed": 1,
                "run_id": "wp2-bench-toy",
                "wall_seconds": 4,
            },
            auto_enforce=False,
        )
        timeline = []
        with launch(spec) as handle:
            t0 = time.monotonic()
            for step in range(4):
                time.sleep(0.95)
                cands = [p.name for p in handle.list_live_candidates()]
                timeline.append({"t_s": round(time.monotonic() - t0, 3), "live_count": len(cands), "files": cands})

            handle.pause()
            conf = handle.confirm_paused(timeout_s=5.0)
            count_frozen = len(handle.list_live_candidates())
            time.sleep(1.2)
            count_after_wait = len(handle.list_live_candidates())

            snap = handle.snapshot(run_dir / "snap")
            judged = []
            for cf in snap.candidates:
                v = ding_m0_ref.judge(inst_obj, rules_obj, cf.dest_path.read_bytes(), validators)
                judged.append({"file": cf.relpath, "status": v["status"], "objective": v["objective"]})
            usage = handle.usage()
            handle.kill()

        return {
            "timeline": timeline,
            "pause_latency_ms": round(conf.latency_ms, 3),
            "pause_basis": conf.basis,
            "count_at_freeze": count_frozen,
            "count_after_1_2s_frozen": count_after_wait,
            "snapshot_id": snap.snapshot_id,
            "judged": judged,
            "usage": {
                "cpu_seconds": round(usage.cpu_seconds, 6),
                "memory_peak_bytes": usage.memory_peak_bytes,
                "wall_seconds": round(usage.wall_seconds, 4),
            },
        }
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)


def bench_freeze_latency(trials: int = 30) -> dict:
    """Measure 30 pause-request -> confirm_paused latencies on an active busy container."""
    latencies_ms: list[float] = []
    # Run 30 separate container freeze cycles (fresh container per trial to avoid warm-cache bias).
    for i in range(trials):
        run_dir = Path(tempfile.mkdtemp(prefix=f"wp2-bench-freeze-{i:02d}-"))
        os.chmod(run_dir, 0o700)
        try:
            spec = SandboxSpec(
                entry=["python3", "-c", "x=0\nwhile True:\n x=(x+1)&0xffffffff"],
                input_instance_path=G11_INSTANCE,
                input_rules_path=G11_RULES,
                output_dir=run_dir / "output",
                cpus=1.0,
                auto_enforce=False,
            )
            with launch(spec) as handle:
                time.sleep(0.15)
                handle.pause()
                conf = handle.confirm_paused(timeout_s=5.0)
                if not conf.paused:
                    raise RuntimeError(f"trial {i} failed to pause: {conf}")
                latencies_ms.append(conf.latency_ms)
                handle.kill()
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

    s = sorted(latencies_ms)
    return {
        "trials": trials,
        "min_ms": round(s[0], 3),
        "p50_ms": round(_percentile(s, 50), 3),
        "p95_ms": round(_percentile(s, 95), 3),
        "p99_ms": round(_percentile(s, 99), 3),
        "max_ms": round(s[-1], 3),
        "mean_ms": round(statistics.mean(s), 3),
        "stdev_ms": round(statistics.stdev(s), 3) if len(s) > 1 else 0.0,
        "all_ms": [round(x, 3) for x in latencies_ms],
    }


def bench_cpu_busy_loop(target_s: float = 5.0, trials: int = 3) -> dict:
    """Run a deterministic CPU busy-loop for target_s and compare cgroup v2 cpu.stat vs process_time()."""
    busy_code = f"""
import json, time
t0 = time.process_time()
w0 = time.monotonic()
x = 0
while time.process_time() - t0 < {target_s!r}:
    for _ in range(10000):
        x = (x * 1664525 + 1013904223) & 0xffffffff
proc_s = time.process_time() - t0
wall_s = time.monotonic() - w0
print(json.dumps({{"internal_proc_s": proc_s, "internal_wall_s": wall_s, "checksum": x}}))
"""
    rows = []
    for i in range(trials):
        run_dir = Path(tempfile.mkdtemp(prefix=f"wp2-bench-cpu-{i:02d}-"))
        os.chmod(run_dir, 0o700)
        try:
            spec = SandboxSpec(
                entry=["python3", "-c", busy_code],
                input_instance_path=G11_INSTANCE,
                input_rules_path=G11_RULES,
                output_dir=run_dir / "output",
                cpus=1.0,
                wall_seconds=30.0,
                auto_enforce=True,
                poll_interval_s=0.02,
            )
            with launch(spec) as handle:
                st = handle.wait(timeout_s=30.0)
                stdout, stderr = handle.read_logs()
                if st.exit_code != 0:
                    raise RuntimeError(f"busy loop failed: {stderr.decode()}")
                internal = json.loads(stdout.decode("utf-8").strip())
                usage = handle.usage()
                handle.kill()

            abs_err = usage.cpu_seconds - internal["internal_proc_s"]
            rel_err_pct = (abs_err / internal["internal_proc_s"]) * 100.0
            rows.append(
                {
                    "trial": i + 1,
                    "internal_proc_s": round(internal["internal_proc_s"], 6),
                    "cgroup_cpu_s": round(usage.cpu_seconds, 6),
                    "cgroup_user_s": round(usage.user_cpu_seconds, 6),
                    "cgroup_sys_s": round(usage.system_cpu_seconds, 6),
                    "abs_diff_s": round(abs_err, 6),
                    "rel_diff_pct": round(rel_err_pct, 3),
                    "host_wall_s": round(usage.wall_seconds, 4),
                    "memory_peak_bytes": usage.memory_peak_bytes,
                    "samples": usage.samples,
                }
            )
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)
    return {"target_s": target_s, "trials": rows}


def main() -> int:
    img_id = ensure_solver_image(DEFAULT_SOLVER_IMAGE)
    result = {
        "image": DEFAULT_SOLVER_IMAGE,
        "image_id": img_id,
        "toy_anytime": bench_toy_anytime(),
        "freeze_latency_30": bench_freeze_latency(30),
        "cpu_busy_5s": bench_cpu_busy_loop(5.0, trials=3),
    }
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
