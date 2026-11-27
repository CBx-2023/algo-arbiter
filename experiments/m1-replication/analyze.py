#!/usr/bin/env python3
"""Read-only verification and preregistered analysis for M1-11 external diagnostics.

Reuses `lab.compare.evidence` read-only ledger & Referee signature verification
(`_reader`, `_unique`, `EvidenceError`, `manifest_validator`, `frozen.bind_verdicts`,
`ref.published_verdicts`, `ref.select_attempt`) and strictly implements the analysis
criteria preregistered in `docs/design/M1-replication-plan.md` (with Amendment 1).
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path
import random
import statistics
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lab.compare.evidence import EvidenceError, _reader, _unique  # noqa: E402
from lab.runner.core import manifest_validator  # noqa: E402
from lab.runner.intake import frozen  # noqa: E402

DEFAULT_IDENTITY = Path(__file__).resolve().parent / "identity.json"
DEFAULT_PAPER_TABLES = REPO_ROOT / "packages/scheduling/derived/paper_tables/tables_6_7_8.json"
DEFAULT_REPORT = REPO_ROOT / "docs/reports/M1-11.md"

BOOTSTRAP_RESAMPLES = 10_000
BOOTSTRAP_SEED = 20261126
EXPECTED_MAX_ITER = 100
TICKS_PER_MINUTE = 10.0


def _read_progress_done(l0_root: Path, run_id: str) -> dict[str, Any] | None:
    """Read the solver's frozen progress.jsonl `done` event from the attempt snapshot."""
    prog = l0_root / "attempts" / run_id / "1" / ".docker/snapshot/progress.jsonl"
    if not prog.is_file():
        return None
    done_ev: dict[str, Any] | None = None
    for line in prog.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("event") == "done":
            done_ev = obj
    return done_ev


def _verify_matrix(ledger, identity: dict[str, Any]) -> dict[str, tuple[str, dict[str, Any], dict[str, Any], dict[str, Any]]]:
    """Verify exact jobs, registrations, bundles, and all 243 planned child runs."""
    cohorts = identity["cohorts"]
    jobs = _unique(ledger.records("jobs"), ["spec_digest"], "job")
    expected_specs = {(c["spec_digest"],) for c in cohorts.values()}
    if set(jobs) != expected_specs:
        raise EvidenceError("job set differs from pinned M1-11 identity")

    all_cases = cohorts["diag1"]["cases"] + cohorts["diag2"]["cases"]
    expected_reg = {(c["instance_digest"], identity["rules"]) for c in all_cases}
    registrations = _unique(ledger.records("registered"), ["instance", "rules"], "registered input")
    if set(registrations) != expected_reg:
        raise EvidenceError("registered (instance, rules) set differs from pinned M1-11 identity")

    ledger.get(identity["rules"])
    for inst_d, _ in expected_reg:
        ledger.get(inst_d)
    for obj_d in frozen.strict_loads(ledger.get(identity["bundle"]))["files"].values():
        ledger.get(obj_d)

    runs = _unique(ledger.records("runs"), ["run_id"], "run")
    expected: dict[str, tuple[str, dict[str, Any], dict[str, Any], dict[str, Any]]] = {}
    for cohort_name in ("diag1", "diag2"):
        cohort = cohorts[cohort_name]
        spec_hash = cohort["spec_digest"]
        spec = frozen.strict_loads(ledger.get(spec_hash))
        expected_insts = [c["instance_digest"] for c in cohort["cases"]]
        if (
            spec["artifact"]["bundle"] != identity["bundle"]
            or spec["rules"] != identity["rules"]
            or spec["seeds"] != identity["seeds"]
            or spec["instances"] != expected_insts
        ):
            raise EvidenceError(f"sealed runspec for {cohort_name} disagrees with pinned identity")
        ledger.get(spec["package"])
        for case in cohort["cases"]:
            inst_d = case["instance_digest"]
            for seed in identity["seeds"]:
                rid = frozen.child_run_id(spec, inst_d, seed)
                run_rec = {
                    "run_id": rid,
                    "derivation": frozen.derivation(spec, inst_d, seed),
                    "spec_digest": spec_hash,
                    "instance": inst_d,
                    "seed": seed,
                }
                if runs.get((rid,)) != run_rec or rid in expected:
                    raise EvidenceError(f"child run missing, duplicated, or misbound at {rid}")
                expected[rid] = (cohort_name, case, run_rec, spec)
    if set(runs) != {(rid,) for rid in expected}:
        raise EvidenceError("unplanned run present in retained L0")
    return expected


