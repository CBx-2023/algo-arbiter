#!/usr/bin/env python3
"""M1-11 Runner + DockerBackend driver for the preregistered external-diagnostic batch.

Strictly executes `docs/design/M1-replication-plan.md` (including pre-run Amendment 1):
  - Rules: D-008 (`spec/schema-v3/examples/cases/appendix-a-units/rules.json`)
  - Solver: BGA paper-faithful (`pop_size=40`, `max_iter=100`, `decoder="faithful"`)
  - Safety wall budget: 180 s (Amendment 1; anti-hang cap, not truncation)
  - Concurrency & spacing: fixed C4, `close_tolerance_ms=150`, 100 ms deadline spacing (D-009)
  - Algorithm seeds: [1001, 1002, 1003]
  - Diagnosis 1 (Table 6): 27 configs x 2 dev instances (seed 0, 1) x 3 seeds = 162 runs
  - Diagnosis 2 (Table 8): 9 configs (n in {6,10,15}, m=6, L in {1,2,5}, seed 0)
    x 3 CRN batch capacities {6, 12, 24} x 3 seeds = 81 runs
  - Total: 243 distinct Runner child runs retained in a private 0700 external L0.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import copy
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import threading
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lab.compare.dispatch import SPACING_MS  # noqa: E402
from lab.referee import Referee  # noqa: E402
from lab.runner import Runner  # noqa: E402
from lab.runner.docker_backend import DockerBackend  # noqa: E402
from lab.runner.intake import frozen  # noqa: E402
from lab.sandbox import DEFAULT_SOLVER_IMAGE, DockerClient, ensure_solver_image  # noqa: E402
from packages.scheduling.generator.spec import DING_27_CONFIGS, InstanceConfig  # noqa: E402
from packages.scheduling.generator.spec_v1 import GeneratorSpecV1  # noqa: E402
from packages.scheduling.generator.v1_partitions import generate_instance_v1  # noqa: E402

ALGO_SEEDS = (1001, 1002, 1003)
D1_INSTANCE_SEEDS = (0, 1)
D2_INSTANCE_SEED = 0
D2_CAPACITIES = (6, 12, 24)
D2_CONFIGS = tuple(
    InstanceConfig(n=n, m=6, L=L)
    for n in (6, 10, 15)
    for L in (1, 2, 5)
)

WALL_SECONDS = 180        # Amendment 1 (anti-hang safety cap)
CPU_SECONDS = 240
TOTAL_WALL_SECONDS = 210
MEM_MIB = 512
CLOSE_TOLERANCE_MS = 150  # D-009
MAX_WORKERS = 4           # Fixed C4 per D-009 and Amendment 1
ORDER_SEED = 20261126

BGA_BUNDLE_FILES = (
    "solvers/bga/__init__.py",
    "solvers/bga/__main__.py",
    "solvers/bga/model.py",
    "solvers/bga/decoder.py",
    "solvers/bga/bga.py",
    "solvers/bga/cli.py",
)
BGA_ENTRY = ["python3", "-B", "-m", "solvers.bga"]
BGA_PARAMS = {"pop_size": 40, "max_iter": 100, "decoder": "faithful"}

DEV_DIR = REPO_ROOT / "packages/scheduling/generator/v1/dev"
D008_RULES_PATH = REPO_ROOT / "spec/schema-v3/examples/cases/appendix-a-units/rules.json"
DEFAULT_IDENTITY_PATH = Path(__file__).resolve().parent / "identity.json"


def _sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def load_d1_cases() -> list[dict[str, Any]]:
    """Load the 54 pinned dev instances (27 configs x seed 0, 1) and verify catalog SHA-256."""
    cat = json.loads((DEV_DIR / "catalog.json").read_bytes())
    by_key = {(e["stratum_key"], int(e["seed"])): e for e in cat["entries"]}
    cases: list[dict[str, Any]] = []
    for cfg in DING_27_CONFIGS:
        for iseed in D1_INSTANCE_SEEDS:
            entry = by_key[(cfg.key, iseed)]
            raw = (DEV_DIR / entry["path"]).read_bytes()
            dig = _sha256_bytes(raw)
            if dig != entry["instance_digest"]:
                raise RuntimeError(f"dev catalog digest mismatch for {cfg.key} s{iseed}")
            inst = frozen.strict_loads(raw)
            cases.append({
                "cohort": "diag1",
                "name": f"{cfg.key}_s{iseed}",
                "config": f"{cfg.n}x{cfg.m}x{cfg.L}",
                "stratum_key": cfg.key,
                "n": cfg.n,
                "m": cfg.m,
                "L": cfg.L,
                "instance_seed": iseed,
                "batch_capacity": 12,
                "instance_digest": dig,
                "instance": inst,
            })
    if len(cases) != 54:
        raise RuntimeError(f"expected 54 D1 instances, got {len(cases)}")
    return cases


def build_d2_crn_cases() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Generate the 27 CRN capacity variants (9 configs x c in {6,12,24}, seed=0) and verify byte identity."""
    spec_dict = json.loads((DEV_DIR / "generator_spec.json").read_bytes())
    cat = json.loads((DEV_DIR / "catalog.json").read_bytes())
    by_key = {(e["stratum_key"], int(e["seed"])): e for e in cat["entries"]}

    specs_by_cap: dict[int, GeneratorSpecV1] = {}
    for cap in D2_CAPACITIES:
        d = copy.deepcopy(spec_dict)
        d["topology"]["batch_capacity"] = cap
        specs_by_cap[cap] = GeneratorSpecV1.from_dict(d)

    cases: list[dict[str, Any]] = []
    verified_configs = 0
    for cfg in D2_CONFIGS:
        generated = {
            cap: generate_instance_v1(specs_by_cap[cap], cfg, D2_INSTANCE_SEED, namespace="dev")
            for cap in D2_CAPACITIES
        }
        # 1. Verify c=12 matches dev/ catalog seed=0 byte-for-byte.
        dev_entry = by_key[(cfg.key, D2_INSTANCE_SEED)]
        if generated[12].digest != dev_entry["instance_digest"]:
            raise RuntimeError(f"CRN c=12 digest differs from dev catalog on {cfg.key}")

        # 2. Verify raw JCS JSON bytes differ ONLY in the single batch machine capacity field.
        raw12 = generated[12].raw_bytes
        for cap in (6, 24):
            raw_c = generated[cap].raw_bytes
            if raw_c == raw12:
                raise RuntimeError(f"CRN c={cap} unexpectedly identical to c=12 on {cfg.key}")
            token_c = f'"capacity":{cap},'.encode("ascii")
            token_12 = b'"capacity":12,'
            if raw_c.count(token_c) != 1 or raw_c.replace(token_c, token_12) != raw12:
                raise RuntimeError(f"CRN byte-identity check failed for {cfg.key} c={cap}")
            # Double check structural equality with batch capacity masked.
            m_c = copy.deepcopy(generated[cap].instance)
            m_12 = copy.deepcopy(generated[12].instance)
            for m in m_c["machines"]:
                if m["kind"] == "batch":
                    assert m["capacity"] == cap
                    m["capacity"] = None
            for m in m_12["machines"]:
                if m["kind"] == "batch":
                    assert m["capacity"] == 12
                    m["capacity"] = None
            if frozen.jcs(m_c) != frozen.jcs(m_12):
                raise RuntimeError(f"CRN structural check failed for {cfg.key} c={cap}")
        verified_configs += 1

        for cap in D2_CAPACITIES:
            g = generated[cap]
            cases.append({
                "cohort": "diag2",
                "name": f"{cfg.key}_s{D2_INSTANCE_SEED}_c{cap}",
                "config": f"{cfg.n}x{cfg.m}x{cfg.L}",
                "stratum_key": cfg.key,
                "n": cfg.n,
                "m": cfg.m,
                "L": cfg.L,
                "instance_seed": D2_INSTANCE_SEED,
                "batch_capacity": cap,
                "instance_digest": g.digest,
                "instance": g.instance,
            })
    if len(cases) != 27 or verified_configs != 9:
        raise RuntimeError(f"expected 27 D2 CRN instances (9 configs), got {len(cases)}")
    crn_check = {
        "verified_configs": verified_configs,
        "capacities": list(D2_CAPACITIES),
        "instance_seed": D2_INSTANCE_SEED,
        "c12_matches_dev_catalog": True,
        "raw_jcs_byte_identical_except_batch_capacity": True,
    }
    return cases, crn_check


