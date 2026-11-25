"""Structural diagnostics for FSP-BPM&LB&T instances and GeneratorSpec v0 batches.

Computes purely structural & statistical properties without using Table 6 / Table 8
heuristic outcomes to tune or back-fit generator parameters:
- Quantity & load distributions + structural lower bounds (shortest-path relaxed)
- Empirical vs nominal skip rates (with Wilson 95% CIs, z-scores, rejection counts)
- Batch insertion position distributions & within-instance misalignment spread
- Route length & discrete processing time distributions
- Transport matrix symmetry, off-diagonal histogram, and triangle inequality audit
- Controlled 3-mode comparison of tt_triangle_inequality: none vs reject vs shortest_path_closure
- Byte size & ding-m0 byte_bound headroom against 32 MiB ABS_CAP
- Exact digest duplicate check & job-renumbering isomorphism check
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Any, Sequence

from .core import (
    ABS_CAP_BYTES,
    GeneratedInstance,
    count_triangle_violations,
    floyd_warshall_closure,
    generate_batch,
)
from .spec import (
    DING_27_CONFIGS,
    GeneratorSpec,
    InstanceConfig,
    canonical_jcs,
    ding_replica_v0,
)


def _mean(xs: Sequence[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def _std(xs: Sequence[float], ddof: int = 0) -> float:
    n = len(xs)
    if n <= ddof:
        return 0.0
    m = _mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (n - ddof))


def _wilson_ci_95(k: int, n: int) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 0.0)
    z = 1.959963984540054
    p = k / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def inspect_transport_matrix(
    order: Sequence[str],
    matrix: Sequence[Sequence[int]],
) -> dict[str, Any]:
    """Audit symmetry, diagonal, off-diagonal distribution, and triangle inequality."""
    n = len(matrix)
    diag_zero = all(matrix[i][i] == 0 for i in range(n))
    symmetric = all(matrix[i][j] == matrix[j][i] for i in range(n) for j in range(i + 1, n))

    offdiag: list[int] = []
    if symmetric:
        for i in range(n):
            for j in range(i + 1, n):
                offdiag.append(matrix[i][j])
    else:
        for i in range(n):
            for j in range(n):
                if i != j:
                    offdiag.append(matrix[i][j])

    triples_1hop, pairs_1hop = count_triangle_violations(matrix)
    closed, closure_edits = floyd_warshall_closure(matrix)

    violating_pairs_detail: list[dict[str, Any]] = []
    max_saving = 0
    for i in range(n):
        j_start = i + 1 if symmetric else 0
        for j in range(j_start, n):
            if i == j:
                continue
            direct = matrix[i][j]
            sp = closed[i][j]
            if direct > sp:
                saving = direct - sp
                max_saving = max(max_saving, saving)
                witnesses = [
                    order[k]
                    for k in range(n)
                    if k != i and k != j and matrix[i][k] + matrix[k][j] < direct
                ]
                violating_pairs_detail.append(
                    {
                        "pair": [order[i], order[j]],
                        "indices": [i, j],
                        "direct_ticks": direct,
                        "shortest_path_ticks": sp,
                        "saving_ticks": saving,
                        "one_hop_witnesses": witnesses,
                    }
                )

    total_pairs = (n * (n - 1) // 2) if symmetric else (n * (n - 1))
    total_triples = n * (n - 1) * (n - 2)
    hist = Counter(offdiag)

    return {
        "num_nodes": n,
        "symmetric": symmetric,
        "diag_zero": diag_zero,
        "min_offdiag_ticks": min(offdiag) if offdiag else 0,
        "max_offdiag_ticks": max(offdiag) if offdiag else 0,
        "mean_offdiag_ticks": round(_mean(offdiag), 6),
        "std_offdiag_ticks": round(_std(offdiag), 6),
        "offdiag_count": len(offdiag),
        "offdiag_histogram": {str(k): hist[k] for k in sorted(hist)},
        "total_pairs": total_pairs,
        "total_ordered_triples": total_triples,
        "violating_ordered_triples": triples_1hop,
        "violating_pairs_1hop": pairs_1hop,
        "violating_pairs_shortest_path": len(violating_pairs_detail),
        "pair_violation_rate": round(len(violating_pairs_detail) / total_pairs, 6) if total_pairs else 0.0,
        "triple_violation_rate": round(triples_1hop / total_triples, 6) if total_triples else 0.0,
        "closure_entries_changed": closure_edits,
        "max_shortcut_saving_ticks": max_saving,
        "violating_pairs_detail": violating_pairs_detail,
    }


def job_isomorphism_hash(instance: dict[str, Any]) -> str:
    """Canonical SHA-256 invariant under arbitrary renumbering/permutation of jobs.

    Preserves machines, robot, transport order/matrix, and the multiset of
    (qty, [(machine, p), ...]) job routes while stripping job & op IDs.
    """
    job_sigs = sorted(
        [
            [j["qty"], [[o["machine"], o["p"]] for o in j["route"]]]
            for j in instance["jobs"]
        ]
    )
    payload = {
        "time_unit": instance["time_unit"],
        "machines": instance["machines"],
        "robot": instance["robot"],
        "transport": instance["transport"],
        "jobs_multiset": job_sigs,
    }
    return "sha256:" + hashlib.sha256(canonical_jcs(payload)).hexdigest()


def structural_multiset_hash(instance: dict[str, Any]) -> str:
    """Coarser structural fingerprint invariant under both job & machine relabeling."""
    mat = instance["transport"]["matrix"]
    n = len(mat)
    offdiag_sorted = sorted(mat[i][j] for i in range(n) for j in range(n) if i != j)
    qty_sorted = sorted(j["qty"] for j in instance["jobs"])
    len_sorted = sorted(len(j["route"]) for j in instance["jobs"])
    p_sorted = sorted(o["p"] for j in instance["jobs"] for o in j["route"])
    payload = {
        "n_machines": n,
        "offdiag": offdiag_sorted,
        "qtys": qty_sorted,
        "route_lens": len_sorted,
        "ops_p": p_sorted,
    }
    return "sha256:" + hashlib.sha256(canonical_jcs(payload)).hexdigest()


def compute_structural_lower_bounds(instance: dict[str, Any]) -> dict[str, Any]:
    """Compute conservative structural lower bounds (shortest-path relaxed for non-metric TT).

    All bounds are safe under ding-m0 `per_trip` (and therefore also under `per_unit_at_batch`
    since qty >= 1 never decreases transport time). Returned in ticks (0.1 min).
    """
    machines = {m["id"]: m for m in instance["machines"]}
    buf = next(m["id"] for m in instance["machines"] if m["kind"] == "buffer")
    batch_ms = [m for m in instance["machines"] if m["kind"] == "batch"]
    order_idx = {mid: i for i, mid in enumerate(instance["transport"]["order"])}
    mat = instance["transport"]["matrix"]
    sp, _ = floyd_warshall_closure(mat)

    # 1. Batch lower bound: 15 * ceil(Q / c) when single batch machine and uniform batch op p
    total_qty = sum(j["qty"] for j in instance["jobs"])
    lb_batch: int | None = None
    if len(batch_ms) == 1:
        bm = batch_ms[0]
        bm_id = bm["id"]
        bm_cap = bm["capacity"]
        batch_ops_p = [
            o["p"]
            for j in instance["jobs"]
            for o in j["route"]
            if o["machine"] == bm_id
        ]
        # Safe if every job has >= 1 batch op on the single batch machine
        if all(any(o["machine"] == bm_id for o in j["route"]) for j in instance["jobs"]) and batch_ops_p:
            min_bp = min(batch_ops_p)
            min_batches = math.ceil(total_qty / bm_cap)
            lb_batch = min_batches * min_bp

    # 2. Max discrete machine total processing load
    disc_load: dict[str, int] = {m["id"]: 0 for m in instance["machines"] if m["kind"] == "discrete"}
    for j in instance["jobs"]:
        for o in j["route"]:
            if o["machine"] in disc_load:
                disc_load[o["machine"]] += o["p"]
    lb_discrete = max(disc_load.values()) if disc_load else 0

    # 3. Single-job longest chain & 4. Robot mandatory transport sum (shortest-path relaxed)
    max_job_chain = 0
    robot_sp_sum = 0
    robot_direct_sum = 0
    for j in instance["jobs"]:
        chain = 0
        cur_loc = buf
        for o in j["route"]:
            dst = o["machine"]
            if dst != cur_loc:
                sp_d = sp[order_idx[cur_loc]][order_idx[dst]]
                dir_d = mat[order_idx[cur_loc]][order_idx[dst]]
                chain += sp_d
                robot_sp_sum += sp_d
                robot_direct_sum += dir_d
                cur_loc = dst
            chain += o["p"]
        if chain > max_job_chain:
            max_job_chain = chain

    candidates = [lb_discrete, max_job_chain, robot_sp_sum]
    if lb_batch is not None:
        candidates.append(lb_batch)
    lb_max = max(candidates)
    return {
        "total_real_qty": total_qty,
        "lb_batch_ticks": lb_batch,
        "lb_discrete_machine_ticks": lb_discrete,
        "lb_single_job_chain_ticks": max_job_chain,
        "lb_robot_transport_sp_ticks": robot_sp_sum,
        "lb_robot_transport_direct_ticks": robot_direct_sum,
        "lb_robot_metric_gap_ticks": robot_direct_sum - robot_sp_sum,
        "lb_max_ticks": lb_max,
        "lb_max_min": round(lb_max / 10.0, 2),
    }


def diagnose_instance(
    instance: dict[str, Any],
    *,
    stratum: dict[str, int] | None = None,
    provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute full structural diagnostics for one `instance@3` object."""
    raw = canonical_jcs(instance)
    inst_digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    machines = {m["id"]: m for m in instance["machines"]}
    kinds = {m["id"]: m["kind"] for m in instance["machines"]}

    qtys = [j["qty"] for j in instance["jobs"]]
    odd_qtys = sum(1 for q in qtys if q % 2 == 1)

    route_lens: list[int] = []
    discrete_counts: list[int] = []
    batch_counts: list[int] = []
    buffer_counts: list[int] = []
    discrete_ps: list[int] = []
    batch_ps: list[int] = []
    batch_slots: list[int] = []
    batch_norm_positions: list[float] = []
    consecutive_same_machine = 0

    for j in instance["jobs"]:
        route = j["route"]
        route_lens.append(len(route))
        non_buf = [o for o in route if kinds[o["machine"]] != "buffer"]
        n_disc = sum(1 for o in route if kinds[o["machine"]] == "discrete")
        n_bat = sum(1 for o in route if kinds[o["machine"]] == "batch")
        n_buf = sum(1 for o in route if kinds[o["machine"]] == "buffer")
        discrete_counts.append(n_disc)
        batch_counts.append(n_bat)
        buffer_counts.append(n_buf)

        for idx, o in enumerate(route):
            k = kinds[o["machine"]]
            if k == "discrete":
                discrete_ps.append(o["p"])
            elif k == "batch":
                batch_ps.append(o["p"])
            if idx > 0 and route[idx - 1]["machine"] == o["machine"]:
                consecutive_same_machine += 1

        for idx_nb, o in enumerate(non_buf):
            if kinds[o["machine"]] == "batch":
                batch_slots.append(idx_nb)
                if n_disc > 0:
                    batch_norm_positions.append(idx_nb / n_disc)

    L_total = sum(route_lens)
    B_total = sum(batch_counts)
    byte_bound = 512 * (3 * L_total + 4 * B_total) + 65536
    tt_info = inspect_transport_matrix(instance["transport"]["order"], instance["transport"]["matrix"])
    lbs = compute_structural_lower_bounds(instance)

    at_slot_0 = sum(1 for s in batch_slots if s == 0)
    at_last_slot = sum(
        1
        for j, s in zip(instance["jobs"], batch_slots)
        if s == sum(1 for o in j["route"] if kinds[o["machine"]] == "discrete")
    )

    out: dict[str, Any] = {
        "instance_digest": inst_digest,
        "job_iso_hash": job_isomorphism_hash(instance),
        "structural_multiset_hash": structural_multiset_hash(instance),
        "stratum": stratum,
        "n_jobs": len(instance["jobs"]),
        "n_machines_total": len(instance["machines"]),
        "n_discrete_machines": sum(1 for m in instance["machines"] if m["kind"] == "discrete"),
        "n_batch_machines": sum(1 for m in instance["machines"] if m["kind"] == "batch"),
        "bytes": len(raw),
        "L_ops": L_total,
        "B_ops": B_total,
        "byte_bound": byte_bound,
        "byte_bound_ratio_of_abs_cap": round(byte_bound / ABS_CAP_BYTES, 6),
        "qty": {
            "total": sum(qtys),
            "min": min(qtys),
            "max": max(qtys),
            "mean": round(_mean(qtys), 4),
            "std": round(_std(qtys), 4),
            "odd_count": odd_qtys,
            "odd_fraction": round(odd_qtys / len(qtys), 4),
            "histogram": {str(k): qtys.count(k) for k in sorted(set(qtys))},
        },
        "route": {
            "len_min": min(route_lens),
            "len_mean": round(_mean(route_lens), 4),
            "len_max": max(route_lens),
            "discrete_ops_total": sum(discrete_counts),
            "batch_ops_total": B_total,
            "buffer_ops_total": sum(buffer_counts),
            "consecutive_same_machine_ops": consecutive_same_machine,
        },
        "processing_time": {
            "discrete_min_ticks": min(discrete_ps) if discrete_ps else 0,
            "discrete_max_ticks": max(discrete_ps) if discrete_ps else 0,
            "discrete_mean_ticks": round(_mean(discrete_ps), 4),
            "discrete_std_ticks": round(_std(discrete_ps), 4),
            "batch_ticks_unique": sorted(set(batch_ps)),
        },
        "batch_position": {
            "slots": batch_slots,
            "at_slot_0_count": at_slot_0,
            "at_last_slot_count": at_last_slot,
            "norm_pos_mean": round(_mean(batch_norm_positions), 4),
            "norm_pos_std": round(_std(batch_norm_positions), 4),
        },
        "transport": {k: v for k, v in tt_info.items() if k != "violating_pairs_detail"},
        "structural_lower_bounds": lbs,
    }
    if provenance is not None:
        out["skip_stats"] = provenance.get("skip_stats")
        out["tt_stats"] = provenance.get("tt_stats")
    return out


