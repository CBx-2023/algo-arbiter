"""Small-batch host benchmark for WP12 BGA solver.

Runs paper parameters (pop=40, iter=100, 3 seeds per instance) through the
solver's anytime I/O contract on:
  1. Appendix A under both `per_unit_at_batch` (assert <= 760) and `per_trip`
  2. All unique registrable golden instances in spec/schema-v3/examples/cases/
     with len(jobs) <= 3 (deduplicated by (instance_digest, rules_digest)).

Black-box verifies 100% of all submitted candidates via ding_m0_ref.judge().
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from solvers.bga.cli import run_cli
from solvers.bga.model import jcs_bytes

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_DIR = REPO_ROOT / "spec" / "schema-v3"
CASES_DIR = SPEC_DIR / "examples" / "cases"

if str(SPEC_DIR) not in sys.path:
    sys.path.insert(0, str(SPEC_DIR))
import ding_m0_ref as _ref  # noqa: E402


def discover_small_batch_instances() -> list[dict[str, Any]]:
    """Collect deduplicated registrable golden instances with len(jobs) <= 3."""
    V = _ref.load_validators(SPEC_DIR / "schemas")
    grouped: dict[tuple[str, str], list[str]] = {}
    for d in sorted(CASES_DIR.iterdir()):
        if not d.is_dir():
            continue
        inst = json.loads((d / "instance.json").read_text(encoding="utf-8"))
        rules = json.loads((d / "rules.json").read_text(encoding="utf-8"))
        if len(inst.get("jobs", [])) > 3:
            continue
        errs = _ref.register(inst, rules, V)
        if errs:
            continue
        key = (_ref.digest(inst), _ref.digest(rules))
        grouped.setdefault(key, []).append(d.name)

    items: list[dict[str, Any]] = []
    for (idig, rdig), names in grouped.items():
        # Prefer a valid golden case name if present as the canonical label.
        primary = names[0]
        ref_valid_obj: int | None = None
        for nm in names:
            exp = json.loads((CASES_DIR / nm / "expect.json").read_text(encoding="utf-8"))
            if exp.get("status") == "valid":
                primary = nm
                ref_valid_obj = exp.get("objective")
                break
        inst = json.loads((CASES_DIR / primary / "instance.json").read_text(encoding="utf-8"))
        rules = json.loads((CASES_DIR / primary / "rules.json").read_text(encoding="utf-8"))
        items.append(
            {
                "name": primary,
                "aliases": names,
                "instance_digest": idig,
                "rules_digest": rdig,
                "instance": inst,
                "rules": rules,
                "n_jobs": len(inst["jobs"]),
                "n_ops": sum(len(j["route"]) for j in inst["jobs"]),
                "transport_time": rules["transport_time"],
                "virtual_unload": rules["batch"]["virtual"]["unload"],
                "ref_valid_obj": ref_valid_obj,
            }
        )
    # Sort Appendix A first, then alphabetically.
    items.sort(key=lambda x: (0 if x["name"].startswith("appendix-a") else 1, x["name"]))
    return items


def run_benchmark(
    seeds: tuple[int, ...] = (101, 202, 303),
    pop_size: int = 40,
    max_iter: int = 100,
    wall_seconds: int = 60,
) -> dict[str, Any]:
    V = _ref.load_validators(SPEC_DIR / "schemas")
    instances = discover_small_batch_instances()
    bench_t0 = time.monotonic()

    rows: list[dict[str, Any]] = []
    total_candidates = 0
    total_valid = 0
    all_ok = True

    for item in instances:
        inst = item["instance"]
        rules = item["rules"]
        seed_objs: list[int | None] = []
        seed_fes: list[int] = []
        seed_unique: list[int] = []
        seed_ms: list[float] = []
        seed_cands: list[int] = []
        invalid_details: list[str] = []

        for seed in seeds:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                in_dir = root / "input"
                out_dir = root / "output"
                work_dir = root / "work"
                in_dir.mkdir()
                (in_dir / "instance.json").write_bytes(jcs_bytes(inst))
                (in_dir / "rules.json").write_bytes(jcs_bytes(rules))
                (in_dir / "params.json").write_text(
                    json.dumps(
                        {
                            "params": {"pop_size": pop_size, "max_iter": max_iter},
                            "seed": seed,
                            "run_id": f"bench-{item['name']}-s{seed}",
                            "wall_seconds": wall_seconds,
                        }
                    ),
                    encoding="utf-8",
                )

                t0 = time.monotonic()
                rc = run_cli(in_dir, out_dir, work_dir, mode_override="anytime")
                dt_ms = (time.monotonic() - t0) * 1000.0
                if rc != 0:
                    all_ok = False
                    invalid_details.append(f"seed={seed}: exit_code={rc}")

                cand_files = sorted((out_dir / "candidates").glob("*.json"))
                seed_best: int | None = None
                for cf in cand_files:
                    total_candidates += 1
                    verdict = _ref.judge(inst, rules, cf.read_bytes(), V)
                    if (
                        verdict.get("status") == "valid"
                        and verdict.get("objective_matches_claim") is True
                    ):
                        total_valid += 1
                        obj_v = int(verdict["objective"])
                        if seed_best is None or obj_v < seed_best:
                            seed_best = obj_v
                    else:
                        all_ok = False
                        invalid_details.append(f"seed={seed} {cf.name}: {verdict}")

                done_rec = json.loads(
                    (out_dir / "progress.jsonl").read_text("utf-8").strip().splitlines()[-1]
                )
                seed_objs.append(seed_best)
                seed_fes.append(int(done_rec["fe"]))
                seed_unique.append(int(done_rec["unique_decodes"]))
                seed_ms.append(dt_ms)
                seed_cands.append(len(cand_files))

        finite_objs = [o for o in seed_objs if o is not None]
        best_obj = min(finite_objs) if finite_objs else None
        mean_obj = statistics.mean(finite_objs) if finite_objs else None

        # Hard acceptance check for Appendix A per_unit_at_batch <= 760.
        if item["name"] == "appendix-a-units":
            if best_obj is None or best_obj > 760:
                all_ok = False
                invalid_details.append(f"appendix-a-units obj={best_obj} > 760")

        rows.append(
            {
                "name": item["name"],
                "aliases_count": len(item["aliases"]),
                "n_jobs": item["n_jobs"],
                "n_ops": item["n_ops"],
                "transport_time": item["transport_time"],
                "virtual_unload": item["virtual_unload"],
                "ref_valid_obj": item["ref_valid_obj"],
                "seed_objs": seed_objs,
                "best_obj": best_obj,
                "mean_obj": round(mean_obj, 2) if mean_obj is not None else None,
                "mean_wall_ms": round(statistics.mean(seed_ms), 2),
                "mean_fe": round(statistics.mean(seed_fes), 1),
                "mean_unique_decodes": round(statistics.mean(seed_unique), 1),
                "total_cands": sum(seed_cands),
                "invalid_details": invalid_details,
            }
        )

    total_elapsed = time.monotonic() - bench_t0
    return {
        "pop_size": pop_size,
        "max_iter": max_iter,
        "seeds": list(seeds),
        "unique_instances": len(rows),
        "total_candidates_submitted": total_candidates,
        "total_candidates_valid": total_valid,
        "total_elapsed_s": round(total_elapsed, 3),
        "all_ok": all_ok,
        "rows": rows,
    }


def _print_table(report: dict[str, Any]) -> None:
    print(
        f"WP12 Small-Batch Host Benchmark | pop={report['pop_size']} "
        f"iter={report['max_iter']} seeds={report['seeds']}"
    )
    print(
        f"Instances={report['unique_instances']} | "
        f"Candidates valid={report['total_candidates_valid']}/{report['total_candidates_submitted']} | "
        f"Total wall={report['total_elapsed_s']:.3f}s | all_ok={report['all_ok']}"
    )
    hdr = (
        f"{'Instance':30s} {'J':>2s} {'L':>2s} {'Rule':18s} {'Ref':>5s} "
        f"{'Best':>5s} {'Mean':>7s} {'Wall(ms)':>8s} {'MeanFE':>8s} {'Uniq':>6s} {'Cands':>5s}"
    )
    print("-" * len(hdr))
    print(hdr)
    print("-" * len(hdr))
    for r in report["rows"]:
        rule_tag = (
            ("unit" if r["transport_time"] == "per_unit_at_batch" else "trip")
            + "/"
            + ("sup" if r["virtual_unload"] == "trip_to_supply" else "none")
        )
        ref_s = "-" if r["ref_valid_obj"] is None else str(r["ref_valid_obj"])
        best_s = "INFS" if r["best_obj"] is None else str(r["best_obj"])
        mean_s = "INFS" if r["mean_obj"] is None else f"{r['mean_obj']:.2f}"
        print(
            f"{r['name']:30s} {r['n_jobs']:2d} {r['n_ops']:2d} {rule_tag:18s} {ref_s:>5s} "
            f"{best_s:>5s} {mean_s:>7s} {r['mean_wall_ms']:8.2f} {r['mean_fe']:8.1f} "
            f"{r['mean_unique_decodes']:6.1f} {r['total_cands']:5d}"
        )
        if r["invalid_details"]:
            print(f"  !! ERRORS: {r['invalid_details']}")
    print("-" * len(hdr))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="WP12 small-batch host benchmark.")
    ap.add_argument("--pop-size", type=int, default=40)
    ap.add_argument("--max-iter", type=int, default=100)
    ap.add_argument("--seeds", type=int, nargs="+", default=[101, 202, 303])
    ap.add_argument("--json-out", type=Path, default=None)
    args = ap.parse_args(argv)

    report = run_benchmark(
        seeds=tuple(args.seeds),
        pop_size=args.pop_size,
        max_iter=args.max_iter,
    )
    _print_table(report)
    if args.json_out is not None:
        args.json_out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0 if report["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
