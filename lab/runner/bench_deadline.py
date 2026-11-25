"""Measure the actual Docker Runner deadline path using a fresh shared L0 per wave.

All attempts (including infra failures) are recorded. Integer close F-D is the scoring
metric; monotonic native stage durations are diagnostic and may overlap that path.
"""

import argparse
import concurrent.futures
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import tempfile
import time

from lab.runner import Runner
from lab.runner.docker_backend import DockerBackend
from lab.runner.intake import SPEC_DIR
from lab.sandbox import DEFAULT_SOLVER_IMAGE, ensure_solver_image

ROOT = Path(__file__).resolve().parents[2]
CASE = SPEC_DIR / "examples/cases/g11-none"
SOLVER = b"""import os,time
from pathlib import Path
out=Path('/output/candidates')
payload=Path('/input/resources/solution.json').read_bytes()
origin=time.monotonic()
for n in range(100):
    temp=out/'.pending.tmp'
    temp.write_bytes(payload + b'\\n'*(n%2))
    temp.replace(out/f'{n:04d}.json')
    end=origin+(n+1)*0.2
    while time.monotonic() < end:
        sum(i*i for i in range(1000))
"""


def utc():
    return datetime.now(timezone.utc).isoformat()


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def read(path):
    return json.loads(path.read_bytes())


def nearest(values, p):
    if not values:
        return None
    return sorted(values)[math.ceil(p * len(values)) - 1]


def distribution(values):
    return {
        "n": len(values),
        **{
            k: nearest(values, p)
            for k, p in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99), ("max", 1.0))
        },
    }


def measures(row):
    close = row.get("close") or {}
    outcome = row.get("outcome") or {}
    usage = outcome.get("usage") or {}
    driver = outcome.get("runner_freeze_trace") or {}
    broker = usage.get("freeze_trace") or {}
    result = {}

    def segment(name, start, end):
        if start is not None and end is not None:
            result[name] = (end - start) / 1e6

    d = driver.get("deadline_ns")
    segment("runner_detect_minus_D_ms", d, driver.get("detected_ns"))
    segment("trigger_minus_D_ms", d, broker.get("trigger_ns"))
    segment(
        "broker_before_docker_request_ms",
        broker.get("trigger_ns"),
        broker.get("docker_request_ns"),
    )
    segment(
        "docker_pause_call_ms",
        broker.get("docker_request_ns"),
        broker.get("pause_return_ns"),
    )
    segment(
        "docker_confirm_observation_ms",
        broker.get("pause_return_ns"),
        broker.get("docker_confirm_ns"),
    )
    segment(
        "docker_confirm_return_tail_ms",
        broker.get("docker_confirm_ns"),
        broker.get("confirm_return_ns"),
    )
    segment("broker_F_minus_D_ms", d, broker.get("docker_confirm_ns"))
    segment(
        "runner_pause_rpc_rtt_ms",
        driver.get("pause_rpc_start_ns"),
        driver.get("pause_rpc_end_ns"),
    )
    segment(
        "barrier_after_freeze_ms",
        broker.get("barrier_start_ns"),
        broker.get("barrier_end_ns"),
    )
    segment(
        "runner_observation_after_native_F_ms",
        broker.get("docker_confirm_ns"),
        driver.get("confirmation_observed_ns"),
    )
    if close:
        result["F_minus_D_ms"] = close["confirmed_ms"] - close["deadline_ms"]
        result["Q_minus_D_ms"] = close["requested_ms"] - close["deadline_ms"]
        if "broker_F_minus_D_ms" in result:
            result["recorded_minus_native_delay_ms"] = (
                result["F_minus_D_ms"] - result["broker_F_minus_D_ms"]
            )
    return result


def summarize(rows):
    metrics = [measures(r) for r in rows]
    names = sorted({k for g in metrics for k in g})
    waves = {}
    for r in rows:
        m = r.get("manifest") or {}
        if "deadline_ms" in m:
            waves.setdefault(r["wave"], []).append(m["deadline_ms"])
    gaps = [
        b - a
        for group in waves.values()
        for a, b in zip(sorted(group), sorted(group)[1:])
    ]
    states = [(r.get("outcome") or {}).get("state", "missing") for r in rows]
    return {
        "attempted": len(rows),
        "with_close": sum(r.get("close") is not None for r in rows),
        "exception_count": sum("error" in r for r in rows),
        "within_tolerance": sum(
            bool((r.get("close") or {}).get("within_tolerance")) for r in rows
        ),
        "live_output_runs": sum(
            any(
                c["basis"] == "live_capture" and c["status"] == "accepted"
                for c in r.get("receipts", [])
            )
            for r in rows
        ),
        "states": {s: states.count(s) for s in sorted(set(states))},
        "observed_deadline_gaps_ms": gaps,
        "deadline_gaps_below_50ms": sum(g < 50 for g in gaps),
        "over_30_ms": sum(x.get("F_minus_D_ms", -1) > 30 for x in metrics),
        "over_50_ms": sum(x.get("F_minus_D_ms", -1) > 50 for x in metrics),
        "distributions_ms": {
            k: distribution([x[k] for x in metrics if k in x]) for k in names
        },
    }


def run_one(runner, run_id, trial, wave, when):
    time.sleep(max(0, when - time.monotonic()))
    row = dict(
        trial=trial,
        wave=wave,
        run_id=run_id,
        entry_utc=utc(),
        entry_monotonic_ns=time.monotonic_ns(),
        load_at_entry=os.getloadavg(),
    )
    try:
        row["outcome"] = runner.run(run_id)
    except Exception as ex:
        row["error"] = f"{type(ex).__name__}: {ex}"
        try:
            runner.backend.kill(runner.root / "attempts" / run_id / "1")
        except Exception as cleanup:
            row["cleanup_error"] = str(cleanup)
    row.update(
        return_utc=utc(),
        return_monotonic_ns=time.monotonic_ns(),
        load_at_return=os.getloadavg(),
    )
    return row


