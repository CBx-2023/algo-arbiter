#!/usr/bin/env python3
"""Resume the judging phase of the M1-11 batch on its existing L0 (no new runs, no plan change).

The batch driver (run_batch.py) executed all 243 runs, then judged sequentially through the Referee production
entry points; its process died with agy's tmux server after 128 runs were judged and selected. This script
continues that same loop on the same L0 with the same code:

* it never creates an L0, never submits or launches anything, and refuses an L0 whose run set differs from the
  preregistered 243 runs rebuilt from the plan;
* it judges every accepted receipt that has no published verdict yet (`judge_capture` + `publish_verdict`,
  which must report `new`), then calls `select_attempt` for every run (`existing` for the 128 already selected);
* as a determinism check it re-judges a fixed random sample of already-published verdicts, which must come back
  byte-identical (`existing`);
* it is itself restartable: a rerun recomputes what is still missing;
* at the end it writes identity.json exactly as run_batch.py would have, with source_revision = the commit
  that holds the code that ran.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import random
import sys
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

_spec = importlib.util.spec_from_file_location("m1_11_run_batch", HERE / "run_batch.py")
rb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rb)

from lab.referee import Referee  # noqa: E402
from lab.runner.intake import frozen  # noqa: E402
from lab.sandbox import DEFAULT_SOLVER_IMAGE, DockerClient  # noqa: E402

AS_RUN_REVISION = "64ae0a7"   # commit holding run_batch.py / analyze.py exactly as they ran
SPOT_CHECKS = 24
SPOT_SEED = 20261127


def rebuild_schedule(ledger):
    """Rebuild the preregistered schedule from the plan and prove it equals what the L0 holds."""
    d1_cases = rb.load_d1_cases()
    d2_cases, crn_check = rb.build_d2_crn_cases()
    manifests = ledger.records("manifests")
    rules = {m["rules"] for m in manifests}
    bundles = {m["artifact"]["bundle"] for m in manifests}
    packages = {m["package"] for m in manifests}
    if len(rules) != 1 or len(bundles) != 1 or len(packages) != 1:
        raise SystemExit("manifests do not share one rules/bundle/package digest")
    rules_digest, bundle_digest, pkg_digest = rules.pop(), bundles.pop(), packages.pop()
    specs = {}
    for cohort, key, cases in (("diag1", "m1-11:diag1-table6", d1_cases), ("diag2", "m1-11:diag2-table8-crn", d2_cases)):
        specs[cohort] = rb._make_runspec(idempotency_key=key, pkg_digest=pkg_digest, rules_digest=rules_digest,
                                         bundle_digest=bundle_digest,
                                         instance_digests=[c["instance_digest"] for c in cases])
    jobs = {j["idempotency_key"]: j["spec_digest"] for j in ledger.records("jobs")}
    for cohort, spec in specs.items():
        if jobs.get(spec["idempotency_key"]) != frozen.spec_digest(spec):
            raise SystemExit(f"rebuilt {cohort} runspec does not match the submitted job")
    scheduled = []
    for cohort, cases in (("diag1", d1_cases), ("diag2", d2_cases)):
        for c in cases:
            for seed in rb.ALGO_SEEDS:
                scheduled.append({"cohort": cohort, "seed": seed, "case": c,
                                  "run_id": frozen.child_run_id(specs[cohort], c["instance_digest"], seed)})
    if len(scheduled) != 243 or {i["run_id"] for i in scheduled} != {r["run_id"] for r in ledger.records("runs")}:
        raise SystemExit("rebuilt schedule differs from the runs recorded in the L0")
    return scheduled, specs, d1_cases, d2_cases, crn_check, rules_digest, bundle_digest


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--l0", type=Path, default=Path.home() / ".sapper-lab/l0/m1-11-replication")
    ap.add_argument("--identity-out", type=Path, default=rb.DEFAULT_IDENTITY_PATH)
    args = ap.parse_args()
    l0 = args.l0.expanduser().resolve()
    if not (l0 / "ledger").is_dir():
        raise SystemExit("no existing L0 ledger; this script only resumes")

    referee = Referee(l0)
    ledger = referee.ledger
    scheduled, specs, d1_cases, d2_cases, crn_check, rules_digest, bundle_digest = rebuild_schedule(ledger)

    receipts = defaultdict(list)
    for r in ledger.records("receipts"):
        receipts[r["run_id"]].append(r)
    published = {(v["run_id"], v["candidate_seq"]) for v in ledger.records("verdicts")}
    spot = set(random.Random(SPOT_SEED).sample(sorted(published), min(SPOT_CHECKS, len(published))))
    todo = sum(1 for rid, rs in receipts.items() for r in rs if r["status"] == "accepted" and (rid, r["seq"]) not in published)
    print(f"[resume] schedule verified (243 runs); published verdicts {len(published)}, to judge {todo}, "
          f"spot re-judges {len(spot)}", flush=True)

    t0 = time.monotonic(); judged = rejudged = 0
    for item in scheduled:
        rid = item["run_id"]
        for r in sorted(receipts[rid], key=lambda x: x["seq"]):
            if r["status"] != "accepted":
                continue
            key = (rid, r["seq"])
            if key in published and key not in spot:
                continue
            st = referee.publish_verdict(referee.judge_capture(rid, 1, r["capture_id"]))
            want = ["existing", "existing"] if key in published else ["new", "new"]
            if st != want:
                raise SystemExit(f"publish_verdict {rid} seq={r['seq']}: got {st}, expected {want}")
            if key in published:
                rejudged += 1
            else:
                judged += 1
                if judged % 50 == 0 or judged == todo:
                    rate = (time.monotonic() - t0) / (judged + rejudged)
                    print(f"[resume] judged {judged}/{todo} ({rate:.1f}s each, "
                          f"~{(todo - judged) * rate / 3600:.1f} h left)", flush=True)
    selected = {s["run_id"] for s in ledger.records("selections")}
    new_sel = 0
    for item in scheduled:
        _, st = referee.select_attempt(item["run_id"], 1)
        want = "existing" if item["run_id"] in selected else "new"
        if st != want:
            raise SystemExit(f"select_attempt {item['run_id']}: got {st}, expected {want}")
        new_sel += st == "new"

    client = DockerClient()
    image_id = client._request("GET", f"/images/{DEFAULT_SOLVER_IMAGE}/json")["Id"]
    cleanup = rb._check_clean_containers({i["run_id"] for i in scheduled})
    d008_rules = frozen.strict_loads(rb.D008_RULES_PATH.read_bytes())
    fields = ("cohort", "name", "config", "stratum_key", "n", "m", "L", "instance_seed", "batch_capacity", "instance_digest")
    identity = {
        "schema": "lab/m1-11-replication-identity@1",
        "driver": "experiments.m1-replication.run_batch",
        "source_revision": AS_RUN_REVISION,
        "image": DEFAULT_SOLVER_IMAGE, "image_id": image_id,
        "rules": rules_digest, "rules_id": d008_rules["id"], "bundle": bundle_digest,
        "seeds": list(rb.ALGO_SEEDS), "concurrency": rb.MAX_WORKERS,
        "wall_seconds": rb.WALL_SECONDS, "cpu_seconds": rb.CPU_SECONDS, "total_wall_seconds": rb.TOTAL_WALL_SECONDS,
        "mem_mib": rb.MEM_MIB, "close_tolerance_ms": rb.CLOSE_TOLERANCE_MS, "spacing_ms": rb.SPACING_MS,
        "order_seed": rb.ORDER_SEED, "crn_check": crn_check,
        "cohorts": {
            "diag1": {"spec_digest": frozen.spec_digest(specs["diag1"]), "cases": [{k: c[k] for k in fields} for c in d1_cases]},
            "diag2": {"spec_digest": frozen.spec_digest(specs["diag2"]), "cases": [{k: c[k] for k in fields} for c in d2_cases]},
        },
    }
    args.identity_out.write_text(json.dumps(identity, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    summary = {"judged_new": judged, "rejudged_identical": rejudged, "selected_new": new_sel,
               "selected_total": len({s["run_id"] for s in ledger.records("selections")}),
               "judge_wall_s": round(time.monotonic() - t0, 1), "cleanup": cleanup}
    print("[resume] SUMMARY:", json.dumps(summary), flush=True)
    return 0 if summary["selected_total"] == 243 and cleanup["remaining_batch_containers"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
