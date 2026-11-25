"""Shared §12 solver I/O contract harness for M1-6 baseline solvers.

Obeys spec/d2v3-schema.md §12 strictly using Python 3 standard library only:
- Reads /input/{instance.json, rules.json, params.json} (or --input-dir)
- Writes candidates atomically via sibling .tmp -> fsync -> os.replace:
  - anytime: /output/candidates/cand_0001.json, ...
  - oneshot: /output/solution.json
- Appends telemetry records to /output/progress.jsonl
- Honors both params.json wall_seconds and LAB_DEADLINE_MS env var when present.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from .model import Problem, jcs_bytes, load_json_bytes


def atomic_write_bytes(target: Path, data: bytes) -> None:
    """Atomically publish candidate bytes via hidden sibling .tmp -> fsync -> os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.name}.tmp"
    with open(tmp_path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, target)
    try:
        dir_fd = os.open(str(target.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()


def load_params_file(params_path: Path) -> dict[str, Any]:
    if not params_path.exists():
        return {"params": {}, "seed": 0, "run_id": "local", "wall_seconds": None}
    raw = load_json_bytes(params_path.read_bytes())
    if not isinstance(raw, dict):
        raise ValueError("params.json root must be a JSON object")
    return raw


def compute_soft_deadline(t0_mono: float, wall_seconds: float | None) -> float | None:
    """Compute conservative monotonic soft deadline from wall_seconds and LAB_DEADLINE_MS."""
    candidates: list[float] = []
    if wall_seconds is not None and wall_seconds > 0:
        margin = min(1.0, max(0.05, wall_seconds * 0.05))
        candidates.append(t0_mono + max(0.01, wall_seconds - margin))

    env_dl = os.environ.get("LAB_DEADLINE_MS")
    if env_dl:
        try:
            rem_s = (int(env_dl) - (time.time_ns() // 1_000_000)) / 1000.0
            env_margin = min(0.5, max(0.05, max(0.0, rem_s) * 0.04))
            candidates.append(time.monotonic() + max(0.0, rem_s - env_margin))
        except ValueError:
            pass

    return min(candidates) if candidates else None


def build_common_arg_parser(prog: str, description: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog, description=description)
    parser.add_argument(
        "--input-dir",
        type=Path,
        default=Path("/input"),
        help="Read-only input directory containing instance.json, rules.json, params.json.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("/output"),
        help="Writable output directory for candidates/ or solution.json and progress.jsonl.",
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=Path("/work"),
        help="Writable temporary working directory.",
    )
    parser.add_argument(
        "--mode",
        choices=("anytime", "oneshot"),
        default=None,
        help="Submission mode override (default: params.mode or 'anytime').",
    )
    return parser


def run_solver_cli(
    *,
    solver_name: str,
    input_dir: Path,
    output_dir: Path,
    work_dir: Path,
    mode_override: str | None,
    execute_fn: Callable[
        [
            Problem,
            dict[str, Any],
            int,
            float | None,
            Callable[[int, dict[str, Any], int, int, float], None],
            Callable[[int, int | None, int, float], None],
        ],
        dict[str, Any],
    ],
) -> int:
    """Run a baseline solver under the frozen §12 I/O contract."""
    t0 = time.monotonic()

    instance = load_json_bytes((input_dir / "instance.json").read_bytes())
    rules = load_json_bytes((input_dir / "rules.json").read_bytes())
    params_doc = load_params_file(input_dir / "params.json")

    user_params = params_doc.get("params") or {}
    if not isinstance(user_params, dict):
        raise ValueError("params.json 'params' must be an object")

    seed = int(params_doc.get("seed", 0))
    run_id = str(params_doc.get("run_id", "local"))
    wall_raw = params_doc.get("wall_seconds")
    wall_seconds = float(wall_raw) if wall_raw is not None else None

    mode = mode_override or str(user_params.get("mode", "anytime"))
    if mode not in ("anytime", "oneshot"):
        raise ValueError(f"Unsupported mode: {mode!r} (expected 'anytime' or 'oneshot')")

    min_emit_interval_ms = int(user_params.get("min_emit_interval_ms", 0))
    max_candidates = int(user_params.get("max_candidates", 1024))

    if not work_dir.exists():
        work_dir.mkdir(parents=True, exist_ok=True)
    if not output_dir.exists():
        output_dir.mkdir(parents=True, exist_ok=True)
    cand_dir = output_dir / "candidates"
    if mode == "anytime" and not cand_dir.exists():
        cand_dir.mkdir(parents=True, exist_ok=True)

    progress_path = output_dir / "progress.jsonl"
    problem = Problem.from_dicts(instance, rules)

    append_jsonl(
        progress_path,
        {
            "event": "start",
            "solver": solver_name,
            "run_id": run_id,
            "seed": seed,
            "mode": mode,
            "instance_digest": problem.instance_digest,
            "rules_digest": problem.rules.digest,
            "wall_seconds": wall_seconds,
        },
    )

    emitted_count = 0
    last_emit_mono = -1e9
    last_emitted_obj: int | None = None
    pending_best: tuple[int, dict[str, Any], int, int] | None = None

    def _emit_candidate(
        obj: int,
        schedule: dict[str, Any],
        fe: int,
        iteration: int,
    ) -> None:
        nonlocal emitted_count, last_emit_mono, last_emitted_obj, pending_best
        if emitted_count >= max_candidates:
            return
        if last_emitted_obj is not None and obj >= last_emitted_obj:
            return
        emitted_count += 1
        fname = f"cand_{emitted_count:04d}.json"
        target = cand_dir / fname
        payload = jcs_bytes(schedule)
        atomic_write_bytes(target, payload)
        now = time.monotonic()
        last_emit_mono = now
        last_emitted_obj = obj
        pending_best = None
        append_jsonl(
            progress_path,
            {
                "event": "candidate",
                "solver": solver_name,
                "run_id": run_id,
                "seq": emitted_count,
                "file": f"candidates/{fname}",
                "bytes": len(payload),
                "objective": obj,
                "fe": fe,
                "iter": iteration,
                "elapsed_ms": int((now - t0) * 1000),
            },
        )

    def on_improvement(
        obj: int,
        schedule: dict[str, Any],
        fe: int,
        iteration: int,
        _elapsed: float,
    ) -> None:
        nonlocal pending_best
        if mode != "anytime":
            return
        now = time.monotonic()
        if emitted_count == 0 or (now - last_emit_mono) * 1000.0 >= min_emit_interval_ms:
            _emit_candidate(obj, schedule, fe, iteration)
        else:
            pending_best = (obj, schedule, fe, iteration)

    def on_iteration(
        iteration: int,
        best_obj: int | None,
        fe: int,
        elapsed: float,
    ) -> None:
        if mode == "anytime" and pending_best is not None:
            now = time.monotonic()
            if (now - last_emit_mono) * 1000.0 >= min_emit_interval_ms:
                p_obj, p_sched, p_fe, p_iter = pending_best
                _emit_candidate(p_obj, p_sched, p_fe, p_iter)
        if iteration == 1 or iteration % 25 == 0:
            append_jsonl(
                progress_path,
                {
                    "event": "iter",
                    "solver": solver_name,
                    "run_id": run_id,
                    "iter": iteration,
                    "best_objective": best_obj,
                    "fe": fe,
                    "elapsed_ms": int(elapsed * 1000),
                },
            )

    summary = execute_fn(problem, user_params, seed, wall_seconds, on_improvement, on_iteration)
    best_obj = summary.get("best_objective")
    best_sched = summary.get("best_schedule")
    fe = int(summary.get("fe", 0))
    iters = int(summary.get("iterations_completed", 0))

    if mode == "anytime":
        if (
            best_sched is not None
            and best_obj is not None
            and (last_emitted_obj is None or best_obj < last_emitted_obj)
        ):
            _emit_candidate(best_obj, best_sched, fe, iters)
    else:
        if best_sched is not None and best_obj is not None:
            payload = jcs_bytes(best_sched)
            target = output_dir / "solution.json"
            atomic_write_bytes(target, payload)
            emitted_count = 1
            append_jsonl(
                progress_path,
                {
                    "event": "candidate",
                    "solver": solver_name,
                    "run_id": run_id,
                    "seq": 1,
                    "file": "solution.json",
                    "bytes": len(payload),
                    "objective": best_obj,
                    "fe": fe,
                    "iter": iters,
                    "elapsed_ms": int((time.monotonic() - t0) * 1000),
                },
            )

    done_rec = {
        "event": "done",
        "solver": solver_name,
        "run_id": run_id,
        "status": "ok" if best_obj is not None else "no_feasible_found",
        "stop_reason": summary.get("stop_reason", "completed"),
        "best_objective": best_obj,
        "fe": fe,
        "unique_decodes": int(summary.get("unique_decodes", fe)),
        "iterations_completed": iters,
        "candidates_emitted": emitted_count,
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
    }
    append_jsonl(progress_path, done_rec)
    return 0