def sample_wave(args, start, count, wave):
    # Match D-004's fresh L0 for single trials; concurrent children share the ledger.
    # Do not read/verify the ledger for reporting while any child still runs.
    with tempfile.TemporaryDirectory(prefix="wp8d-wave-") as l0:
        runner = Runner(l0, DockerBackend())
        instance, rules = [read(CASE / (k + ".json")) for k in ("instance", "rules")]
        iid, rid = runner.register(instance, rules)
        spec = read(SPEC_DIR / "examples/runtime/runspec.json")
        spec.update(
            idempotency_key=f"wp8d-wave-{wave:03d}",
            instances=[iid],
            rules=rid,
            package=runner.ledger.put(b"wp8d-deadline-benchmark-v1"),
            seeds=list(range(start, start + count)),
            params={},
        )
        spec["artifact"] = {
            "bundle": runner.bundle({"solve.py": SOLVER}),
            "entry": ["python3", "/solver/solve.py"],
            "resources": [
                {
                    "path": "solution.json",
                    "digest": runner.ledger.put((CASE / "schedule.json").read_bytes()),
                }
            ],
        }
        spec["protocol"].update(min_interval_ms=0, close_tolerance_ms=150)
        spec["budget"].update(
            wall_seconds=3, total_wall_seconds=3, cpu_seconds=10, threads=1, mem_mib=256
        )
        result = runner.submit(spec)
        if result["errors"] or len(result["new"]) != count:
            raise RuntimeError(str(result))
        when = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=count) as pool:
            tasks = [
                pool.submit(
                    run_one,
                    runner,
                    run_id,
                    start + i,
                    wave,
                    when + i * args.stagger_ms / 1000,
                )
                for i, run_id in enumerate(result["new"])
            ]
            rows = [f.result() for f in tasks]
        streams = {
            name: runner.ledger.records(name)
            for name in (
                "attempt-plans",
                "manifests",
                "close-requests",
                "freeze-confirmations",
                "attempt-close",
                "receipts",
            )
        }
        for row in rows:
            sid = row["run_id"]
            for name, target in (
                ("attempt-plans", "plan"),
                ("manifests", "manifest"),
                ("close-requests", "request"),
                ("freeze-confirmations", "confirmation"),
                ("attempt-close", "close"),
                ("receipts", "receipts"),
            ):
                matches = [
                    x for x in streams[name] if x["run_id"] == sid and x["attempt"] == 1
                ]
                row[target] = (
                    matches if name == "receipts" else next(iter(matches), None)
                )
            row["metrics_ms"] = measures(row)
        return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=30)
    parser.add_argument("--concurrency", type=int, choices=(1, 4), default=1)
    parser.add_argument("--stagger-ms", type=int, default=250)
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="new JSON result file (incrementally checkpointed)",
    )
    args = parser.parse_args()
    if not 1 <= args.runs <= 64 or not 1 <= args.stagger_ms <= 600:
        parser.error("small batch only")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x"):
        pass
    info = {
        "schema": "lab/wp8d-bench@1",
        "start_utc": utc(),
        "python": platform.python_version(),
        "system": platform.platform(),
        "cpus": os.cpu_count(),
        "initial_load": os.getloadavg(),
        "git_head": git("rev-parse", "HEAD"),
        "git_status": git("status", "--porcelain"),
        "implementation_sha256": {
            f.name: hashlib.sha256(f.read_bytes()).hexdigest()
            for f in (
                ROOT / "lab/runner/core.py",
                ROOT / "lab/runner/docker_backend.py",
                Path(__file__),
            )
        },
        "solver_sha256": hashlib.sha256(SOLVER).hexdigest(),
        "runs": args.runs,
        "concurrency": args.concurrency,
        "stagger_ms": args.stagger_ms,
        "clock": "host monotonic_ns; score from frozen attempt-close integer ms",
        "deadline_seconds": 3,
        "close_tolerance_ms": 150,
        "ledger_topology": "fresh shared L0 per wave",
        "image": DEFAULT_SOLVER_IMAGE,
        "samples": [],
    }

    def save():
        info["summary"] = summarize(info["samples"])
        tmp = args.out.with_name(args.out.name + ".partial")
        tmp.write_text(json.dumps(info, indent=2, allow_nan=False) + "\n")
        tmp.replace(args.out)

    save()
    ensure_solver_image(DEFAULT_SOLVER_IMAGE)
    for wave, start in enumerate(range(1, args.runs + 1, args.concurrency), 1):
        count = min(args.concurrency, args.runs - start + 1)
        try:
            rows = sample_wave(args, start, count, wave)
        except Exception as exc:
            rows = [
                dict(
                    trial=start + i,
                    wave=wave,
                    error=f"wave failure: {type(exc).__name__}: {exc}",
                )
                for i in range(count)
            ]
        info["samples"].extend(rows)
        save()
        print(
            wave,
            [
                (
                    r["trial"],
                    (r.get("close") or {}).get("within_tolerance"),
                    measures(r).get("F_minus_D_ms"),
                    (r.get("outcome") or {}).get("state"),
                    r.get("error"),
                )
                for r in rows
            ],
            flush=True,
        )
    info["end_utc"] = utc()
    save()
    return int(
        info["summary"]["exception_count"] > 0
        or info["summary"]["with_close"] != args.runs
        or info["summary"]["live_output_runs"] != args.runs
    )


if __name__ == "__main__":
    raise SystemExit(main())