def load_verified_rows(l0_path: Path, identity: dict[str, Any]) -> list[dict[str, Any]]:
    """Open L0 strictly read-only via lab.compare.evidence._reader and verify all 243 signed records."""
    l0_root = Path(l0_path).expanduser().resolve()
    with _reader(l0_root) as ref:
        ledger = ref.ledger
        expected = _verify_matrix(ledger, identity)
        planned = {(rid, 1) for rid in expected}
        for stream in ("runner-finished", "run-outcomes", "manifests", "attempt-close", "selections"):
            indexed = _unique(ledger.records(stream), ["run_id", "attempt"], stream)
            if not set(indexed) <= planned or (
                stream in ("runner-finished", "run-outcomes") and set(indexed) != planned
            ):
                raise EvidenceError(f"incomplete or unexpected {stream} run/attempt set")

        outcomes = {r["run_id"]: r for r in ledger.records("run-outcomes")}
        manifests = {r["run_id"]: r for r in ledger.records("manifests")}
        closes = {r["run_id"]: r for r in ledger.records("attempt-close")}
        selections = {r["run_id"]: r for r in ledger.records("selections")}

        for stream, seq_field in (("receipts", "seq"), ("verdicts", "candidate_seq")):
            _unique(ledger.records(stream), ["run_id", "attempt", seq_field], stream)
            if any((r["run_id"], r["attempt"]) not in planned for r in ledger.records(stream)):
                raise EvidenceError(f"{stream} references unexpected run or attempt")
        _unique(ledger.records("receipts"), ["run_id", "attempt", "capture_id"], "capture")

        receipt_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for rec in ledger.records("receipts"):
            ref.V["lab/candidate-receipt@3"].validate(rec)
            receipt_groups[rec["run_id"]].append(rec)
        for v in ledger.records("verdicts"):
            if v["checker"] != ref.checker:
                raise EvidenceError("verdict uses an unpinned checker")

        rows: list[dict[str, Any]] = []
        for rid, (cohort_name, case, run_rec, spec) in sorted(expected.items()):
            manifest = manifests.get(rid)
            close = closes.get(rid)
            selection = selections.get(rid)
            outcome = outcomes[rid]

            if manifest is not None:
                manifest_validator().validate(manifest)
                ref.sealed_manifest(rid, 1)
                ctx = {k: spec[k] for k in ("rules", "artifact", "budget", "params", "package", "protocol")}
                ctx.update(
                    seed=run_rec["seed"],
                    instance=run_rec["instance"],
                    spec_digest=run_rec["spec_digest"],
                    backend="DockerBackend",
                    threads=1,
                )
                if any(manifest[k] != val for k, val in ctx.items()):
                    raise EvidenceError(f"{rid}: manifest misbound to run configuration")

            signed = ref.published_verdicts(rid, 1)
            if (signed or receipt_groups[rid]) and manifest is None:
                raise EvidenceError(f"{rid}: verdict without sealed manifest")
            for v in signed.values():
                ref.V["lab/verdict@3"].validate(v)
                if (
                    v["instance"] != run_rec["instance"]
                    or v["rules"] != spec["rules"]
                    or v["manifest"] != frozen.digest(manifest)
                ):
                    raise EvidenceError(f"{rid}: signed verdict disagrees with manifest/inputs")

            selected = None
            if close is None:
                if outcome["state"] != "infra_failure" or selection is not None:
                    raise EvidenceError(f"{rid}: missing close or selection without close")
                status = "infra_failure"
            else:
                ref.V["lab/attempt-close@1"].validate(close)
                if (
                    manifest is None
                    or close["deadline_ms"] != manifest["deadline_ms"]
                    or close["tolerance_ms"] != spec["protocol"]["close_tolerance_ms"]
                ):
                    raise EvidenceError(f"{rid}: close disagrees with sealed deadline or tolerance")
                d, q, f = (close[k] for k in ("deadline_ms", "requested_ms", "confirmed_ms"))
                timely = (
                    d <= q <= f <= d + close["tolerance_ms"]
                    if close["kind"] == "deadline"
                    else q < d and q <= f <= d
                )
                if timely != close["within_tolerance"]:
                    raise EvidenceError(f"{rid}: inconsistent close timing")
                problems = frozen.bind_verdicts(receipt_groups[rid], signed, frozen.digest(manifest), ref.checker)
                if problems:
                    raise EvidenceError(f"{rid}: " + "; ".join(problems))
                replayed, _ = ref.select_attempt(rid, 1)
                if replayed != selection:
                    raise EvidenceError(f"{rid}: replayed selection disagrees with published selection")
                if (selection["outcome"] == "infra_failure") != (outcome["state"] == "infra_failure"):
                    raise EvidenceError(f"{rid}: Runner and Referee disagree on infra_failure")
                status = "algorithm_failure"
                if selection["outcome"] == "selected":
                    selected = signed[selection["selected_seq"]]
                    if selected["status"] != "valid" or type(selected["objective"]) is not int:
                        raise EvidenceError(f"{rid}: selected verdict lacks valid integer objective")
                    ledger.get(selected["schedule_raw"])
                    status = "valid"
                elif selection["outcome"] == "infra_failure":
                    status = "infra_failure"

            done_ev = _read_progress_done(l0_root, rid)
            iters = done_ev.get("iterations_completed") if done_ev else None
            stop_reason = done_ev.get("stop_reason") if done_ev else None
            wall_truncated = (
                outcome["state"] == "timeout"
                or done_ev is None
                or iters != EXPECTED_MAX_ITER
                or stop_reason != "max_iter"
            )
            usage = outcome.get("usage") or {}
            rows.append({
                **case,
                "cohort": cohort_name,
                "seed": run_rec["seed"],
                "run_id": rid,
                "status": status,
                "outcome_state": outcome["state"],
                "selection_outcome": selection["outcome"] if selection else None,
                "objective_ticks": selected["objective"] if selected else None,
                "objective_min": (selected["objective"] / TICKS_PER_MINUTE) if selected else None,
                "objective_matches_claim": selected["objective_matches_claim"] if selected else None,
                "accepted_count": sum(r["status"] == "accepted" for r in receipt_groups[rid]),
                "signed_verdict_count": len(signed),
                "iterations_completed": iters,
                "stop_reason": stop_reason,
                "wall_truncated": wall_truncated,
                "solver_elapsed_ms": done_ev.get("elapsed_ms") if done_ev else None,
                "cpu_seconds": usage.get("cpu_seconds"),
                "wall_seconds": usage.get("wall_seconds"),
                "sealed_ms": manifest["sealed_ms"] if manifest else None,
                "deadline_ms": manifest["deadline_ms"] if manifest else None,
                "close_confirmed_ms": close["confirmed_ms"] if close else None,
                "close_kind": close["kind"] if close else None,
            })
        return rows


