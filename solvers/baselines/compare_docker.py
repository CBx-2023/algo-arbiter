#!/usr/bin/env python3
"""M1-6 small-batch Docker comparison driver: BGA (faithful) vs RKGA (Baseline A) vs LRPT (Baseline B).

Runs all three solvers through the unmodified production chain:
  Runner + DockerBackend + Sandbox (`sapper-lab-solver:v1`) + Referee (`judge_capture` /
  `publish_verdict` / `select_attempt`)

Dataset (15 instances, unified D-008 rule `per_unit_at_batch` / `appendix-a-units`):
  - `tiny-v1.1`: all 6 instances (with independently verified CP-SAT + HiGHS MIP optima under D-008)
  - `GeneratorSpec v1 dev/`: 9 instances with n=6 (1 per (m, L) in {3,6,10} x {1,2,5}, seed=0)

Equal wall-clock budget (default 10 s), 2 seeds [101, 202] -> 15 x 3 x 2 = 90 Docker child runs.
Keeps temporary L0 strictly outside the git repository (mode 0700) and cleans it up on exit.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lab.referee import Referee  # noqa: E402
from lab.runner import Runner  # noqa: E402
from lab.runner.docker_backend import DockerBackend  # noqa: E402
from lab.runner.intake import frozen  # noqa: E402
from lab.sandbox import DEFAULT_SOLVER_IMAGE, DockerClient, ensure_solver_image  # noqa: E402
from packages.scheduling.bounds import evaluate as evaluate_bounds  # noqa: E402

SEEDS = [101, 202]
WALL_SECONDS = 10
TOTAL_WALL_SECONDS = 25
CPU_SECONDS = 20
MEM_MIB = 512
CLOSE_TOLERANCE_MS = 150  # D-005
MAX_WORKERS = 3           # <= 4 per D-005
LAUNCH_STAGGER_S = 0.30   # >= 75 ms per D-005

BGA_BUNDLE_FILES = (
    "solvers/bga/__init__.py",
    "solvers/bga/__main__.py",
    "solvers/bga/model.py",
    "solvers/bga/decoder.py",
    "solvers/bga/bga.py",
    "solvers/bga/cli.py",
)

BASELINE_A_BUNDLE_FILES = (
    "solvers/baselines/__init__.py",
    "solvers/baselines/model.py",
    "solvers/baselines/io_contract.py",
    "solvers/baselines/rkga.py",
)

BASELINE_B_BUNDLE_FILES = (
    "solvers/baselines/__init__.py",
    "solvers/baselines/model.py",
    "solvers/baselines/io_contract.py",
    "solvers/baselines/lrpt.py",
)

SOLVER_SPECS = (
    {
        "solver_id": "bga_faithful",
        "label": "BGA (Ding 2024 faithful)",
        "bundle_files": BGA_BUNDLE_FILES,
        "entry": ["python3", "-B", "-m", "solvers.bga"],
        "params": {"pop_size": 40, "max_iter": 100, "decoder": "faithful"},
    },
    {
        "solver_id": "baseline_a_rkga",
        "label": "Baseline A (RKGA / BRKGA)",
        "bundle_files": BASELINE_A_BUNDLE_FILES,
        "entry": ["python3", "-B", "-m", "solvers.baselines.rkga"],
        "params": {"pop_size": 40, "max_iter": 1000},
    },
    {
        "solver_id": "baseline_b_lrpt",
        "label": "Baseline B (LRPT deterministic)",
        "bundle_files": BASELINE_B_BUNDLE_FILES,
        "entry": ["python3", "-B", "-m", "solvers.baselines.lrpt"],
        "params": {},
    },
)


def _prove_tiny_opt_under_d008(inst_path: Path, rules_path: Path) -> dict[str, Any]:
    """Cross-verify tiny optimum under D-008 using both independent exact solvers (CP-SAT + HiGHS MIP)."""
    cp_proc = subprocess.run(
        [sys.executable, "-B", "-m", "conformance.cpsat", str(inst_path), str(rules_path), "--seconds", "10"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    mip_proc = subprocess.run(
        [sys.executable, "-B", "-m", "conformance.mip", str(inst_path), str(rules_path), "--seconds", "10"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    cp = json.loads(cp_proc.stdout)
    mp = json.loads(mip_proc.stdout)
    if cp.get("status") != "OPTIMAL" or mp.get("status") != "optimal":
        raise RuntimeError(f"tiny exact solver did not prove OPT: cpsat={cp} mip={mp}")
    if int(cp["objective"]) != int(mp["objective"]):
        raise RuntimeError(f"CP-SAT vs MIP OPT disagreement: {cp['objective']} vs {mp['objective']}")
    return {
        "opt": int(cp["objective"]),
        "cpsat_status": cp["status"],
        "mip_status": mp["status"],
    }


def _load_cases(d008_rules: dict[str, Any], d008_rules_path: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    sched_base = REPO_ROOT / "packages" / "scheduling"

    # 1. All 6 tiny-v1.1 instances
    tiny_rel = sched_base / "releases" / "tiny-v1.1"
    tiny_cat = json.loads((tiny_rel / "catalog.json").read_text("utf-8"))
    for entry in tiny_cat["entries"]:
        inst_path = sched_base / entry["instance"]["path"]
        inst = frozen.strict_loads(inst_path.read_bytes())
        cat_rules = frozen.strict_loads((sched_base / entry["rules"]["path"]).read_bytes())
        cat_ref = json.loads(
            (
                sched_base
                / "refs"
                / entry["instance"]["sha256"][7:]
                / entry["rules"]["sha256"][7:]
                / "tiny-v1.1"
                / "reference.json"
            ).read_text("utf-8")
        )
        exact = _prove_tiny_opt_under_d008(inst_path, d008_rules_path)
        lbs = evaluate_bounds(inst, d008_rules)
        lb_val = max(
            (int(v["ticks"]) for v in lbs.values() if v.get("status") == "ok" and v.get("ticks") is not None),
            default=0,
        )
        cases.append(
            {
                "cohort": "tiny-v1.1",
                "name": entry["name"],
                "instance": inst,
                "n_jobs": len(inst["jobs"]),
                "n_ops": sum(len(j["route"]) for j in inst["jobs"]),
                "opt_d008": exact["opt"],
                "catalog_rules_id": cat_rules["id"],
                "catalog_opt": int(cat_ref["optimal"]["objective"]),
                "lb_d008": lb_val,
                "lb_detail": {k: v.get("ticks") for k, v in lbs.items() if v.get("status") == "ok"},
            }
        )

    # 2. 9 GeneratorSpec v1 dev/ instances with n=6 (1 per (m, L) in {3,6,10} x {1,2,5}, seed=0)
    dev_dir = sched_base / "generator" / "v1" / "dev"
    dev_cat = json.loads((dev_dir / "catalog.json").read_text("utf-8"))
    picks = [e for e in dev_cat["entries"] if e["stratum"]["n"] == 6 and e["seed"] == 0]
    picks.sort(key=lambda e: (e["stratum"]["m"], e["stratum"]["L"]))
    if len(picks) != 9:
        raise RuntimeError(f"Expected 9 n=6 seed=0 dev instances, found {len(picks)}")

    for entry in picks:
        inst = frozen.strict_loads((dev_dir / entry["path"]).read_bytes())
        lbs = evaluate_bounds(inst, d008_rules)
        lb_val = max(
            (int(v["ticks"]) for v in lbs.values() if v.get("status") == "ok" and v.get("ticks") is not None),
            default=0,
        )
        cases.append(
            {
                "cohort": "v1-dev-n6",
                "name": f"{entry['stratum_key']}_s0",
                "stratum": entry["stratum"],
                "instance": inst,
                "n_jobs": len(inst["jobs"]),
                "n_ops": sum(len(j["route"]) for j in inst["jobs"]),
                "opt_d008": None,
                "catalog_rules_id": None,
                "catalog_opt": None,
                "lb_d008": lb_val,
                "lb_detail": {k: v.get("ticks") for k, v in lbs.items() if v.get("status") == "ok"},
            }
        )
    return cases


def _check_clean_host_state(batch_run_ids: set[str]) -> dict[str, Any]:
    client = DockerClient()
    containers = client._request(
        "GET",
        "/containers/json",
        params={"all": "true", "filters": json.dumps({"label": ["sapper_lab.managed=true"]})},
    )
    ours = [c for c in containers if ((c.get("Labels") or {}).get("sapper_lab.run") in batch_run_ids)]
    return {
        "remaining_batch_containers": len(ours),
        "remaining_all_managed_containers": len(containers),
    }


def run_comparison(
    *,
    wall_seconds: int = WALL_SECONDS,
    max_workers: int = MAX_WORKERS,
    keep_temp: bool = False,
    l0: Path | None = None,
) -> dict[str, Any]:
    image_id = ensure_solver_image(DEFAULT_SOLVER_IMAGE)
    d008_rules_path = REPO_ROOT / "spec" / "schema-v3" / "examples" / "cases" / "appendix-a-units" / "rules.json"
    d008_rules = frozen.strict_loads(d008_rules_path.read_bytes())
    cases = _load_cases(d008_rules, d008_rules_path)

    if l0 is None:
        l0_root = Path(tempfile.mkdtemp(prefix="sapper-m1-6-l0-"))
    else:
        l0_root = l0.resolve()
        if any((parent / ".git").exists() for parent in l0_root.parents):
            raise ValueError("use a new directory outside a git checkout for the retained ledger")
        l0_root.mkdir(mode=0o700, exist_ok=False)
        keep_temp = True
    os.chmod(l0_root, 0o700)

    t_start = time.monotonic()
    batch_run_ids: set[str] = set()
    runner_errors: list[dict[str, Any]] = []

    try:
        submitter = Runner(l0_root, backend=DockerBackend())
        pkg_digest = submitter.ledger.put(
            frozen.jcs({"schema": "lab/package-ref@0", "name": "m1-6-baseline-comparison"})
        )

        # Register all 15 instances with the unified D-008 rule.
        rules_digest = ""
        for c in cases:
            iid, rid = submitter.register(c["instance"], d008_rules)
            c["instance_digest"] = iid
            rules_digest = rid

        # Seal bundles and submit 1 runspec@4 per solver (15 instances x 2 seeds = 30 runs each).
        scheduled_runs: list[dict[str, Any]] = []
        bundle_digests: dict[str, str] = {}
        by_inst = {c["instance_digest"]: c for c in cases}

        for sspec in SOLVER_SPECS:
            bundle_map = {rel: (REPO_ROOT / rel).read_bytes() for rel in sspec["bundle_files"]}
            b_digest = submitter.bundle(bundle_map)
            bundle_digests[sspec["solver_id"]] = b_digest

            runspec = {
                "schema": "lab/runspec@4",
                "idempotency_key": f"m1-6:comparison:{sspec['solver_id']}:w{wall_seconds}",
                "package": pkg_digest,
                "rules": rules_digest,
                "instances": [c["instance_digest"] for c in cases],
                "artifact": {
                    "bundle": b_digest,
                    "entry": list(sspec["entry"]),
                    "resources": [],
                },
                "params": dict(sspec["params"]),
                "seeds": list(SEEDS),
                "design": "cross",
                "protocol": {
                    "mode": "anytime",
                    "selection": "best_valid_before_deadline",
                    "max_candidates": 256,
                    "min_interval_ms": 0,
                    "max_candidate_bytes": 4 * 1024 * 1024,
                    "max_total_candidate_bytes": 64 * 1024 * 1024,
                    "max_rejections": 256,
                    "close_tolerance_ms": CLOSE_TOLERANCE_MS,
                },
                "budget": {
                    "scope": "per_child_run",
                    "cpu_seconds": max(CPU_SECONDS, wall_seconds * 2),
                    "wall_seconds": wall_seconds,
                    "total_wall_seconds": max(TOTAL_WALL_SECONDS, wall_seconds + 15),
                    "mem_mib": MEM_MIB,
                    "threads": 1,
                    "counted_phases": ["load", "solve"],
                },
            }
            admission = submitter.submit(runspec)
            if admission["errors"]:
                raise RuntimeError(f"submit failed for {sspec['solver_id']}: {admission['errors']}")
            for inst_d in runspec["instances"]:
                for seed in SEEDS:
                    rid_child = frozen.child_run_id(runspec, inst_d, seed)
                    batch_run_ids.add(rid_child)
                    scheduled_runs.append(
                        {
                            "solver_id": sspec["solver_id"],
                            "run_id": rid_child,
                            "seed": seed,
                            "case": by_inst[inst_d],
                        }
                    )

        # Interleave runs across solvers so solvers experience identical host conditions.
        interleaved: list[dict[str, Any]] = []
        n_per_solver = len(cases) * len(SEEDS)
        for idx_i in range(n_per_solver):
            for idx_s in range(len(SOLVER_SPECS)):
                interleaved.append(scheduled_runs[idx_s * n_per_solver + idx_i])

        stagger_lock = threading.Lock()
        last_launch_mono = [0.0]

        def _exec_one(item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
            with stagger_lock:
                now_m = time.monotonic()
                wait_s = LAUNCH_STAGGER_S - (now_m - last_launch_mono[0])
                if last_launch_mono[0] > 0 and wait_s > 0:
                    time.sleep(wait_s)
                last_launch_mono[0] = time.monotonic()
            worker_runner = Runner(l0_root, backend=DockerBackend())
            outcome = worker_runner.run(item["run_id"], attempt=1)
            return item["run_id"], outcome

        execute = _exec_one
        if l0 is not None:
            from lab.compare.dispatch import retained_schedule
            interleaved, execute = retained_schedule(l0_root, interleaved, wall_seconds)
        t_runner_start = time.monotonic()
        outcomes_by_run: dict[str, dict[str, Any]] = {}
        done_count = 0
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futs = {pool.submit(execute, item): item for item in interleaved}
            for fut in as_completed(futs):
                item = futs[fut]
                done_count += 1
                try:
                    rid_child, out = fut.result()
                    outcomes_by_run[rid_child] = out
                    if done_count % 15 == 0 or done_count == len(interleaved):
                        print(
                            f"[m1-6] progress {done_count}/{len(interleaved)} "
                            f"({item['solver_id']} {item['case']['name']} s{item['seed']}: {out.get('state')})",
                            flush=True,
                        )
                except Exception as exc:
                    runner_errors.append(
                        {
                            "solver_id": item["solver_id"],
                            "run_id": item["run_id"],
                            "case": item["case"]["name"],
                            "seed": item["seed"],
                            "error": str(exc),
                        }
                    )
        runner_wall_s = time.monotonic() - t_runner_start

        # Judge every accepted receipt and select via frozen Referee production entrypoints.
        referee = Referee(l0_root)
        ledger = referee.ledger
        manifests_by_run = {(m["run_id"], m["attempt"]): m for m in ledger.records("manifests")}
        closes_by_run = {(c["run_id"], c["attempt"]): c for c in ledger.records("attempt-close")}
        receipts_by_run: dict[tuple[str, int], list[dict[str, Any]]] = {}
        for r in ledger.records("receipts"):
            receipts_by_run.setdefault((r["run_id"], r["attempt"]), []).append(r)

        run_rows: list[dict[str, Any]] = []
        total_verdicts = 0
        total_valid = 0
        total_claim_mismatch = 0

        for item in scheduled_runs:
            rid_child = item["run_id"]
            case = item["case"]
            seed = item["seed"]
            key = (rid_child, 1)
            outcome = outcomes_by_run.get(rid_child) or {}
            manifest = manifests_by_run.get(key)
            close = closes_by_run.get(key)
            receipts = sorted(receipts_by_run.get(key, []), key=lambda x: x["seq"])
            accepted = [r for r in receipts if r["status"] == "accepted"]

            verdicts_for_run: list[dict[str, Any]] = []
            for r in accepted:
                v = referee.judge_capture(rid_child, 1, r["capture_id"])
                pub_st = referee.publish_verdict(v)
                if pub_st not in (["new", "new"], ["existing", "existing"]):
                    raise RuntimeError(f"unexpected publish_verdict status: {pub_st}")
                verdicts_for_run.append(v)

            n_valid = sum(1 for v in verdicts_for_run if v["status"] == "valid")
            n_mismatch = sum(
                1 for v in verdicts_for_run if v["status"] == "valid" and not v["objective_matches_claim"]
            )
            total_verdicts += len(verdicts_for_run)
            total_valid += n_valid
            total_claim_mismatch += n_mismatch

            selection = None
            if close is not None:
                selection, _ = referee.select_attempt(rid_child, 1)

            selected_obj: int | None = None
            if selection is not None and selection.get("selected_seq") is not None:
                sel_v = next(
                    (v for v in verdicts_for_run if v["candidate_seq"] == selection["selected_seq"]),
                    None,
                )
                if sel_v is not None:
                    selected_obj = int(sel_v["objective"])

            ref_val = case["opt_d008"] if case["opt_d008"] is not None else case["lb_d008"]
            gap = (selected_obj - ref_val) if (selected_obj is not None and ref_val is not None) else None
            usage = outcome.get("usage") or {}
            f_minus_d = (close["confirmed_ms"] - close["deadline_ms"]) if close is not None else None

            run_rows.append(
                {
                    "solver_id": item["solver_id"],
                    "cohort": case["cohort"],
                    "name": case["name"],
                    "n_jobs": case["n_jobs"],
                    "n_ops": case["n_ops"],
                    "seed": seed,
                    "run_id": rid_child,
                    "instance_digest": case["instance_digest"],
                    "opt_d008": case["opt_d008"],
                    "catalog_opt": case["catalog_opt"],
                    "catalog_rules_id": case["catalog_rules_id"],
                    "lb_d008": case["lb_d008"],
                    "lb_detail": case["lb_detail"],
                    "outcome_state": outcome.get("state"),
                    "outcome_reason": outcome.get("reason"),
                    "outcome_detail": outcome.get("detail"),
                    "close_kind": close["kind"] if close else None,
                    "within_tolerance": close["within_tolerance"] if close else None,
                    "f_minus_d_ms": f_minus_d,
                    "wall_seconds": round(float(usage.get("wall_seconds") or 0.0), 4),
                    "cpu_seconds": round(float(usage.get("cpu_seconds") or 0.0), 4),
                    "receipts_accepted": len(accepted),
                    "verdicts_valid": n_valid,
                    "verdicts_claim_mismatch": n_mismatch,
                    "selection_outcome": selection["outcome"] if selection else None,
                    "selected_seq": selection["selected_seq"] if selection else None,
                    "selected_objective": selected_obj,
                    "gap_to_ref": gap,
                    "sealed_ms": manifest["sealed_ms"] if manifest else None,
                    "deadline_ms": manifest["deadline_ms"] if manifest else None,
                }
            )

        infra_failures = [r for r in run_rows if r["outcome_state"] == "infra_failure"]
        summary = {
            "image": DEFAULT_SOLVER_IMAGE,
            "image_id": image_id,
            "rules_id": d008_rules["id"],
            "rules_digest": rules_digest,
            "rules_transport_time": d008_rules["transport_time"],
            "rules_virtual_unload": d008_rules["batch"]["virtual"]["unload"],
            "wall_budget_seconds": wall_seconds,
            "close_tolerance_ms": CLOSE_TOLERANCE_MS,
            "max_workers": max_workers,
            "launch_stagger_s": LAUNCH_STAGGER_S if l0 is None else None,
            "seeds": list(SEEDS),
            "bundle_digests": bundle_digests,
            "total_runs": len(run_rows),
            "completed_or_timeout_runs": len(run_rows) - len(infra_failures),
            "infra_failure_count": len(infra_failures),
            "runner_exceptions": runner_errors,
            "total_verdicts_judged": total_verdicts,
            "total_verdicts_valid": total_valid,
            "total_verdicts_claim_mismatch": total_claim_mismatch,
            "all_verdicts_valid": (total_verdicts > 0 and total_valid == total_verdicts and total_claim_mismatch == 0),
            "runner_batch_wall_s": round(runner_wall_s, 3),
            "total_wall_s": round(time.monotonic() - t_start, 3),
        }
    finally:
        plain_rmtree_ok = True
        temp_deleted = False
        if not keep_temp:
            try:
                shutil.rmtree(l0_root)
            except PermissionError:
                plain_rmtree_ok = False
                for dp, _, fns in os.walk(l0_root):
                    try:
                        os.chmod(dp, 0o700)
                    except OSError:
                        pass
                    for fn in fns:
                        try:
                            os.chmod(os.path.join(dp, fn), 0o600)
                        except OSError:
                            pass
                shutil.rmtree(l0_root)
            temp_deleted = not l0_root.exists()

    cleanup = _check_clean_host_state(batch_run_ids)
    cleanup["plain_rmtree_l0_succeeded"] = plain_rmtree_ok
    cleanup["temp_l0_deleted"] = temp_deleted

    return {
        "schema": "sapper-lab/m1-6-comparison@1",
        "summary": summary,
        "cleanup": cleanup,
        "runs": run_rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="M1-6 Docker comparison: BGA vs RKGA vs LRPT")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).resolve().parent / "results_m1_6.json",
        help="Output path for sanitized JSON comparison results.",
    )
    parser.add_argument("--wall-seconds", type=int, default=WALL_SECONDS)
    parser.add_argument("--max-workers", type=int, default=MAX_WORKERS)
    parser.add_argument("--keep-temp", action="store_true")
    parser.add_argument("--l0", type=Path, help="Retain the D-009 pilot at a NEW private directory outside this checkout")
    args = parser.parse_args()

    res = run_comparison(
        wall_seconds=args.wall_seconds,
        max_workers=args.max_workers,
        keep_temp=args.keep_temp,
        l0=args.l0,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(res["summary"], indent=2, ensure_ascii=False))
    print("CLEANUP:", json.dumps(res["cleanup"], indent=2, ensure_ascii=False))

    ok = (
        res["summary"]["infra_failure_count"] == 0
        and not res["summary"]["runner_exceptions"]
        and res["summary"]["all_verdicts_valid"]
        and res["cleanup"]["remaining_batch_containers"] == 0
        and (res["cleanup"]["temp_l0_deleted"] or args.l0 is not None or args.keep_temp)
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