def diagnose_batch(items: Sequence[GeneratedInstance]) -> dict[str, Any]:
    """Aggregate structural diagnostics across a batch of GeneratedInstance objects."""
    per_instance: list[dict[str, Any]] = []
    qty_counter: Counter[int] = Counter()
    all_discrete_ps: list[int] = []
    all_batch_norm_pos: list[float] = []
    within_inst_pos_stds: list[float] = []
    total_jobs = 0
    total_odd_jobs = 0
    total_at_slot_0 = 0
    total_at_last_slot = 0
    expected_slot_0_sum = 0.0
    quartile_counts = [0, 0, 0, 0]

    skip_by_L: dict[int, dict[str, int]] = defaultdict(
        lambda: {
            "instances": 0,
            "possible_discrete_ops": 0,
            "skipped_discrete_ops": 0,
            "skip_job_rejections": 0,
            "skip_loop_rejections": 0,
            "empty_loops_observed": 0,
            "nominal_skip_bps": 0,
        }
    )
    route_by_mL: dict[str, list[int]] = defaultdict(list)
    tt_by_m: dict[int, dict[str, Any]] = defaultdict(
        lambda: {
            "instances": 0,
            "instances_with_violation": 0,
            "total_pairs": 0,
            "violating_pairs": 0,
            "total_triples": 0,
            "violating_triples": 0,
            "offdiag_hist": Counter(),
            "offdiag_values": [],
            "tt_rejections": [],
            "tt_closure_edits": [],
        }
    )

    digests: list[str] = []
    iso_hashes: list[str] = []
    multiset_hashes: list[str] = []
    raw_bytes_list: list[int] = []
    byte_bounds_list: list[int] = []
    load_by_n: dict[int, list[int]] = defaultdict(list)

    for item in items:
        inst = item.instance
        cfg = item.config
        diag = diagnose_instance(inst, stratum=cfg.to_dict(), provenance=item.provenance)
        per_instance.append(diag)

        digests.append(diag["instance_digest"])
        iso_hashes.append(diag["job_iso_hash"])
        multiset_hashes.append(diag["structural_multiset_hash"])
        raw_bytes_list.append(diag["bytes"])
        byte_bounds_list.append(diag["byte_bound"])
        load_by_n[cfg.n].append(diag["qty"]["total"])

        kinds = {m["id"]: m["kind"] for m in inst["machines"]}
        for j in inst["jobs"]:
            total_jobs += 1
            qty_counter[j["qty"]] += 1
            if j["qty"] % 2 == 1:
                total_odd_jobs += 1
            route_by_mL[f"m{cfg.m}_L{cfg.L}"].append(len(j["route"]))
            n_disc = sum(1 for o in j["route"] if kinds[o["machine"]] == "discrete")
            expected_slot_0_sum += 1.0 / (n_disc + 1)
            for o in j["route"]:
                if kinds[o["machine"]] == "discrete":
                    all_discrete_ps.append(o["p"])

        total_at_slot_0 += diag["batch_position"]["at_slot_0_count"]
        total_at_last_slot += diag["batch_position"]["at_last_slot_count"]
        within_inst_pos_stds.append(diag["batch_position"]["norm_pos_std"])

        for j in inst["jobs"]:
            non_buf = [o for o in j["route"] if kinds[o["machine"]] != "buffer"]
            n_disc = sum(1 for o in non_buf if kinds[o["machine"]] == "discrete")
            for idx_nb, o in enumerate(non_buf):
                if kinds[o["machine"]] == "batch" and n_disc > 0:
                    np_val = idx_nb / n_disc
                    all_batch_norm_pos.append(np_val)
                    q_idx = min(3, int(np_val * 4.0))
                    quartile_counts[q_idx] += 1

        sk = item.provenance["skip_stats"]
        bucket = skip_by_L[cfg.L]
        bucket["instances"] += 1
        bucket["possible_discrete_ops"] += sk["possible_discrete_ops"]
        bucket["skipped_discrete_ops"] += sk["skipped_discrete_ops"]
        bucket["skip_job_rejections"] += sk["skip_job_rejections"]
        bucket["skip_loop_rejections"] += sk["skip_loop_rejections"]
        bucket["empty_loops_observed"] += sk["empty_loops_observed"]
        bucket["nominal_skip_bps"] = sk["nominal_skip_bps"]

        tt_m = tt_by_m[cfg.m]
        tt_i = diag["transport"]
        tt_m["instances"] += 1
        if tt_i["violating_pairs_shortest_path"] > 0:
            tt_m["instances_with_violation"] += 1
        tt_m["total_pairs"] += tt_i["total_pairs"]
        tt_m["violating_pairs"] += tt_i["violating_pairs_shortest_path"]
        tt_m["total_triples"] += tt_i["total_ordered_triples"]
        tt_m["violating_triples"] += tt_i["violating_ordered_triples"]
        for k_str, cnt in tt_i["offdiag_histogram"].items():
            k_int = int(k_str)
            tt_m["offdiag_hist"][k_int] += cnt
            tt_m["offdiag_values"].extend([k_int] * cnt)
        tt_m["tt_rejections"].append(item.provenance["tt_stats"]["tt_rejections"])
        tt_m["tt_closure_edits"].append(item.provenance["tt_stats"]["tt_closure_edits"])

    # Summarize skip by L
    skip_summary: dict[str, Any] = {}
    for L_val in sorted(skip_by_L):
        b = skip_by_L[L_val]
        poss = b["possible_discrete_ops"]
        skp = b["skipped_discrete_ops"]
        nom = b["nominal_skip_bps"] / 10_000.0
        emp = skp / poss if poss else 0.0
        lo, hi = _wilson_ci_95(skp, poss)
        if 0.0 < nom < 1.0 and poss > 0:
            se = math.sqrt(nom * (1.0 - nom) / poss)
            z = (emp - nom) / se
        else:
            z = 0.0
        skip_summary[str(L_val)] = {
            "instances": b["instances"],
            "nominal_rate": nom,
            "possible_discrete_ops": poss,
            "skipped_discrete_ops": skp,
            "empirical_rate": round(emp, 6),
            "wilson_95_ci": [round(lo, 6), round(hi, 6)],
            "z_score": round(z, 3),
            "nominal_within_95_ci": lo <= nom <= hi if nom > 0 else skp == 0,
            "skip_job_rejections": b["skip_job_rejections"],
            "skip_loop_rejections": b["skip_loop_rejections"],
            "empty_loops_observed": b["empty_loops_observed"],
        }

    # Summarize transport matrix across all m and per m
    all_offdiag_vals: list[int] = []
    all_offdiag_hist: Counter[int] = Counter()
    total_pairs_all = 0
    viol_pairs_all = 0
    total_triples_all = 0
    viol_triples_all = 0
    inst_with_viol_all = 0
    tt_summary_by_m: dict[str, Any] = {}
    for m_val in sorted(tt_by_m):
        tm = tt_by_m[m_val]
        all_offdiag_vals.extend(tm["offdiag_values"])
        all_offdiag_hist.update(tm["offdiag_hist"])
        total_pairs_all += tm["total_pairs"]
        viol_pairs_all += tm["violating_pairs"]
        total_triples_all += tm["total_triples"]
        viol_triples_all += tm["violating_triples"]
        inst_with_viol_all += tm["instances_with_violation"]
        tot_off = sum(tm["offdiag_hist"].values())
        tt_summary_by_m[str(m_val)] = {
            "instances": tm["instances"],
            "instances_with_violation": tm["instances_with_violation"],
            "pair_violation_rate": round(tm["violating_pairs"] / tm["total_pairs"], 6) if tm["total_pairs"] else 0.0,
            "triple_violation_rate": round(tm["violating_triples"] / tm["total_triples"], 6) if tm["total_triples"] else 0.0,
            "mean_offdiag_ticks": round(_mean(tm["offdiag_values"]), 4),
            "std_offdiag_ticks": round(_std(tm["offdiag_values"]), 4),
            "offdiag_histogram": {str(k): tm["offdiag_hist"][k] for k in sorted(tm["offdiag_hist"])},
            "offdiag_proportions": {
                str(k): round(tm["offdiag_hist"][k] / tot_off, 4) for k in sorted(tm["offdiag_hist"])
            },
            "tt_rejections_mean": round(_mean(tm["tt_rejections"]), 2),
            "tt_rejections_max": max(tm["tt_rejections"]) if tm["tt_rejections"] else 0,
            "tt_closure_edits_mean": round(_mean(tm["tt_closure_edits"]), 2),
            "tt_closure_edits_total": sum(tm["tt_closure_edits"]),
        }

    # Route lengths by (m, L)
    route_summary_by_mL = {
        key: {
            "jobs": len(vals),
            "min": min(vals),
            "mean": round(_mean(vals), 3),
            "max": max(vals),
        }
        for key, vals in sorted(route_by_mL.items())
    }

    # Duplicates & isomorphism
    dup_digests = [d for d, c in Counter(digests).items() if c > 1]
    dup_iso = [h for h, c in Counter(iso_hashes).items() if c > 1]
    dup_multiset = [h for h, c in Counter(multiset_hashes).items() if c > 1]

    all_qtys_flat = [q for q, cnt in qty_counter.items() for _ in range(cnt)]
    tot_off_all = sum(all_offdiag_hist.values())

    return {
        "n_instances": len(items),
        "n_total_jobs": total_jobs,
        "qty_and_load": {
            "qty_histogram": {str(k): qty_counter[k] for k in sorted(qty_counter)},
            "qty_mean": round(_mean(all_qtys_flat), 4),
            "qty_std": round(_std(all_qtys_flat), 4),
            "odd_qty_jobs": total_odd_jobs,
            "odd_qty_fraction": round(total_odd_jobs / total_jobs, 4) if total_jobs else 0.0,
            "total_load_Q_by_n": {
                str(n_val): {
                    "instances": len(qs),
                    "min": min(qs),
                    "mean": round(_mean(qs), 3),
                    "max": max(qs),
                }
                for n_val, qs in sorted(load_by_n.items())
            },
        },
        "skip_rates_by_L": skip_summary,
        "batch_position": {
            "total_batch_ops": len(all_batch_norm_pos),
            "at_slot_0_count": total_at_slot_0,
            "at_slot_0_rate": round(total_at_slot_0 / total_jobs, 4) if total_jobs else 0.0,
            "expected_slot_0_rate_uniform": round(expected_slot_0_sum / total_jobs, 4) if total_jobs else 0.0,
            "at_last_slot_count": total_at_last_slot,
            "at_last_slot_rate": round(total_at_last_slot / total_jobs, 4) if total_jobs else 0.0,
            "norm_pos_mean": round(_mean(all_batch_norm_pos), 4),
            "norm_pos_std": round(_std(all_batch_norm_pos), 4),
            "quartile_counts": quartile_counts,
            "within_instance_pos_std_mean": round(_mean(within_inst_pos_stds), 4),
        },
        "route_and_processing_time": {
            "route_length_by_mL": route_summary_by_mL,
            "discrete_p_count": len(all_discrete_ps),
            "discrete_p_min_ticks": min(all_discrete_ps) if all_discrete_ps else 0,
            "discrete_p_max_ticks": max(all_discrete_ps) if all_discrete_ps else 0,
            "discrete_p_mean_ticks": round(_mean(all_discrete_ps), 4),
            "discrete_p_std_ticks": round(_std(all_discrete_ps), 4),
            "all_buffer_ops_zero": all(d["route"]["buffer_ops_total"] == 0 for d in per_instance),
        },
        "transport_matrix": {
            "all_symmetric": all(d["transport"]["symmetric"] for d in per_instance),
            "all_diag_zero": all(d["transport"]["diag_zero"] for d in per_instance),
            "all_offdiag_positive": all(d["transport"]["min_offdiag_ticks"] >= 1 for d in per_instance),
            "instances_with_triangle_violation": inst_with_viol_all,
            "fraction_instances_with_violation": round(inst_with_viol_all / len(items), 4) if items else 0.0,
            "total_pairs": total_pairs_all,
            "violating_pairs": viol_pairs_all,
            "pair_violation_rate": round(viol_pairs_all / total_pairs_all, 6) if total_pairs_all else 0.0,
            "triple_violation_rate": round(viol_triples_all / total_triples_all, 6) if total_triples_all else 0.0,
            "offdiag_mean_ticks": round(_mean(all_offdiag_vals), 4),
            "offdiag_std_ticks": round(_std(all_offdiag_vals), 4),
            "offdiag_histogram": {str(k): all_offdiag_hist[k] for k in sorted(all_offdiag_hist)},
            "offdiag_proportions": {
                str(k): round(all_offdiag_hist[k] / tot_off_all, 4) for k in sorted(all_offdiag_hist)
            },
            "by_m": tt_summary_by_m,
        },
        "byte_bounds": {
            "raw_bytes_min": min(raw_bytes_list) if raw_bytes_list else 0,
            "raw_bytes_mean": round(_mean(raw_bytes_list), 1),
            "raw_bytes_max": max(raw_bytes_list) if raw_bytes_list else 0,
            "byte_bound_min": min(byte_bounds_list) if byte_bounds_list else 0,
            "byte_bound_mean": round(_mean(byte_bounds_list), 1),
            "byte_bound_max": max(byte_bounds_list) if byte_bounds_list else 0,
            "abs_cap_bytes": ABS_CAP_BYTES,
            "max_ratio_of_abs_cap": round(max(byte_bounds_list) / ABS_CAP_BYTES, 6) if byte_bounds_list else 0.0,
            "all_within_abs_cap": all(b <= ABS_CAP_BYTES for b in byte_bounds_list),
        },
        "duplicates_and_isomorphism": {
            "exact_unique_digests": len(set(digests)),
            "exact_duplicate_digests": dup_digests,
            "unique_job_iso_hashes": len(set(iso_hashes)),
            "duplicate_job_iso_hashes": dup_iso,
            "unique_structural_multiset_hashes": len(set(multiset_hashes)),
            "duplicate_structural_multiset_hashes": dup_multiset,
        },
        "per_instance": per_instance,
    }


