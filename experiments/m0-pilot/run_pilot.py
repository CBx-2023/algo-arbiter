#!/usr/bin/env python3
"""WP15 M0 small-batch pilot through the full production chain.

Exercises:
  Runner (WP8) + DockerBackend (WP8b) + Sandbox (WP2/WP2b)
  + Referee production entrypoints (WP9: judge_capture / publish_verdict / select_attempt)
  + Sapper fact-graph projection (WP10: lab.notes.publish_notes)

Strictly uses `lab/` as an unmodified external consumer; keeps L0 and temporary
sapper graph outside the git repo (mode 0700) and cleans them up on exit.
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

from lab.notes import load_sapper, publish_notes  # noqa: E402
from lab.referee import Referee  # noqa: E402
from lab.runner import Runner  # noqa: E402
from lab.runner.docker_backend import DockerBackend  # noqa: E402
from lab.runner.intake import frozen  # noqa: E402
from lab.sandbox import DEFAULT_SOLVER_IMAGE, DockerClient, ensure_solver_image  # noqa: E402
from packages.scheduling.bounds import evaluate as evaluate_bounds  # noqa: E402

SEEDS = [101, 202]
CLOSE_TOLERANCE_MS = 150
MAX_WORKERS = 4
LAUNCH_STAGGER_S = 0.25  # >= 250 ms stagger between starts (requirement: >= 50 ms)
WP11_PICKS = [
    ("n6_m3_L1", 0),
    ("n6_m6_L2", 0),
    ("n6_m10_L5", 0),
]
BGA_BUNDLE_FILES = (
    "solvers/bga/__init__.py",
    "solvers/bga/__main__.py",
    "solvers/bga/model.py",
    "solvers/bga/decoder.py",
    "solvers/bga/bga.py",
    "solvers/bga/cli.py",
)


def _load_pilot_cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    sched_base = REPO_ROOT / "packages" / "scheduling"
    tiny_rel = sched_base / "releases" / "tiny-v1.1"
    tiny_cat = json.loads((tiny_rel / "catalog.json").read_text("utf-8"))

    for entry in tiny_cat["entries"]:
        inst = frozen.strict_loads((sched_base / entry["instance"]["path"]).read_bytes())
        rules = frozen.strict_loads((sched_base / entry["rules"]["path"]).read_bytes())
        ref_path = (
            sched_base
            / "refs"
            / entry["instance"]["sha256"][7:]
            / entry["rules"]["sha256"][7:]
            / "tiny-v1.1"
            / "reference.json"
        )
        ref = json.loads(ref_path.read_text("utf-8"))
        cases.append(
            {
                "cohort": "tiny-v1.1",
                "name": entry["name"],
                "instance": inst,
                "rules": rules,
                "rules_id": rules["id"],
                "wall_seconds": 3,
                "total_wall_seconds": 6,
                "cpu_seconds": 10,
                "mem_mib": 256,
                "opt": int(ref["optimal"]["objective"]),
                "lb": None,
            }
        )

    gen_base = sched_base / "generator" / "sample_54"
    gen_cat = json.loads((gen_base / "catalog.json").read_text("utf-8"))
    wp11_rules = frozen.strict_loads((sched_base / "rules" / "by-unit-v1.json").read_bytes())
    for stratum_key, seed_id in WP11_PICKS:
        entry = next(
            e for e in gen_cat["entries"] if e["stratum_key"] == stratum_key and e["seed"] == seed_id
        )
        inst = frozen.strict_loads((gen_base / entry["path"]).read_bytes())
        lbs = evaluate_bounds(inst, wp11_rules)
        lb_val = max(
            (b["ticks"] for b in lbs.values() if b.get("status") == "ok" and b.get("ticks") is not None),
            default=0,
        )
        cases.append(
            {
                "cohort": "wp11-n6",
                "name": f"{stratum_key}_s{seed_id}",
                "instance": inst,
                "rules": wp11_rules,
                "rules_id": wp11_rules["id"],
                "wall_seconds": 10,
                "total_wall_seconds": 15,
                "cpu_seconds": 20,
                "mem_mib": 512,
                "opt": None,
                "lb": int(lb_val),
                "lb_detail": {k: v.get("ticks") for k, v in lbs.items() if v.get("status") == "ok"},
            }
        )
    return cases


def _run_host_bga_cli(
    inst: dict[str, Any],
    rules: dict[str, Any],
    seed: int,
    *,
    wall_seconds: int,
    validators: dict[str, Any],
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="wp15-host-bga-") as td_str:
        td = Path(td_str)
        in_d, out_d, work_d = td / "in", td / "out", td / "work"
        in_d.mkdir()
        out_d.mkdir()
        work_d.mkdir()
        (in_d / "instance.json").write_bytes(frozen.jcs(inst))
        (in_d / "rules.json").write_bytes(frozen.jcs(rules))
        (in_d / "params.json").write_text(
            json.dumps(
                {
                    "params": {"pop_size": 40, "max_iter": 100, "decoder": "faithful"},
                    "seed": seed,
                    "run_id": f"host-s{seed}",
                    "wall_seconds": wall_seconds,
                }
            ),
            encoding="utf-8",
        )
        t0 = time.monotonic()
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "-S",
                "-m",
                "solvers.bga",
                "--input-dir",
                str(in_d),
                "--output-dir",
                str(out_d),
                "--work-dir",
                str(work_d),
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=wall_seconds + 60,
        )
        elapsed_s = time.monotonic() - t0
        if proc.returncode != 0:
            raise RuntimeError(f"host BGA failed rc={proc.returncode}: {proc.stderr}")

        cands = sorted((out_d / "candidates").glob("*.json"))
        objs: list[int] = []
        for cf in cands:
            v = frozen.judge(inst, rules, cf.read_bytes(), validators)
            if v["status"] != "valid" or not v["objective_matches_claim"]:
                raise RuntimeError(f"host candidate invalid: {v}")
            objs.append(int(v["objective"]))

        prog_lines = [
            json.loads(line)
            for line in (out_d / "progress.jsonl").read_text("utf-8").splitlines()
            if line.strip()
        ]
        done = prog_lines[-1] if prog_lines else {}
        return {
            "best": min(objs) if objs else None,
            "cands": len(cands),
            "wall_s": round(elapsed_s, 4),
            "stop_reason": done.get("stop_reason"),
            "iterations_completed": done.get("iterations_completed"),
            "fe": done.get("fe"),
        }


def _check_clean_host_state(pilot_run_ids: set[str]) -> dict[str, Any]:
    client = DockerClient()
    containers = client._request(
        "GET",
        "/containers/json",
        params={"all": "true", "filters": json.dumps({"label": ["sapper_lab.managed=true"]})},
    )
    pilot_containers = [
        c for c in containers if ((c.get("Labels") or {}).get("sapper_lab.run") in pilot_run_ids)
    ]
    tmp_dirs = {Path("/tmp"), Path(tempfile.gettempdir())}
    staging_left: list[str] = []
    broker_left: list[str] = []
    for base in sorted(tmp_dirs):
        if base.is_dir():
            staging_left.extend(p.name for p in sorted(base.glob("sapper-sandbox-in-*")))
            broker_left.extend(p.name for p in sorted(base.glob("sl-dk-*")))
    return {
        "remaining_pilot_containers": len(pilot_containers),
        "remaining_all_managed_containers": len(containers),
        "remaining_sandbox_staging_dirs": staging_left,
        "remaining_docker_broker_dirs": broker_left,
    }


def _rmtree_recording_readonly_bug(root: Path) -> tuple[bool, bool]:
    """Try plain shutil.rmtree first (detects DockerBackend 0o555 solver-bundle bug), then chmod u+w."""
    plain_ok = True
    try:
        shutil.rmtree(root)
    except PermissionError:
        plain_ok = False
        for dirpath, dirnames, filenames in os.walk(root):
            try:
                os.chmod(dirpath, 0o700)
            except OSError:
                pass
            for fn in filenames:
                try:
                    os.chmod(os.path.join(dirpath, fn), 0o600)
                except OSError:
                    pass
        shutil.rmtree(root, ignore_errors=False)
    return plain_ok, (not root.exists())


def run_pilot(*, keep_temp: bool = False) -> dict[str, Any]:
    image_id = ensure_solver_image(DEFAULT_SOLVER_IMAGE)
    cases = _load_pilot_cases()
    validators = frozen.load_validators(REPO_ROOT / "spec" / "schema-v3" / "schemas")

    # Create private L0 (0700) and temporary sapper graph strictly outside the git repository.
    l0_root = Path(tempfile.mkdtemp(prefix="sapper-m0-pilot-l0-"))
    os.chmod(l0_root, 0o700)
    graph_root = Path(tempfile.mkdtemp(prefix="sapper-m0-pilot-graph-"))
    os.chmod(graph_root, 0o700)

    t_pilot_start = time.monotonic()
    runner_errors: list[dict[str, Any]] = []
    pilot_run_ids: set[str] = set()
    try:
        # 1. Admit & register all instances and seal the BGA code bundle.
        submitter = Runner(l0_root, backend=DockerBackend())
        bundle_map = {rel: (REPO_ROOT / rel).read_bytes() for rel in BGA_BUNDLE_FILES}
        bundle_digest = submitter.bundle(bundle_map)
        pkg_digest = submitter.ledger.put(
            frozen.jcs({"schema": "lab/package-ref@0", "name": "wp15-m0-pilot-scheduling"})
        )

        # Group cases into parent runspec@4 cohorts by (rules_digest, wall_seconds, mem_mib, cpu_seconds).
        cohorts: dict[tuple[str, int, int, int], list[dict[str, Any]]] = {}
        for c in cases:
            iid, rid = submitter.register(c["instance"], c["rules"])
            c["instance_digest"] = iid
            c["rules_digest"] = rid
            ckey = (rid, c["wall_seconds"], c["mem_mib"], c["cpu_seconds"])
            cohorts.setdefault(ckey, []).append(c)

        scheduled_runs: list[dict[str, Any]] = []
        for idx_c, ((rules_digest, wall_s, mem_mib, cpu_s), group) in enumerate(cohorts.items()):
            tot_wall = max(c["total_wall_seconds"] for c in group)
            spec = {
                "schema": "lab/runspec@4",
                "idempotency_key": f"wp15:m0-pilot:cohort-{idx_c:02d}",
                "package": pkg_digest,
                "rules": rules_digest,
                "instances": [c["instance_digest"] for c in group],
                "artifact": {
                    "bundle": bundle_digest,
                    "entry": ["python3", "-B", "-m", "solvers.bga"],
                    "resources": [],
                },
                "params": {
                    "pop_size": 40,
                    "max_iter": 100,
                    "decoder": "faithful",
                },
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
                    "cpu_seconds": cpu_s,
                    "wall_seconds": wall_s,
                    "total_wall_seconds": tot_wall,
                    "mem_mib": mem_mib,
                    "threads": 1,
                    "counted_phases": ["load", "solve"],
                },
            }
            admission = submitter.submit(spec)
            if admission["errors"]:
                raise RuntimeError(f"submit failed for cohort {idx_c}: {admission['errors']}")
            by_inst = {c["instance_digest"]: c for c in group}
            for inst_d in spec["instances"]:
                for seed in SEEDS:
                    rid_child = frozen.child_run_id(spec, inst_d, seed)
                    pilot_run_ids.add(rid_child)
                    scheduled_runs.append(
                        {
                            "run_id": rid_child,
                            "seed": seed,
                            "case": by_inst[inst_d],
                        }
                    )

        # 2. Execute all 18 runs via Runner + DockerBackend with concurrency <= 4 and >= 250ms start stagger.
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

        t_runner_start = time.monotonic()
        outcomes_by_run: dict[str, dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            futs = {pool.submit(_exec_one, item): item for item in scheduled_runs}
            for fut in as_completed(futs):
                item = futs[fut]
                try:
                    rid_child, out = fut.result()
                    outcomes_by_run[rid_child] = out
                except Exception as exc:
                    runner_errors.append(
                        {"run_id": item["run_id"], "case": item["case"]["name"], "seed": item["seed"], "error": str(exc)}
                    )
        runner_wall_s = time.monotonic() - t_runner_start

        # 3. Referee production entrypoints: judge_capture -> publish_verdict -> select_attempt.
        referee = Referee(l0_root)
        ledger = referee.ledger

        manifests_by_run = {(m["run_id"], m["attempt"]): m for m in ledger.records("manifests")}
        closes_by_run = {(c["run_id"], c["attempt"]): c for c in ledger.records("attempt-close")}
        diags_by_run: dict[tuple[str, int], list[dict[str, Any]]] = {}
        for d in ledger.records("run-diagnostics"):
            diags_by_run.setdefault((d["run_id"], d["attempt"]), []).append(d)
        receipts_by_run: dict[tuple[str, int], list[dict[str, Any]]] = {}
        for r in ledger.records("receipts"):
            receipts_by_run.setdefault((r["run_id"], r["attempt"]), []).append(r)

        run_reports: list[dict[str, Any]] = []
        total_accepted_verdicts = 0
        total_cpu_s = 0.0

        for item in scheduled_runs:
            rid_child = item["run_id"]
            case = item["case"]
            seed = item["seed"]
            key = (rid_child, 1)
            outcome = outcomes_by_run.get(rid_child)
            manifest = manifests_by_run.get(key)
            close = closes_by_run.get(key)
            receipts = sorted(receipts_by_run.get(key, []), key=lambda x: x["seq"])
            diags = diags_by_run.get(key, [])

            status_counts: dict[str, int] = {}
            for r in receipts:
                status_counts[r["status"]] = status_counts.get(r["status"], 0) + 1

            accepted_receipts = [r for r in receipts if r["status"] == "accepted"]
            verdicts_for_run: list[dict[str, Any]] = []
            for r in accepted_receipts:
                v = referee.judge_capture(rid_child, 1, r["capture_id"])
                pub_st = referee.publish_verdict(v)
                if pub_st not in (["new", "new"], ["existing", "existing"]):
                    raise RuntimeError(f"unexpected publish_verdict status: {pub_st}")
                verdicts_for_run.append(v)
            total_accepted_verdicts += len(verdicts_for_run)

            selection = None
            selection_error = None
            if close is not None:
                try:
                    selection, _sel_status = referee.select_attempt(rid_child, 1)
                except Exception as exc:
                    selection_error = str(exc)

            selected_obj = None
            if selection is not None and selection.get("selected_seq") is not None:
                sel_v = next(
                    (v for v in verdicts_for_run if v["candidate_seq"] == selection["selected_seq"]),
                    None,
                )
                if sel_v is not None:
                    selected_obj = sel_v["objective"]

            # Host baseline comparison: same wall_seconds + unbounded (60s) if WP11 or timeout.
            host_same = _run_host_bga_cli(
                case["instance"],
                case["rules"],
                seed,
                wall_seconds=case["wall_seconds"],
                validators=validators,
            )
            host_full = (
                _run_host_bga_cli(
                    case["instance"],
                    case["rules"],
                    seed,
                    wall_seconds=60,
                    validators=validators,
                )
                if (case["cohort"] == "wp11-n6" or host_same["stop_reason"] == "deadline")
                else host_same
            )

            usage = (outcome or {}).get("usage") or {}
            cpu_used = float(usage.get("cpu_seconds") or 0.0)
            total_cpu_s += cpu_used

            f_minus_d = (close["confirmed_ms"] - close["deadline_ms"]) if close is not None else None
            f_minus_q = (close["confirmed_ms"] - close["requested_ms"]) if close is not None else None

            ref_val = case["opt"] if case["opt"] is not None else case["lb"]
            gap_to_ref = (selected_obj - ref_val) if (selected_obj is not None and ref_val is not None) else None

            run_reports.append(
                {
                    "cohort": case["cohort"],
                    "name": case["name"],
                    "seed": seed,
                    "run_id": rid_child,
                    "rules_id": case["rules_id"],
                    "wall_budget_s": case["wall_seconds"],
                    "opt": case["opt"],
                    "lb": case["lb"],
                    "sealed_ms": manifest["sealed_ms"] if manifest else None,
                    "deadline_ms": manifest["deadline_ms"] if manifest else None,
                    "outcome_state": (outcome or {}).get("state"),
                    "outcome_reason": (outcome or {}).get("reason"),
                    "outcome_detail": (outcome or {}).get("detail"),
                    "cpu_seconds": round(cpu_used, 4),
                    "wall_seconds": round(float(usage.get("wall_seconds") or 0.0), 4),
                    "memory_peak_bytes": usage.get("memory_peak_bytes"),
                    "close_kind": close["kind"] if close else None,
                    "f_minus_d_ms": f_minus_d,
                    "f_minus_q_ms": f_minus_q,
                    "within_tolerance": close["within_tolerance"] if close else None,
                    "receipts_total": len(receipts),
                    "receipts_accepted": status_counts.get("accepted", 0),
                    "receipts_duplicate": status_counts.get("duplicate", 0),
                    "receipts_rejected": sum(
                        cnt for st, cnt in status_counts.items() if st not in ("accepted", "duplicate")
                    ),
                    "receipts_status_breakdown": status_counts,
                    "diagnostics_count": len(diags),
                    "verdicts_published": len(verdicts_for_run),
                    "verdicts_valid": sum(1 for v in verdicts_for_run if v["status"] == "valid"),
                    "verdicts_claim_mismatch": sum(
                        1 for v in verdicts_for_run if v["status"] == "valid" and not v["objective_matches_claim"]
                    ),
                    "selection_outcome": selection["outcome"] if selection else None,
                    "selected_seq": selection["selected_seq"] if selection else None,
                    "selected_objective": selected_obj,
                    "selection_error": selection_error,
                    "gap_to_ref": gap_to_ref,
                    "host_same_wall": host_same,
                    "host_full_100iter": host_full,
                    "delta_runner_vs_host_same": (
                        (selected_obj - host_same["best"])
                        if (selected_obj is not None and host_same["best"] is not None)
                        else None
                    ),
                    "delta_runner_vs_host_full": (
                        (selected_obj - host_full["best"])
                        if (selected_obj is not None and host_full["best"] is not None)
                        else None
                    ),
                }
            )

        # 4. Project verdict notes into a fresh temporary sapper fact graph and check idempotency.
        sap = load_sapper()
        sap.Store(graph_root).init("m0-pilot", "WP15 M0 small-batch pilot")
        written1, present1 = publish_notes(ledger, l0_root, graph_root, sap)
        written2, present2 = publish_notes(ledger, l0_root, graph_root, sap)
        graph_notes = [f for f in sap.Store(graph_root).list_facts() if f.get("kind") == "note"]
        identity_only_ok = all(
            set((f.get("data") or {}).keys())
            == {"lab.note_key", "lab.run_id", "lab.attempt", "lab.seq", "lab.verdict"}
            for f in graph_notes
        )

        # Compute actual minimum deadline stagger among all runs that overlapped in time.
        intervals = [
            (r["sealed_ms"], r["deadline_ms"], r["name"], r["seed"])
            for r in run_reports
            if r["sealed_ms"] is not None and r["deadline_ms"] is not None
        ]
        min_overlap_deadline_gap_ms = None
        for i in range(len(intervals)):
            s1, d1, _, _ = intervals[i]
            for j in range(i + 1, len(intervals)):
                s2, d2, _, _ = intervals[j]
                if max(s1, s2) < min(d1, d2):
                    gap = abs(d1 - d2)
                    if min_overlap_deadline_gap_ms is None or gap < min_overlap_deadline_gap_ms:
                        min_overlap_deadline_gap_ms = gap

        total_wall_s = time.monotonic() - t_pilot_start
        infra_failures = [r for r in run_reports if r["outcome_state"] == "infra_failure"]
        summary = {
            "image": DEFAULT_SOLVER_IMAGE,
            "image_id": image_id,
            "max_workers": MAX_WORKERS,
            "close_tolerance_ms": CLOSE_TOLERANCE_MS,
            "launch_stagger_s": LAUNCH_STAGGER_S,
            "min_overlap_deadline_gap_ms": min_overlap_deadline_gap_ms,
            "total_attempts": len(run_reports),
            "attempt_success_count": len(run_reports) - len(infra_failures),
            "attempt_success_rate": round((len(run_reports) - len(infra_failures)) / max(1, len(run_reports)), 4),
            "infra_failure_count": len(infra_failures),
            "infra_failure_reasons": [
                {"run_id": r["run_id"], "name": r["name"], "seed": r["seed"], "detail": r["outcome_detail"]}
                for r in infra_failures
            ],
            "runner_exceptions": runner_errors,
            "runner_batch_wall_s": round(runner_wall_s, 3),
            "total_pilot_wall_s": round(total_wall_s, 3),
            "total_container_cpu_s": round(total_cpu_s, 4),
            "notes_projection": {
                "first_pass_written": written1,
                "first_pass_present": present1,
                "second_pass_written": written2,
                "second_pass_present": present2,
                "graph_notes_count": len(graph_notes),
                "accepted_verdicts_count": total_accepted_verdicts,
                "notes_equal_accepted_verdicts": len(graph_notes) == total_accepted_verdicts,
                "identity_only_verified": identity_only_ok,
            },
        }
    finally:
        plain_rmtree_l0_ok = None
        temp_l0_deleted = False
        temp_graph_deleted = False
        if not keep_temp:
            plain_rmtree_l0_ok, temp_l0_deleted = _rmtree_recording_readonly_bug(l0_root)
            shutil.rmtree(graph_root, ignore_errors=True)
            temp_graph_deleted = not graph_root.exists()

    cleanup = _check_clean_host_state(pilot_run_ids)
    cleanup["plain_rmtree_l0_succeeded_without_chmod"] = plain_rmtree_l0_ok
    cleanup["temp_l0_deleted"] = temp_l0_deleted
    cleanup["temp_graph_deleted"] = temp_graph_deleted

    return {
        "summary": summary,
        "cleanup": cleanup,
        "runs": run_reports,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="WP15 M0 small-batch production pilot")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).resolve().parent / "results.json",
        help="Path to write sanitized JSON results",
    )
    parser.add_argument("--keep-temp", action="store_true", help="Keep temporary L0 and graph dirs")
    args = parser.parse_args()

    result = run_pilot(keep_temp=args.keep_temp)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(result["summary"], indent=2, ensure_ascii=False))
    print("CLEANUP:", json.dumps(result["cleanup"], indent=2, ensure_ascii=False))

    clean = result["cleanup"]
    notes = result["summary"]["notes_projection"]
    ok = (
        clean["remaining_pilot_containers"] == 0
        and not clean["remaining_sandbox_staging_dirs"]
        and clean["temp_l0_deleted"]
        and clean["temp_graph_deleted"]
        and notes["notes_equal_accepted_verdicts"]
        and notes["identity_only_verified"]
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