def _make_runspec(
    *,
    idempotency_key: str,
    pkg_digest: str,
    rules_digest: str,
    bundle_digest: str,
    instance_digests: list[str],
) -> dict[str, Any]:
    return {
        "schema": "lab/runspec@4",
        "idempotency_key": idempotency_key,
        "package": pkg_digest,
        "rules": rules_digest,
        "instances": instance_digests,
        "artifact": {
            "bundle": bundle_digest,
            "entry": list(BGA_ENTRY),
            "resources": [],
        },
        "params": dict(BGA_PARAMS),
        "seeds": list(ALGO_SEEDS),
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
            "cpu_seconds": CPU_SECONDS,
            "wall_seconds": WALL_SECONDS,
            "total_wall_seconds": TOTAL_WALL_SECONDS,
            "mem_mib": MEM_MIB,
            "threads": 1,
            "counted_phases": ["load", "solve"],
        },
    }


def _d009_schedule(l0_root: Path, items: list[dict[str, Any]], wall_seconds: int):
    """D-009 matched block dispatch with 100 ms deadline spacing (mirrors lab.compare.dispatch)."""
    blocks: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        c = item["case"]
        if c["cohort"] == "diag2":
            # Keep CRN capacity triples (c=6, 12, 24) together per (config, algo_seed).
            bkey = ("diag2", c["stratum_key"], c["instance_seed"], item["seed"])
        else:
            bkey = ("diag1", c["stratum_key"], c["instance_seed"], item["seed"])
        blocks[bkey].append(item)

    rng = random.Random(ORDER_SEED)
    groups = [blocks[k] for k in sorted(blocks)]
    rng.shuffle(groups)
    order: list[dict[str, Any]] = []
    for grp in groups:
        rng.shuffle(grp)
        order.extend(grp)

    gate = threading.Lock()
    last_deadline = 0
    local = threading.local()

    class ScheduledRunner(Runner):
        def _publish(self, records):
            nonlocal last_deadline
            result = super()._publish(records)
            for stream, record, _ in records:
                if stream == "attempt-plans":
                    local.start = record["start_ms"]
                    local.origin = record["monotonic_ns"]
                elif stream == "attempt-inputs-ready":
                    local.load = record["ready_ms"] - local.start
                elif stream == "manifests":
                    last_deadline = record["deadline_ms"]
                    local.locked = False
                    gate.release()
            return result

        def _at(self, stage):
            if stage == "before_manifest_seal":
                gate.acquire()
                local.locked = True
                now_ms = local.start + (time.monotonic_ns() - local.origin) // 1_000_000
                delay = last_deadline + SPACING_MS - (now_ms + wall_seconds * 1000 - local.load)
                if delay > 0:
                    time.sleep(delay / 1000)

    runner = ScheduledRunner(l0_root, backend=DockerBackend())

    def execute(item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        local.locked = False
        try:
            return item["run_id"], runner.run(item["run_id"], attempt=1)
        finally:
            if local.locked:
                gate.release()

    return order, execute


def _check_clean_containers(batch_run_ids: set[str]) -> dict[str, int]:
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


def _git_short_rev() -> str:
    try:
        out = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=REPO_ROOT, text=True)
        return out.strip()
    except Exception:
        return "unknown"