def compare_tt_triangle_modes(
    base_spec: GeneratorSpec | None = None,
    *,
    configs: Sequence[InstanceConfig] = DING_27_CONFIGS,
    seeds: Sequence[int] = (0, 1),
    namespace: str = "dev",
) -> dict[str, Any]:
    """Controlled comparison of tt_triangle_inequality: none vs reject vs shortest_path_closure.

    Verifies Common Random Numbers (CRN) invariance: jobs/routes/qty/tp remain byte-identical
    across all 3 modes while only the transport matrix changes.
    """
    if base_spec is None:
        base_spec = ding_replica_v0()

    modes = ("none", "reject", "shortest_path_closure")
    batches: dict[str, list[GeneratedInstance]] = {}
    mode_summaries: dict[str, Any] = {}

    for mode in modes:
        spec_m = replace(
            base_spec,
            spec_id=f"{base_spec.spec_id}-tt-{mode}",
            transport=replace(base_spec.transport, triangle_inequality=mode),
        )
        batch = generate_batch(spec_m, configs=configs, seeds=seeds, namespace=namespace)
        batches[mode] = batch
        diag = diagnose_batch(batch)
        mode_summaries[mode] = {
            "spec_digest": spec_m.digest(),
            "transport_matrix": diag["transport_matrix"],
            "lb_robot_metric_gap_sum_ticks": sum(
                d["structural_lower_bounds"]["lb_robot_metric_gap_ticks"] for d in diag["per_instance"]
            ),
        }

    # Verify CRN invariance: non-transport fields identical across all 3 modes
    crn_identical_jobs = True
    for idx in range(len(batches["none"])):
        ref_jobs = batches["none"][idx].instance["jobs"]
        ref_machines = batches["none"][idx].instance["machines"]
        for mode in ("reject", "shortest_path_closure"):
            if (
                batches[mode][idx].instance["jobs"] != ref_jobs
                or batches[mode][idx].instance["machines"] != ref_machines
            ):
                crn_identical_jobs = False
                break

    return {
        "n_instances_per_mode": len(batches["none"]),
        "crn_non_tt_fields_identical": crn_identical_jobs,
        "modes": mode_summaries,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run WP11 structural diagnostics on ding-replica v0 batch.")
    parser.add_argument("--seeds", type=int, nargs="+", default=[0, 1], help="Master seeds per config.")
    parser.add_argument("--namespace", default="dev", help="Seed namespace.")
    parser.add_argument("--out-json", type=Path, default=None, help="Optional path to write JSON diagnostics.")
    parser.add_argument("--include-per-instance", action="store_true", help="Include per-instance array in output.")
    args = parser.parse_args(argv)

    spec = ding_replica_v0()
    batch = generate_batch(spec, configs=DING_27_CONFIGS, seeds=args.seeds, namespace=args.namespace)
    diag = diagnose_batch(batch)
    tt_cmp = compare_tt_triangle_modes(spec, configs=DING_27_CONFIGS, seeds=args.seeds, namespace=args.namespace)

    report = {
        "generator_spec_id": spec.spec_id,
        "generator_spec_digest": spec.digest(),
        "namespace": args.namespace,
        "seeds": list(args.seeds),
        "summary": {k: v for k, v in diag.items() if k != "per_instance"},
        "tt_triangle_inequality_comparison": tt_cmp,
    }
    if args.include_per_instance:
        report["per_instance"] = diag["per_instance"]

    text = json.dumps(report, sort_keys=True, indent=2) + "\n"
    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(text, encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