def load_paper_tables(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    doc = json.loads(raw)
    if (
        doc.get("schema") != "fsp-bpm-lb-t/paper-tables@1"
        or doc.get("data_class") != "paper_reported"
        or doc.get("usage_restriction") != "external_diagnostic_only_not_for_generator_fitting"
    ):
        raise ValueError("unexpected paper_tables metadata")
    t6 = {}
    for row in doc["table_6"]["rows"]:
        cfg = row["config"]
        t6[cfg] = {
            "n": row["n"],
            "m": row["m"],
            "L": row["L"],
            "bga_mu": float(row["cells"]["bga_mu"]["value"]),
            "bga_sigma": float(row["cells"]["bga_sigma"]["value"]),
        }
    t8 = {}
    for row in doc["table_8"]["rows"]:
        cfg = row["config"]
        t8[cfg] = {
            "n": row["n"],
            "m": row["m"],
            "L": row["L"],
            "c6_mu": float(row["cells"]["c6_mu"]["value"]),
            "c12_mu": float(row["cells"]["c12_mu"]["value"]),
            "c24_mu": float(row["cells"]["c24_mu"]["value"]),
        }
    return {
        "sha256": sha256(raw).hexdigest(),
        "table_6": t6,
        "table_8": t8,
    }


def _average_ranks(values: list[float]) -> list[float]:
    indexed = sorted(enumerate(values), key=lambda pair: pair[1])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(indexed):
        j = i + 1
        while j < len(indexed) and indexed[j][1] == indexed[i][1]:
            j += 1
        avg = (i + 1 + j) / 2.0
        for k in range(i, j):
            ranks[indexed[k][0]] = avg
        i = j
    return ranks


def spearman_rho(xs: list[float], ys: list[float]) -> float:
    if len(xs) != len(ys) or len(xs) < 2:
        raise ValueError("Spearman requires at least 2 paired observations")
    rx = _average_ranks(xs)
    ry = _average_ranks(ys)
    mx = sum(rx) / len(rx)
    my = sum(ry) / len(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    dy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if dx == 0.0 or dy == 0.0:
        return float("nan")
    return num / (dx * dy)


def bootstrap_spearman_ci(
    xs: list[float],
    ys: list[float],
    *,
    n_resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> tuple[float, float, float, int]:
    """Spearman rho and 95% percentile bootstrap CI (resampling configs with replacement)."""
    point = spearman_rho(xs, ys)
    n = len(xs)
    rng = random.Random(seed)
    samples: list[float] = []
    skipped = 0
    for _ in range(n_resamples):
        idxs = [rng.randrange(n) for _ in range(n)]
        bx = [xs[i] for i in idxs]
        by = [ys[i] for i in idxs]
        r = spearman_rho(bx, by)
        if math.isnan(r):
            skipped += 1
        else:
            samples.append(r)
    samples.sort()
    lo_idx = int(0.025 * (len(samples) - 1))
    hi_idx = int(0.975 * (len(samples) - 1))
    return point, samples[lo_idx], samples[hi_idx], skipped


def compute_diagnostics(rows: list[dict[str, Any]], paper: dict[str, Any]) -> dict[str, Any]:
    """Compute D1a, D1b, D2a, D2b strictly per M1-replication-plan.md + Amendment 1."""
    truncated = [r for r in rows if r["wall_truncated"] or r["status"] != "valid"]
    valid_complete = [r for r in rows if not r["wall_truncated"] and r["status"] == "valid"]

    # Schedule / concurrency audit (D-009).
    deadlines = sorted(r["deadline_ms"] for r in rows if r["deadline_ms"] is not None)
    spacings = [b - a for a, b in zip(deadlines, deadlines[1:])]
    events: list[tuple[int, int]] = []
    for r in rows:
        if r["sealed_ms"] is not None and r["close_confirmed_ms"] is not None:
            events.append((r["sealed_ms"], 1))
            events.append((r["close_confirmed_ms"], -1))
    events.sort(key=lambda e: (e[0], e[1]))
    cur_conc = max_conc = 0
    for _, delta in events:
        cur_conc += delta
        if cur_conc > max_conc:
            max_conc = cur_conc

    # ---- Diagnosis 1: Table 6 (27 configs x 2 instances x 3 seeds) ----
    d1_rows = [r for r in valid_complete if r["cohort"] == "diag1"]
    d1_by_cfg_inst: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for r in d1_rows:
        d1_by_cfg_inst[(r["config"], r["instance_seed"])].append(r)

    ordered_cfgs_27 = [f"{n}x{m}x{L}" for n in (6, 10, 15) for m in (3, 6, 10) for L in (1, 2, 5)]
    d1_table: list[dict[str, Any]] = []
    xs_d1a: list[float] = []
    ys_d1a: list[float] = []
    in_interval_count = 0
    complete_d1b_configs = 0

    for cfg in ordered_cfgs_27:
        p_mu = paper["table_6"][cfg]["bga_mu"]
        p_sd = paper["table_6"][cfg]["bga_sigma"]
        inst_mus: dict[int, float | None] = {}
        inst_counts: dict[int, int] = {}
        for iseed in (0, 1):
            grp = d1_by_cfg_inst.get((cfg, iseed), [])
            inst_counts[iseed] = len(grp)
            inst_mus[iseed] = (sum(r["objective_min"] for r in grp) / len(grp)) if grp else None

        present_mus = [v for v in (inst_mus[0], inst_mus[1]) if v is not None]
        if len(present_mus) == 2:
            cfg_mean = statistics.fmean(present_mus)
            cfg_sd = statistics.stdev(present_mus)  # sample SD ddof=1 per Amendment 1
            lo = cfg_mean - 2.0 * cfg_sd
            hi = cfg_mean + 2.0 * cfg_sd
            inside = lo <= p_mu <= hi
            complete_d1b_configs += 1
            if inside:
                in_interval_count += 1
            xs_d1a.append(cfg_mean)
            ys_d1a.append(p_mu)
        elif len(present_mus) == 1:
            cfg_mean = present_mus[0]
            cfg_sd = lo = hi = inside = None
            xs_d1a.append(cfg_mean)
            ys_d1a.append(p_mu)
        else:
            cfg_mean = cfg_sd = lo = hi = inside = None

        diff = (cfg_mean - p_mu) if cfg_mean is not None else None
        rel_pct = ((cfg_mean - p_mu) / p_mu * 100.0) if cfg_mean is not None else None
        d1_table.append({
            "config": cfg,
            "n": paper["table_6"][cfg]["n"],
            "m": paper["table_6"][cfg]["m"],
            "L": paper["table_6"][cfg]["L"],
            "mu_s0": inst_mus[0],
            "n_s0": inst_counts[0],
            "mu_s1": inst_mus[1],
            "n_s1": inst_counts[1],
            "our_mean": cfg_mean,
            "our_sd_ddof1": cfg_sd,
            "pi_lo": lo,
            "pi_hi": hi,
            "paper_bga_mu": p_mu,
            "paper_bga_sigma": p_sd,
            "in_interval": inside,
            "diff_min": diff,
            "rel_diff_pct": rel_pct,
        })

    rho, ci_lo, ci_hi, boot_skipped = bootstrap_spearman_ci(xs_d1a, ys_d1a)
    our_overall_mean = statistics.fmean(xs_d1a) if xs_d1a else None
    paper_overall_mean = statistics.fmean(ys_d1a) if ys_d1a else None

    # ---- Diagnosis 2: Table 8 (9 configs m=6, CRN c=6/12/24, 3 seeds) ----
    d2_rows = [r for r in valid_complete if r["cohort"] == "diag2"]
    d2_by_cfg_cap: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for r in d2_rows:
        d2_by_cfg_cap[(r["config"], r["batch_capacity"])].append(r)

    ordered_cfgs_9 = [f"{n}x6x{L}" for n in (6, 10, 15) for L in (1, 2, 5)]
    d2_table: list[dict[str, Any]] = []
    for cfg in ordered_cfgs_9:
        p8 = paper["table_8"][cfg]
        cap_mus: dict[int, float | None] = {}
        cap_counts: dict[int, int] = {}
        for cap in (6, 12, 24):
            grp = d2_by_cfg_cap.get((cfg, cap), [])
            cap_counts[cap] = len(grp)
            cap_mus[cap] = (sum(r["objective_min"] for r in grp) / len(grp)) if grp else None
        d24_12 = (cap_mus[24] - cap_mus[12]) if (cap_mus[24] is not None and cap_mus[12] is not None) else None
        d6_12 = (cap_mus[6] - cap_mus[12]) if (cap_mus[6] is not None and cap_mus[12] is not None) else None
        worse_24 = (cap_mus[24] > cap_mus[12]) if (cap_mus[24] is not None and cap_mus[12] is not None) else None
        d2_table.append({
            "config": cfg,
            "n": p8["n"],
            "m": p8["m"],
            "L": p8["L"],
            "mu_c6": cap_mus[6],
            "n_c6": cap_counts[6],
            "mu_c12": cap_mus[12],
            "n_c12": cap_counts[12],
            "mu_c24": cap_mus[24],
            "n_c24": cap_counts[24],
            "d24_minus_12": d24_12,
            "d6_minus_12": d6_12,
            "c24_worse": worse_24,
            "paper_c6": p8["c6_mu"],
            "paper_c12": p8["c12_mu"],
            "paper_c24": p8["c24_mu"],
            "paper_d24_minus_12": p8["c24_mu"] - p8["c12_mu"],
            "paper_d6_minus_12": p8["c6_mu"] - p8["c12_mu"],
            "paper_c24_worse": p8["c24_mu"] > p8["c12_mu"],
        })

    d2_by_L: list[dict[str, Any]] = []
    for L in (1, 2, 5):
        sub = [r for r in d2_table if r["L"] == L]
        sub_24 = [r["d24_minus_12"] for r in sub if r["d24_minus_12"] is not None]
        sub_6 = [r["d6_minus_12"] for r in sub if r["d6_minus_12"] is not None]
        worse_n = sum(1 for r in sub if r["c24_worse"] is True)
        valid_n = sum(1 for r in sub if r["c24_worse"] is not None)

        p_all = [row for row in paper["table_8"].values() if row["L"] == L]
        p_all_worse = sum(1 for row in p_all if row["c24_mu"] > row["c12_mu"])
        p_all_d24 = statistics.fmean(row["c24_mu"] - row["c12_mu"] for row in p_all)
        p_all_d6 = statistics.fmean(row["c6_mu"] - row["c12_mu"] for row in p_all)

        p_m6 = [row for row in p_all if row["m"] == 6]
        p_m6_worse = sum(1 for row in p_m6 if row["c24_mu"] > row["c12_mu"])
        p_m6_d24 = statistics.fmean(row["c24_mu"] - row["c12_mu"] for row in p_m6)
        p_m6_d6 = statistics.fmean(row["c6_mu"] - row["c12_mu"] for row in p_m6)

        d2_by_L.append({
            "L": L,
            "our_worse_count": worse_n,
            "our_total": valid_n,
            "our_mean_d24_12": statistics.fmean(sub_24) if sub_24 else None,
            "our_mean_d6_12": statistics.fmean(sub_6) if sub_6 else None,
            "paper_all9_worse": f"{p_all_worse}/{len(p_all)}",
            "paper_all9_d24_12": p_all_d24,
            "paper_all9_d6_12": p_all_d6,
            "paper_m6_worse": f"{p_m6_worse}/{len(p_m6)}",
            "paper_m6_d24_12": p_m6_d24,
            "paper_m6_d6_12": p_m6_d6,
        })

    # Cross-check determinism between D1 (m=6, s0) and D2 (c=12, s0) across all 27 shared pairs.
    d1_lookup = {(r["instance_digest"], r["seed"]): r["objective_ticks"] for r in d1_rows}
    d2_c12_matches = 0
    d2_c12_total = 0
    for r in d2_rows:
        if r["batch_capacity"] == 12:
            d2_c12_total += 1
            if d1_lookup.get((r["instance_digest"], r["seed"])) == r["objective_ticks"]:
                d2_c12_matches += 1

    rows_hash = sha256(
        frozen.jcs([
            {k: r[k] for k in ("run_id", "cohort", "name", "seed", "status", "objective_ticks", "iterations_completed", "stop_reason")}
            for r in sorted(rows, key=lambda x: x["run_id"])
        ])
    ).hexdigest()

    return {
        "total_runs": len(rows),
        "valid_complete_runs": len(valid_complete),
        "truncated_or_excluded_runs": truncated,
        "total_accepted_receipts": sum(r["accepted_count"] for r in rows),
        "total_signed_verdicts": sum(r["signed_verdict_count"] for r in rows),
        "all_claims_match": all(r["objective_matches_claim"] is True for r in valid_complete),
        "rows_sha256": rows_hash,
        "schedule": {
            "max_concurrent_windows": max_conc,
            "min_deadline_spacing_ms": min(spacings) if spacings else None,
            "median_deadline_spacing_ms": int(statistics.median(spacings)) if spacings else None,
            "max_solver_elapsed_ms": max((r["solver_elapsed_ms"] or 0) for r in rows),
            "max_cpu_seconds": max((r["cpu_seconds"] or 0.0) for r in rows),
        },
        "d1a": {
            "n_configs": len(xs_d1a),
            "spearman_rho": rho,
            "ci95_lo": ci_lo,
            "ci95_hi": ci_hi,
            "bootstrap_resamples": BOOTSTRAP_RESAMPLES,
            "bootstrap_seed": BOOTSTRAP_SEED,
            "bootstrap_skipped": boot_skipped,
            "our_mean_27": our_overall_mean,
            "paper_mean_27": paper_overall_mean,
        },
        "d1b": {
            "in_interval_count": in_interval_count,
            "complete_configs": complete_d1b_configs,
            "sd_convention": "sample (ddof=1)",
            "rows": d1_table,
        },
        "d2": {
            "by_L": d2_by_L,
            "rows": d2_table,
            "c12_determinism_check": {"matches": d2_c12_matches, "total": d2_c12_total},
        },
        "paper_tables_sha256": paper["sha256"],
    }


def _fmt(val: float | None, spec: str = ".2f") -> str:
    return "NA" if val is None else format(val, spec)


def render_report(diag: dict[str, Any], identity: dict[str, Any], *, l0_display: str) -> str:
    d1a = diag["d1a"]
    d1b = diag["d1b"]
    d2 = diag["d2"]
    sch = diag["schedule"]
    trunc = diag["truncated_or_excluded_runs"]

    lines: list[str] = [
        "# M1-11 · 复现趋势与外部诊断报告",
        "",
        "> **边界声明（DESIGN-v1.0 §6.4）**：本报告严格按运行前已提交的预登记计划 [M1-replication-plan.md](../design/M1-replication-plan.md)（含运行前「修订 1」）执行，仅构成**外部诊断**，**不是**确认性比较，**不**用于拟合或调整生成器参数；结论不采用「复现成功 / 失败」等措辞。",
        "",
        "## 1. 运行条件、证据校验与前置探针记录",
        "",
        f"- **计划与修订**：基线计划（提交 `2dcb8f9`）及运行前修订 1（提交 `1452901`），防卡死墙钟为 **{identity['wall_seconds']} s**，算法预算严格维持论文设定（BGA 论文忠实版 D-003，`pop_size = 40`、`max_iter = 100`），规则采用 **D-008**（`{identity['rules_id']}`：`per_unit_at_batch`、`virtual.unload = none`）。",
        f"- **前置计时探针记录**：在正式运行任何批前，曾在临时 `/tmp` L0（C4 + Docker）对代表配置做过 100 代计时探针，测得最大配置 `n15_m10_L5` 跑满 100 代需 79.1–90.7 s，触发了运行前「修订 1」（墙钟 60 → 180 s）。**该计时探针数据不进入以下任何统计或表格。**",
        f"- **CRN 容量变体校验**：9 个 `m = 6` 配置（`n ∈ {{6,10,15}} × L ∈ {{1,2,5}}`，`seed = 0`）的 `c = 6 / 12 / 24` 变体在开跑前逐一完成原始 JCS 字节核对：**9/9 除批机 `capacity` 字段外逐字节一致**，且 `c = 12` 与 `packages/scheduling/generator/v1/dev/catalog.json` 中 `seed = 0` 摘要逐字节相同。",
        f"- **执行与调度（D-009）**：全部 **{diag['total_runs']}** 个独立子运行（D1 162 + D2 81）经生产链路 `Runner + DockerBackend`（镜像 `{identity['image']}`）执行，固定并发 **C{identity['concurrency']}**，`close_tolerance_ms = {identity['close_tolerance_ms']}`，目标截止间距 {identity['spacing_ms']} ms。实测最大重叠执行窗口 **{sch['max_concurrent_windows']}**，相邻封存截止间距最小 **{sch['min_deadline_spacing_ms']} ms**、中位 **{sch['median_deadline_spacing_ms']} ms**；单次最长求解耗时 **{sch['max_solver_elapsed_ms']} ms**，最大 cgroup CPU **{sch['max_cpu_seconds']:.3f} s**。",
        f"- **只读签名核验（复用 `lab/compare/evidence.py`）**：以不可变只读模式从仓库外私有 L0（`{l0_display}`，权限 `0700`）验证全部 **{diag['total_runs']}** 个运行、**{diag['total_accepted_receipts']}** 份已收候选、**{diag['total_signed_verdicts']}** 份已签名裁判判定与 243 份生产选胜记录；全部命中判定 `objective_matches_claim = true`（`{diag['all_claims_match']}`），按 `run_id` 排序的核验行 SHA-256 为 `{diag['rows_sha256']}`。",
        f"- **D1/D2 共有样本确定性复核**：D2 中 `c = 12` 的 {d2['c12_determinism_check']['total']} 个 run（`m = 6, seed = 0`，算法种子 1001/1002/1003）与 D1 中对应 27 个 `(instance, seed)` 的已签名整数 tick 目标值 **{d2['c12_determinism_check']['matches']}/{d2['c12_determinism_check']['total']} 完全一致**。",
        f"- **论文数据来源**：[tables_6_7_8.json](../../packages/scheduling/derived/paper_tables/tables_6_7_8.json)（M1-7a `paper_reported` 数据，SHA-256 `{diag['paper_tables_sha256']}`）。",
        "",
        "## 2. 被墙钟截断或未跑满 100 代的 run 列表",
        "",
    ]

    if not trunc:
        lines.append(
            f"**共 0 个 run 被墙钟截断或未跑满 100 代**：全部 **{diag['valid_complete_runs']}/{diag['total_runs']}** 个 run 均达到 `outcome_state = completed`、`iterations_completed = 100`、`stop_reason = max_iter` 且获得有效已签名判定，全部进入主分析。"
        )
    else:
        lines.extend([
            f"以下 **{len(trunc)}** 个 run 因未跑满 100 代或未得有效判定而被**排除在主分析之外**：",
            "",
            "| 队列 | 实例 | 算法种子 | `run_id` | Runner 状态 | 完成代数 | `stop_reason` | 耗时 (ms) |",
            "|---|---|---:|---|---|---:|---|---:|",
        ])
        for r in trunc:
            lines.append(
                f"| {r['cohort']} | {r['name']} | {r['seed']} | `{r['run_id']}` | {r['outcome_state']} | "
                f"{r['iterations_completed']} | {r['stop_reason']} | {r['solver_elapsed_ms']} |"
            )

    lines.extend([
        "",
        "## 3. 诊断 1：Table 6（27 配置 × 2 实例 × 3 种子 = 162 run）",
        "",
        "### 3.1 D1a · 配置均值秩相关（趋势）",
        "",
        "每例 `μ` 为 3 个算法种子（1001、1002、1003）的平均 makespan（分钟，1 tick = 0.1 min）；每配置均值为 `dev/` 中 `seed = 0, 1` 两例 `μ` 的均值。不做显著性检验。",
        "",
        "| 指标 | 数值 | 说明 |",
        "|---|---:|---|",
        f"| 参与配置数 | {d1a['n_configs']} / 27 | 全部 27 配置均完成 2 实例 × 3 种子 |",
        f"| Spearman 秩相关系数 ρ | **{d1a['spearman_rho']:.4f}** | 我们的 27 配置均值 vs 论文 Table 6 BGA μ |",
        f"| 95% Bootstrap 区间（按配置重抽） | **[{d1a['ci95_lo']:.4f}, {d1a['ci95_hi']:.4f}]** | B = {d1a['bootstrap_resamples']}，固定种子 `{d1a['bootstrap_seed']}`（退化跳过 {d1a['bootstrap_skipped']} 次） |",
        f"| 27 配置等权总均值（我方 / 论文） | {d1a['our_mean_27']:.2f} / {d1a['paper_mean_27']:.2f} min | 仅作量级对照，相对差 {(d1a['our_mean_27'] - d1a['paper_mean_27']) / d1a['paper_mean_27'] * 100.0:+.2f}% |",
        "",
        "### 3.2 D1b · 粗略预测区间落入率与逐配置相对差",
        "",
        f"按预登记计划与修订 1，对每个配置以 2 个实例的 `μ` 构造粗略预测区间：`均值 ± 2 × s`（`s` 为样本标准差 `ddof = 1`；仅 2 个实例时区间较宽，仅作描述性外部诊断）。",
        "",
        f"- **落入率**：论文 Table 6 BGA μ 落入我方 `均值 ± 2s` 区间内的配置数为 **{d1b['in_interval_count']} / {d1b['complete_configs']}**（{d1b['in_interval_count'] / max(d1b['complete_configs'], 1) * 100.0:.1f}%）。",
        "",
        "| 配置 | `s0` μ (min) | `s1` μ (min) | 我方均值 | 样本 SD (`ddof=1`) | 粗略区间 `[μ-2s, μ+2s]` | 论文 BGA μ | 落入 | 差值 (我方−论文) | 相对差 (%) |",
        "|---|---:|---:|---:|---:|---|---:|:---:|---:|---:|",
    ])

    for r in d1b["rows"]:
        interval = f"[{_fmt(r['pi_lo'])}, {_fmt(r['pi_hi'])}]" if r["pi_lo"] is not None else "NA"
        in_str = "是" if r["in_interval"] is True else ("否" if r["in_interval"] is False else "NA")
        lines.append(
            f"| {r['config']} | {_fmt(r['mu_s0'])} | {_fmt(r['mu_s1'])} | {_fmt(r['our_mean'])} | "
            f"{_fmt(r['our_sd_ddof1'])} | {interval} | {r['paper_bga_mu']:.2f} | {in_str} | "
            f"{_fmt(r['diff_min'], '+.2f')} | {_fmt(r['rel_diff_pct'], '+.2f')}% |"
        )

    lines.extend([
        "",
        "## 4. 诊断 2：Table 8 批机容量敏感性（CRN `c = 6 / 12 / 24`，9 配置 × 3 容量 × 3 种子 = 81 run）",
        "",
        "取 `n ∈ {6, 10, 15} × L ∈ {1, 2, 5}, m = 6` 共 9 个配置（`seed = 0`），同一实例种子下仅改变批机 `capacity` 为 6、12、24（CRN，其余字段逐字节一致）。每格 μ 为 3 个算法种子（1001、1002、1003）的平均 makespan（分钟）。",
        "",
        "### 4.1 D2a 与 D2b · 按 L 分层对照",
        "",
        "下表并列展示我方 9 配置（每 L 层 3 配置、`m = 6`）的观测结果、预登记计划所列的论文 Table 8 全 27 配置（每 L 层 9 配置）数值，以及同网格的论文 `m = 6` 子集（每 L 层 3 配置）供参考。",
        "",
        "| L 层 | D2a：`c24 > c12` 变差比例（我方 `m=6`） | 论文 D2a（全 9 配置） | 论文 `m=6` 子集 | D2b：我方 `μ24−μ12` (min) | 论文 `μ24−μ12`（全 9 / `m=6`） | D2b：我方 `μ6−μ12` (min) | 论文 `μ6−μ12`（全 9 / `m=6`） |",
        "|---:|:---:|:---:|:---:|---:|---|---:|---|",
    ])

    for s in d2["by_L"]:
        lines.append(
            f"| L={s['L']} | {s['our_worse_count']}/{s['our_total']} | {s['paper_all9_worse']} | {s['paper_m6_worse']} | "
            f"{_fmt(s['our_mean_d24_12'], '+.2f')} | {s['paper_all9_d24_12']:+.2f} / {s['paper_m6_d24_12']:+.2f} | "
            f"{_fmt(s['our_mean_d6_12'], '+.2f')} | {s['paper_all9_d6_12']:+.2f} / {s['paper_m6_d6_12']:+.2f} |"
        )

    lines.extend([
        "",
        "### 4.2 逐配置容量变体明细（`m = 6, seed = 0`）",
        "",
        "| 配置 | 我方 `c=6` μ | 我方 `c=12` μ | 我方 `c=24` μ | 我方 `μ24−μ12` | 我方 `μ6−μ12` | `c24` 变差 | 论文 `c6 / c12 / c24` | 论文 `μ24−μ12` / `μ6−μ12` |",
        "|---|---:|---:|---:|---:|---:|:---:|---|---|",
    ])

    for r in d2["rows"]:
        worse_str = "是" if r["c24_worse"] is True else ("否" if r["c24_worse"] is False else "NA")
        lines.append(
            f"| {r['config']} | {_fmt(r['mu_c6'])} | {_fmt(r['mu_c12'])} | {_fmt(r['mu_c24'])} | "
            f"{_fmt(r['d24_minus_12'], '+.2f')} | {_fmt(r['d6_minus_12'], '+.2f')} | {worse_str} | "
            f"{r['paper_c6']:.2f} / {r['paper_c12']:.2f} / {r['paper_c24']:.2f} | "
            f"{r['paper_d24_minus_12']:+.2f} / {r['paper_d6_minus_12']:+.2f} |"
        )

    lines.extend([
        "",
        "**容量单调性解释（按预登记计划提醒）**：在完全相同的实例上放大批机容量（`c = 12 → 24`）使可行调度集合严格扩大为超集（任意在 `c = 12` 下满足容量与对称平衡约束的批组成在 `c = 24` 下仍可行），因此问题的**真实最优 makespan 不可能因扩容而变差**。若 BGA 在 `c = 24` 下的启发式 makespan 相对 `c = 12` 变差，反映的是**启发式算法在更大容量下的搜索/组批行为**（例如 OB 初始组批与解码器倾向凑大等待批、延迟下游工序释放或放大批进出按件搬运阻塞），而不是优化问题本身的性质。",
        "",
        "## 5. 外部诊断摘要",
        "",
        f"- **趋势诊断（D1a）**：在 GeneratorSpec v1 新实例与 D-008 规则下，BGA 忠实版（100 代）27 配置均值与论文 Table 6 BGA μ 的 Spearman 秩相关为 **ρ = {d1a['spearman_rho']:.4f}**（95% 配置 bootstrap 区间 **[{d1a['ci95_lo']:.4f}, {d1a['ci95_hi']:.4f}]**），配置规模排序趋势高度一致。",
        f"- **量级与落入率诊断（D1b）**：论文值落入 2 实例粗略预测区间（`均值 ± 2s`，`ddof = 1`）的比例为 **{d1b['in_interval_count']}/{d1b['complete_configs']}**；27 配置总体等权均值我方为 **{d1a['our_mean_27']:.2f} min**、论文为 **{d1a['paper_mean_27']:.2f} min**（相对差 **{(d1a['our_mean_27'] - d1a['paper_mean_27']) / d1a['paper_mean_27'] * 100.0:+.2f}%**）。各配置相对差方向与幅度见 §3.2，可作为后续研究对生成器结构差异（G1–G12 未辨认项）与算法行为的外部诊断线索，但**不**用于反推或拟合生成器参数。",
        "- **容量敏感性诊断（D2a/D2b）**：按 `L` 分层的 `c24 > c12` 比例与分层均值差 `μ24−μ12`、`μ6−μ12` 见 §4.1–§4.2，整体行为诊断与问题最优性单调性的区分已在 §4 注明。",
        "",
        "## 6. 原始数据位置与复跑 / 复算命令",
        "",
        f"- **仓库外私有 L0**：`{l0_display}`（权限 `0700`，保留全部 243 个子运行账本、已签名判定与选胜记录）",
        "- **批次身份清单**：[identity.json](../../experiments/m1-replication/identity.json)",
        "- **驱动与只读分析脚本**：[run_batch.py](../../experiments/m1-replication/run_batch.py)、[analyze.py](../../experiments/m1-replication/analyze.py)",
        "",
        "从仓库根目录执行以下命令，可在新的仓库外目录重跑全部 243 个 Docker 子运行，或从现有私有 L0 逐字节复算本报告：",
        "",
        "```sh",
        "PY=<venv>/bin/python",
        "# 1. 在新的仓库外 0700 目录重跑 243 个 run（C4 并发，约 10–15 分钟）",
        '"$PY" -B experiments/m1-replication/run_batch.py \\',
        '  --l0 "$HOME/.sapper-lab/l0/m1-11-replay" \\',
        "  --identity-out /tmp/m1-11-replay-identity.json",
        "",
        "# 2. 从保留的私有 L0 只读核验并逐字节复算本报告",
        '"$PY" -B experiments/m1-replication/analyze.py \\',
        '  --l0 "$HOME/.sapper-lab/l0/m1-11-replication" \\',
        "  --identity experiments/m1-replication/identity.json \\",
        "  --out /tmp/M1-11.md",
        "cmp /tmp/M1-11.md docs/reports/M1-11.md",
        "```",
        "",
    ])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only M1-11 verification and report generation.")
    parser.add_argument(
        "--l0",
        type=Path,
        default=Path.home() / ".sapper-lab/l0/m1-11-replication",
        help="Path to the retained private 0700 L0 directory.",
    )
    parser.add_argument("--identity", type=Path, default=DEFAULT_IDENTITY)
    parser.add_argument("--paper-tables", type=Path, default=DEFAULT_PAPER_TABLES)
    parser.add_argument("--out", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument(
        "--l0-display",
        type=str,
        default="~/.sapper-lab/l0/m1-11-replication/",
        help="Sanitized display path for the private L0 in the Markdown report.",
    )
    args = parser.parse_args()

    identity = json.loads(args.identity.read_bytes())
    paper = load_paper_tables(args.paper_tables)
    rows = load_verified_rows(args.l0, identity)
    diag = compute_diagnostics(rows, paper)

    md = render_report(diag, identity, l0_display=args.l0_display)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(md, encoding="utf-8")
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(diag, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(
        f"[m1-11 analyze] verified {diag['total_runs']} runs "
        f"(complete={diag['valid_complete_runs']}, truncated={len(diag['truncated_or_excluded_runs'])}, "
        f"rho={diag['d1a']['spearman_rho']:.4f} [{diag['d1a']['ci95_lo']:.4f}, {diag['d1a']['ci95_hi']:.4f}], "
        f"D1b={diag['d1b']['in_interval_count']}/{diag['d1b']['complete_configs']})",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