def run_batch(
    *,
    l0: Path,
    identity_out: Path | None = None,
    max_workers: int = MAX_WORKERS,
) -> dict[str, Any]:
    if max_workers < 1 or max_workers > 4:
        raise ValueError(f"D-009 requires fixed concurrency in 1..4, got {max_workers}")

    l0_root = l0.expanduser().resolve()
    if any((parent / ".git").exists() for parent in (l0_root, *l0_root.parents)):
        raise ValueError("retained L0 must be outside any git checkout")
    l0_root.parent.mkdir(parents=True, exist_ok=True)
    l0_root.mkdir(mode=0o700, exist_ok=False)
    os.chmod(l0_root, 0o700)

    # 1. Prepare and verify D1 (54) + D2 CRN (27) instances before any run.
    d1_cases = load_d1_cases()
    d2_cases, crn_check = build_d2_crn_cases()
    print(
        f"[m1-11] CRN check OK: {crn_check['verified_configs']}/9 configs byte-identical "
        f"except batch_capacity {crn_check['capacities']}; c=12 matches dev/ seed=0",
        flush=True,
    )

    image_id = ensure_solver_image(DEFAULT_SOLVER_IMAGE)
    d008_rules = frozen.strict_loads(D008_RULES_PATH.read_bytes())

    t_start = time.monotonic()
    submitter = Runner(l0_root, backend=DockerBackend())
    pkg_digest = submitter.ledger.put(
        frozen.jcs({"schema": "lab/package-ref@0", "name": "m1-11-replication-external-diagnostic"})
    )

    # Register all unique instances under D-008 rules.
    rules_digest = ""
    registered_seen: set[str] = set()
    for case in d1_cases + d2_cases:
        if case["instance_digest"] in registered_seen:
            continue
        iid, rd = submitter.register(case["instance"], d008_rules)
        if iid != case["instance_digest"]:
            raise RuntimeError(f"registered digest mismatch for {case['name']}")
        rules_digest = rd
        registered_seen.add(iid)

    bga_map = {rel: (REPO_ROOT / rel).read_bytes() for rel in BGA_BUNDLE_FILES}
    bundle_digest = submitter.bundle(bga_map)

    spec_d1 = _make_runspec(
        idempotency_key="m1-11:diag1-table6",
        pkg_digest=pkg_digest,
        rules_digest=rules_digest,
        bundle_digest=bundle_digest,
        instance_digests=[c["instance_digest"] for c in d1_cases],
    )
    spec_d2 = _make_runspec(
        idempotency_key="m1-11:diag2-table8-crn",
        pkg_digest=pkg_digest,
        rules_digest=rules_digest,
        bundle_digest=bundle_digest,
        instance_digests=[c["instance_digest"] for c in d2_cases],
    )

    ad1 = submitter.submit(spec_d1)
    ad2 = submitter.submit(spec_d2)
    if ad1["errors"] or ad2["errors"]:
        raise RuntimeError(f"submit errors: d1={ad1['errors']} d2={ad2['errors']}")

    spec_d1_digest = frozen.spec_digest(spec_d1)
    spec_d2_digest = frozen.spec_digest(spec_d2)

    scheduled: list[dict[str, Any]] = []
    batch_run_ids: set[str] = set()
    for cohort_name, spec_obj, cases_list in (("diag1", spec_d1, d1_cases), ("diag2", spec_d2, d2_cases)):
        for c in cases_list:
            for seed in ALGO_SEEDS:
                rid = frozen.child_run_id(spec_obj, c["instance_digest"], seed)
                if rid in batch_run_ids:
                    raise RuntimeError(f"duplicate child run_id: {rid}")
                batch_run_ids.add(rid)
                scheduled.append({
                    "cohort": cohort_name,
                    "run_id": rid,
                    "seed": seed,
                    "case": c,
                })
    if len(scheduled) != 243:
        raise RuntimeError(f"expected 243 child runs, got {len(scheduled)}")

    order, execute = _d009_schedule(l0_root, scheduled, WALL_SECONDS)
    print(
        f"[m1-11] Launching {len(order)} Runner+Docker runs (C{max_workers}, wall={WALL_SECONDS}s, "
        f"tol={CLOSE_TOLERANCE_MS}ms, spacing={SPACING_MS}ms)...",
        flush=True,
    )

    t_run = time.monotonic()
    runner_errors: list[dict[str, Any]] = []
    done_n = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {pool.submit(execute, item): item for item in order}
        for fut in as_completed(futs):
            item = futs[fut]
            done_n += 1
            try:
                rid, out = fut.result()
                if done_n % 15 == 0 or done_n == len(order):
                    elapsed = time.monotonic() - t_run
                    print(
                        f"[m1-11] progress {done_n}/{len(order)} ({elapsed:.1f}s) "
                        f"{item['cohort']} {item['case']['name']} s{item['seed']}: {out.get('state')}",
                        flush=True,
                    )
            except Exception as exc:
                runner_errors.append({
                    "run_id": item["run_id"],
                    "cohort": item["cohort"],
                    "case": item["case"]["name"],
                    "seed": item["seed"],
                    "error": str(exc),
                })
                print(f"[m1-11] ERROR {item['case']['name']} s{item['seed']}: {exc}", flush=True)
    runner_wall_s = time.monotonic() - t_run

    # Judge every accepted receipt and select via frozen Referee production entrypoints.
    t_judge = time.monotonic()
    referee = Referee(l0_root)
    receipts_by_run: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for r in referee.ledger.records("receipts"):
        receipts_by_run[(r["run_id"], r["attempt"])].append(r)
    closes = {(c["run_id"], c["attempt"]): c for c in referee.ledger.records("attempt-close")}

    judged_verdicts = 0
    selected_count = 0
    for item in scheduled:
        rid = item["run_id"]
        recs = sorted(receipts_by_run.get((rid, 1), []), key=lambda x: x["seq"])
        for r in recs:
            if r["status"] != "accepted":
                continue
            v = referee.judge_capture(rid, 1, r["capture_id"])
            st = referee.publish_verdict(v)
            if st not in (["new", "new"], ["existing", "existing"]):
                raise RuntimeError(f"publish_verdict conflict for {rid} seq={r['seq']}: {st}")
            judged_verdicts += 1
        if (rid, 1) in closes:
            referee.select_attempt(rid, 1)
            selected_count += 1
    judge_wall_s = time.monotonic() - t_judge

    cleanup = _check_clean_containers(batch_run_ids)

    identity = {
        "schema": "lab/m1-11-replication-identity@1",
        "driver": "experiments.m1-replication.run_batch",
        "source_revision": _git_short_rev(),
        "image": DEFAULT_SOLVER_IMAGE,
        "image_id": image_id,
        "rules": rules_digest,
        "rules_id": d008_rules["id"],
        "bundle": bundle_digest,
        "seeds": list(ALGO_SEEDS),
        "concurrency": max_workers,
        "wall_seconds": WALL_SECONDS,
        "cpu_seconds": CPU_SECONDS,
        "total_wall_seconds": TOTAL_WALL_SECONDS,
        "mem_mib": MEM_MIB,
        "close_tolerance_ms": CLOSE_TOLERANCE_MS,
        "spacing_ms": SPACING_MS,
        "order_seed": ORDER_SEED,
        "crn_check": crn_check,
        "cohorts": {
            "diag1": {
                "spec_digest": spec_d1_digest,
                "cases": [
                    {k: c[k] for k in ("cohort", "name", "config", "stratum_key", "n", "m", "L",
                                       "instance_seed", "batch_capacity", "instance_digest")}
                    for c in d1_cases
                ],
            },
            "diag2": {
                "spec_digest": spec_d2_digest,
                "cases": [
                    {k: c[k] for k in ("cohort", "name", "config", "stratum_key", "n", "m", "L",
                                       "instance_seed", "batch_capacity", "instance_digest")}
                    for c in d2_cases
                ],
            },
        },
    }
    if identity_out is not None:
        identity_out.parent.mkdir(parents=True, exist_ok=True)
        identity_out.write_text(json.dumps(identity, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")

    summary = {
        "total_planned_runs": len(scheduled),
        "runner_errors": runner_errors,
        "judged_verdicts": judged_verdicts,
        "selected_attempts": selected_count,
        "runner_wall_s": round(runner_wall_s, 3),
        "judge_wall_s": round(judge_wall_s, 3),
        "total_wall_s": round(time.monotonic() - t_start, 3),
        "cleanup": cleanup,
    }
    print("[m1-11] SUMMARY:", json.dumps(summary, ensure_ascii=False), flush=True)
    return {"identity": identity, "summary": summary}


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the M1-11 preregistered 243-run Docker batch.")
    parser.add_argument(
        "--l0",
        type=Path,
        default=Path.home() / ".sapper-lab/l0/m1-11-replication",
        help="NEW private 0700 directory outside any git checkout for the retained L0.",
    )
    parser.add_argument(
        "--identity-out",
        type=Path,
        default=DEFAULT_IDENTITY_PATH,
        help="Output path for the pinned batch identity JSON.",
    )
    parser.add_argument("--max-workers", type=int, default=MAX_WORKERS)
    args = parser.parse_args()
    res = run_batch(l0=args.l0, identity_out=args.identity_out, max_workers=args.max_workers)
    ok = (
        not res["summary"]["runner_errors"]
        and res["summary"]["selected_attempts"] == 243
        and res["summary"]["cleanup"]["remaining_batch_containers"] == 0
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
