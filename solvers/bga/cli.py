"""Solver I/O contract CLI entrypoint for BGA (spec/d2v3-schema.md §12).

Default paths follow the sandbox contract:
  /input/instance.json
  /input/rules.json
  /input/params.json
  /work
  /output/candidates/cand_0001.json (anytime) or /output/solution.json (oneshot)
  /output/progress.jsonl (telemetry)

Zero-argument execution (`python3 -m solvers.bga`) directly obeys the sandbox
contract; `--input-dir`, `--output-dir`, `--work-dir`, `--mode` allow host runs.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from .bga import BGAConfig, BGASolver
from .model import Problem, jcs_bytes, load_json_bytes


def atomic_write_bytes(target: Path, data: bytes) -> None:
    """Atomically write bytes via sibling hidden .tmp file -> fsync -> os.replace."""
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
        # Best-effort directory fsync; some container/virtual filesystems reject it.
        pass


def _append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()


def _load_params_file(params_path: Path) -> dict[str, Any]:
    if not params_path.exists():
        return {"params": {}, "seed": 0, "run_id": "local", "wall_seconds": None}
    raw = load_json_bytes(params_path.read_bytes())
    if not isinstance(raw, dict):
        raise ValueError("params.json root must be a JSON object")
    return raw


def run_cli(
    input_dir: Path,
    output_dir: Path,
    work_dir: Path,
    mode_override: str | None = None,
) -> int:
    t0 = time.monotonic()

    instance_path = input_dir / "instance.json"
    rules_path = input_dir / "rules.json"
    params_path = input_dir / "params.json"

    instance = load_json_bytes(instance_path.read_bytes())
    rules = load_json_bytes(rules_path.read_bytes())
    params_doc = _load_params_file(params_path)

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

    # Ensure writable work/output directories exist without touching read-only parent mounts.
    if not work_dir.exists():
        work_dir.mkdir(parents=True, exist_ok=True)
    if not output_dir.exists():
        output_dir.mkdir(parents=True, exist_ok=True)
    cand_dir = output_dir / "candidates"
    if mode == "anytime" and not cand_dir.exists():
        cand_dir.mkdir(parents=True, exist_ok=True)

    progress_path = output_dir / "progress.jsonl"
    problem = Problem.from_dicts(instance, rules)
    config = BGAConfig.from_params(user_params)
    solver = BGASolver(problem, config)

    start_record: dict[str, Any] = {
        "event": "start",
        "run_id": run_id,
        "seed": seed,
        "mode": mode,
        "instance_digest": problem.instance_digest,
        "rules_digest": problem.rules.digest,
        "pop_size": config.pop_size,
        "max_iter": config.max_iter,
        "wall_seconds": wall_seconds,
    }
    if config.decoder != "faithful":
        start_record["decoder"] = config.decoder
    _append_jsonl(progress_path, start_record)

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
        _append_jsonl(
            progress_path,
            {
                "event": "candidate",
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
        # Flush throttled improvement once min_emit_interval_ms has passed.
        if mode == "anytime" and pending_best is not None:
            now = time.monotonic()
            if (now - last_emit_mono) * 1000.0 >= min_emit_interval_ms:
                p_obj, p_sched, p_fe, p_iter = pending_best
                _emit_candidate(p_obj, p_sched, p_fe, p_iter)
        if iteration == 1 or iteration % 10 == 0 or iteration == config.max_iter:
            _append_jsonl(
                progress_path,
                {
                    "event": "iter",
                    "run_id": run_id,
                    "iter": iteration,
                    "best_objective": best_obj,
                    "fe": fe,
                    "elapsed_ms": int(elapsed * 1000),
                },
            )

    result = solver.solve(
        seed=seed,
        wall_seconds=wall_seconds,
        on_improvement=on_improvement,
        on_iteration=on_iteration,
    )

    if mode == "anytime":
        # Always flush final best improvement if throttled earlier.
        if (
            result.best_schedule is not None
            and result.best_objective is not None
            and (last_emitted_obj is None or result.best_objective < last_emitted_obj)
        ):
            _emit_candidate(
                result.best_objective,
                result.best_schedule,
                result.fe,
                result.iterations_completed,
            )
    else:
        # Oneshot mode: write single final solution to /output/solution.json.
        if result.best_schedule is not None and result.best_objective is not None:
            payload = jcs_bytes(result.best_schedule)
            target = output_dir / "solution.json"
            atomic_write_bytes(target, payload)
            emitted_count = 1
            _append_jsonl(
                progress_path,
                {
                    "event": "candidate",
                    "run_id": run_id,
                    "seq": 1,
                    "file": "solution.json",
                    "bytes": len(payload),
                    "objective": result.best_objective,
                    "fe": result.fe,
                    "iter": result.iterations_completed,
                    "elapsed_ms": int((time.monotonic() - t0) * 1000),
                },
            )

    _append_jsonl(
        progress_path,
        {
            "event": "done",
            "run_id": run_id,
            "status": "ok" if result.best_objective is not None else "no_feasible_found",
            "stop_reason": result.stop_reason,
            "best_objective": result.best_objective,
            "fe": result.fe,
            "unique_decodes": result.unique_decodes,
            "iterations_completed": result.iterations_completed,
            "candidates_emitted": emitted_count,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        },
    )
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="solvers.bga",
        description="Ding et al. 2024 BGA solver for ding-m0 (schema v3.1.1).",
    )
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


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    return run_cli(
        input_dir=args.input_dir,
        output_dir=args.output_dir,
        work_dir=args.work_dir,
        mode_override=args.mode,
    )


if __name__ == "__main__":
    sys.exit(main())
