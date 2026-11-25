"""Canonical `fsp-bpm-lb-t/instance@3` generator and draft catalog builder."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from .rng import SHA256CounterRNG, build_substreams, derive_substream_seed
from .spec import (
    DING_27_CONFIGS,
    GeneratorSpec,
    ID_RE,
    InstanceConfig,
    canonical_digest,
    canonical_jcs,
    validate_spec,
)

ABS_CAP_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True)
class GeneratedInstance:
    """Result of generating one canonical instance@3 object plus separate provenance."""

    config: InstanceConfig
    seed: int
    namespace: str
    instance: dict[str, Any]
    raw_bytes: bytes
    digest: str
    provenance: dict[str, Any]


def count_triangle_violations(matrix: Sequence[Sequence[int]]) -> tuple[int, int]:
    """Return (violating_ordered_triples, violating_undirected_or_directed_pairs).

    A triple (i, j, k) with distinct i, j, k violates the triangle inequality when
    matrix[i][j] > matrix[i][k] + matrix[k][j].
    For symmetric matrices, pair count counts unordered pairs {i, j}; for asymmetric
    matrices, ordered pairs (i, j).
    """
    n = len(matrix)
    symmetric = all(matrix[i][j] == matrix[j][i] for i in range(n) for j in range(i + 1, n))
    triples = 0
    bad_pairs: set[tuple[int, int]] = set()
    for i in range(n):
        row_i = matrix[i]
        for j in range(n):
            if i == j:
                continue
            dij = row_i[j]
            for k in range(n):
                if k == i or k == j:
                    continue
                if dij > row_i[k] + matrix[k][j]:
                    triples += 1
                    pair = (min(i, j), max(i, j)) if symmetric else (i, j)
                    bad_pairs.add(pair)
    return triples, len(bad_pairs)


def floyd_warshall_closure(matrix: Sequence[Sequence[int]]) -> tuple[list[list[int]], int]:
    """Compute shortest-path metric closure of an integer distance matrix.

    Returns (closed_matrix, num_entries_changed). Preserves zero diagonal,
    symmetry, and positive off-diagonal ticks (>= 1).
    """
    n = len(matrix)
    dist = [list(row) for row in matrix]
    for k in range(n):
        dk = dist[k]
        for i in range(n):
            dik = dist[i][k]
            di = dist[i]
            for j in range(n):
                cand = dik + dk[j]
                if cand < di[j]:
                    di[j] = cand
    changed = sum(
        1
        for i in range(n)
        for j in range(n)
        if dist[i][j] != matrix[i][j]
    )
    return dist, changed


def _draw_tick_value(
    rng: SHA256CounterRNG,
    min_ticks: int,
    max_ticks: int,
    resolution_ticks: int,
    distribution: str,
) -> int:
    if distribution == "discrete_uniform_ticks":
        steps = (max_ticks - min_ticks) // resolution_ticks
        return min_ticks + rng.rand_below(steps + 1) * resolution_ticks
    if distribution == "continuous_round_half_even":
        return rng.continuous_quantized_ticks(
            min_ticks, max_ticks, resolution_ticks=resolution_ticks, rounding="half_even"
        )
    if distribution == "continuous_round_half_up":
        return rng.continuous_quantized_ticks(
            min_ticks, max_ticks, resolution_ticks=resolution_ticks, rounding="half_up"
        )
    raise ValueError(f"unsupported tick distribution: {distribution!r}")


def _draw_raw_tt(rng: SHA256CounterRNG, num_nodes: int, spec: GeneratorSpec) -> list[list[int]]:
    tr = spec.transport
    mat = [[0] * num_nodes for _ in range(num_nodes)]
    if tr.symmetric:
        for i in range(num_nodes):
            for j in range(i + 1, num_nodes):
                val = _draw_tick_value(rng, tr.min_ticks, tr.max_ticks, tr.resolution_ticks, tr.distribution)
                val = max(val, tr.min_offdiag_ticks)
                mat[i][j] = val
                mat[j][i] = val
    else:
        for i in range(num_nodes):
            for j in range(num_nodes):
                if i == j:
                    continue
                val = _draw_tick_value(rng, tr.min_ticks, tr.max_ticks, tr.resolution_ticks, tr.distribution)
                mat[i][j] = max(val, tr.min_offdiag_ticks)
    return mat


def _generate_transport_matrix(
    tt_rng: SHA256CounterRNG,
    num_nodes: int,
    spec: GeneratorSpec,
) -> tuple[list[list[int]], dict[str, Any]]:
    tr = spec.transport
    mode = tr.triangle_inequality
    if mode == "none":
        mat = _draw_raw_tt(tt_rng, num_nodes, spec)
        raw_triples, raw_pairs = count_triangle_violations(mat)
        return mat, {
            "tt_mode": mode,
            "tt_rejections": 0,
            "tt_closure_edits": 0,
            "raw_tt_violating_triples": raw_triples,
            "raw_tt_violating_pairs": raw_pairs,
            "final_tt_violating_triples": raw_triples,
            "final_tt_violating_pairs": raw_pairs,
        }

    if mode == "reject":
        first_raw_triples = 0
        first_raw_pairs = 0
        for attempt in range(tr.reject_max_attempts):
            mat = _draw_raw_tt(tt_rng, num_nodes, spec)
            triples, pairs = count_triangle_violations(mat)
            if attempt == 0:
                first_raw_triples = triples
                first_raw_pairs = pairs
            if triples == 0:
                return mat, {
                    "tt_mode": mode,
                    "tt_rejections": attempt,
                    "tt_closure_edits": 0,
                    "raw_tt_violating_triples": first_raw_triples,
                    "raw_tt_violating_pairs": first_raw_pairs,
                    "final_tt_violating_triples": 0,
                    "final_tt_violating_pairs": 0,
                }
        raise RuntimeError(
            f"tt_triangle_inequality='reject' failed to find a metric matrix within {tr.reject_max_attempts} attempts"
        )

    if mode == "shortest_path_closure":
        raw_mat = _draw_raw_tt(tt_rng, num_nodes, spec)
        raw_triples, raw_pairs = count_triangle_violations(raw_mat)
        closed, edits = floyd_warshall_closure(raw_mat)
        fin_triples, fin_pairs = count_triangle_violations(closed)
        assert fin_triples == 0
        return closed, {
            "tt_mode": mode,
            "tt_rejections": 0,
            "tt_closure_edits": edits,
            "raw_tt_violating_triples": raw_triples,
            "raw_tt_violating_pairs": raw_pairs,
            "final_tt_violating_triples": fin_triples,
            "final_tt_violating_pairs": fin_pairs,
        }

    raise ValueError(f"unsupported triangle_inequality mode: {mode!r}")


def _resolve_machine_counts(spec: GeneratorSpec, config: InstanceConfig) -> tuple[int, int]:
    """Return (num_discrete_machines, num_batch_machines)."""
    nb = spec.topology.num_batch_machines
    if spec.topology.machine_count_convention == "m_processing_plus_separate_m0":
        nd = config.m - nb
    elif spec.topology.machine_count_convention == "m_includes_m0_and_batch":
        nd = config.m - 1 - nb
    else:
        raise ValueError(f"unsupported machine_count_convention: {spec.topology.machine_count_convention!r}")
    if nd < 1:
        raise ValueError(f"config m={config.m} leaves {nd} discrete machines (need >= 1)")
    return nd, nb


def _resolve_skip_rate_bps(spec: GeneratorSpec, L: int) -> int:
    if spec.skip.target == "none":
        return 0
    if spec.skip.rate_bps_override is not None:
        return spec.skip.rate_bps_override
    key = str(L)
    if key in spec.skip.rate_bps_by_L:
        return spec.skip.rate_bps_by_L[key]
    return 0


def _build_base_discrete_ops(
    route_rng: SHA256CounterRNG,
    spec: GeneratorSpec,
    discrete_ids: Sequence[str],
    n_jobs: int,
    L: int,
) -> list[list[tuple[int, str]]]:
    """Generate per-job list of (loop_idx, machine_id) discrete operations before skipping."""
    order_mode = spec.route.discrete_visit_order
    all_jobs: list[list[tuple[int, str]]] = []
    for j in range(n_jobs):
        job_rng = route_rng.fork(f"order.J{j + 1}")
        ops: list[tuple[int, str]] = []
        if order_mode == "sequential_per_loop":
            for lp in range(L):
                for mid in discrete_ids:
                    ops.append((lp, mid))
        elif order_mode == "random_per_loop":
            for lp in range(L):
                for mid in job_rng.shuffled(discrete_ids):
                    ops.append((lp, mid))
        elif order_mode == "random_job_fixed":
            perm = job_rng.shuffled(discrete_ids)
            for lp in range(L):
                for mid in perm:
                    ops.append((lp, mid))
        else:
            raise ValueError(f"unsupported discrete_visit_order: {order_mode!r}")
        all_jobs.append(ops)
    return all_jobs


def _apply_skip(
    skip_rng: SHA256CounterRNG,
    spec: GeneratorSpec,
    base_discrete: list[list[tuple[int, str]]],
    L: int,
) -> tuple[list[list[tuple[int, str]]], dict[str, int]]:
    """Apply G7 skipping to discrete operations, tracking rejection and empty-loop counts."""
    rate_bps = _resolve_skip_rate_bps(spec, L)
    n_jobs = len(base_discrete)
    total_possible = sum(len(ops) for ops in base_discrete)
    min_keep = spec.skip.min_discrete_ops_per_job if spec.skip.empty_discrete_job_policy != "allow_batch_only" else 0
    mode = spec.skip.sampling_mode
    policy = spec.skip.empty_discrete_job_policy
    loop_policy = spec.skip.empty_loop_policy

    if rate_bps == 0 or spec.skip.target == "none":
        return [list(ops) for ops in base_discrete], {
            "nominal_skip_bps": rate_bps,
            "possible_discrete_ops": total_possible,
            "skipped_discrete_ops": 0,
            "skip_job_rejections": 0,
            "skip_loop_rejections": 0,
            "empty_loops_observed": 0,
        }

    job_rejections = 0
    loop_rejections = 0
    kept_jobs: list[list[tuple[int, str]]] = []

    if mode == "bernoulli_per_op":
        for j_idx, ops in enumerate(base_discrete):
            j_rng = skip_rng.fork(f"J{j_idx + 1}")
            if loop_policy == "reject_and_resample_loop":
                chosen_ops: list[tuple[int, str]] = []
                for lp in range(L):
                    lp_ops = [op for op in ops if op[0] == lp]
                    lp_rng = j_rng.fork(f"L{lp}")
                    accepted_lp: list[tuple[int, str]] | None = None
                    for attempt in range(spec.skip.max_resample_attempts):
                        cand = [op for op in lp_ops if not lp_rng.bernoulli_bps(rate_bps)]
                        if len(cand) >= 1:
                            accepted_lp = cand
                            loop_rejections += attempt
                            break
                    if accepted_lp is None:
                        raise RuntimeError(f"empty_loop_policy resample exceeded {spec.skip.max_resample_attempts}")
                    chosen_ops.extend(accepted_lp)
                kept_jobs.append(chosen_ops)
            else:
                accepted: list[tuple[int, str]] | None = None
                for attempt in range(spec.skip.max_resample_attempts):
                    cand = [op for op in ops if not j_rng.bernoulli_bps(rate_bps)]
                    if len(cand) >= min_keep:
                        accepted = cand
                        job_rejections += attempt
                        break
                    if policy == "force_keep_one_random":
                        idx_keep = j_rng.rand_below(len(ops))
                        accepted = [ops[idx_keep]]
                        break
                    if policy == "allow_batch_only":
                        accepted = cand
                        break
                if accepted is None:
                    raise RuntimeError(f"skip resample exceeded {spec.skip.max_resample_attempts} attempts")
                kept_jobs.append(accepted)

    elif mode == "fixed_count_per_job":
        for j_idx, ops in enumerate(base_discrete):
            j_rng = skip_rng.fork(f"J{j_idx + 1}")
            k_skip = (len(ops) * rate_bps + 5_000) // 10_000
            max_skip = max(0, len(ops) - min_keep)
            k_skip = min(k_skip, max_skip)
            drop_set = set(j_rng.sample_indices(len(ops), k_skip))
            kept_jobs.append([op for idx, op in enumerate(ops) if idx not in drop_set])

    elif mode == "fixed_count_per_instance":
        flat: list[tuple[int, int]] = [
            (j_idx, op_idx)
            for j_idx, ops in enumerate(base_discrete)
            for op_idx in range(len(ops))
        ]
        k_skip = (len(flat) * rate_bps + 5_000) // 10_000
        max_total_skip = sum(max(0, len(ops) - min_keep) for ops in base_discrete)
        k_skip = min(k_skip, max_total_skip)
        accepted_jobs: list[list[tuple[int, str]]] | None = None
        for attempt in range(spec.skip.max_resample_attempts):
            drop_flat = set(skip_rng.sample_indices(len(flat), k_skip))
            per_job_drops: list[set[int]] = [set() for _ in range(n_jobs)]
            for f_idx in drop_flat:
                j_idx, op_idx = flat[f_idx]
                per_job_drops[j_idx].add(op_idx)
            cand_jobs = [
                [op for idx, op in enumerate(base_discrete[j_idx]) if idx not in per_job_drops[j_idx]]
                for j_idx in range(n_jobs)
            ]
            if all(len(c) >= min_keep for c in cand_jobs):
                accepted_jobs = cand_jobs
                job_rejections += attempt
                break
        if accepted_jobs is None:
            raise RuntimeError("fixed_count_per_instance resample exceeded max_resample_attempts")
        kept_jobs = accepted_jobs
    else:
        raise ValueError(f"unsupported skip sampling_mode: {mode!r}")

    empty_loops = 0
    for ops in kept_jobs:
        present_loops = {lp for lp, _ in ops}
        empty_loops += L - len(present_loops)

    kept_total = sum(len(ops) for ops in kept_jobs)
    return kept_jobs, {
        "nominal_skip_bps": rate_bps,
        "possible_discrete_ops": total_possible,
        "skipped_discrete_ops": total_possible - kept_total,
        "skip_job_rejections": job_rejections,
        "skip_loop_rejections": loop_rejections,
        "empty_loops_observed": empty_loops,
    }


def _choose_batch_slot(
    rng: SHA256CounterRNG,
    policy: str,
    discrete_ops: Sequence[tuple[int, str]],
    L: int,
) -> int:
    k = len(discrete_ops)
    if policy == "uniform_all_slots":
        return rng.rand_below(k + 1)
    if policy == "uniform_interior_slots":
        if k < 2:
            return rng.rand_below(k + 1)
        return 1 + rng.rand_below(k - 1)
    if policy == "fixed_first":
        return 0
    if policy == "fixed_last":
        return k
    if policy == "fixed_middle":
        return k // 2
    if policy in ("uniform_loop_end", "uniform_loop_boundary"):
        # Compute boundary indices after each loop 0..L-1
        boundaries: list[int] = [0]
        pos = 0
        for lp in range(L):
            while pos < k and discrete_ops[pos][0] <= lp:
                pos += 1
            boundaries.append(pos)
        candidates = boundaries[1:] if policy == "uniform_loop_end" else boundaries
        return rng.choice(candidates)
    raise ValueError(f"unsupported batch position_policy: {policy!r}")


def _insert_batch_ops(
    batch_rng: SHA256CounterRNG,
    spec: GeneratorSpec,
    discrete_ops: Sequence[tuple[int, str]],
    batch_machine_ids: Sequence[str],
    job_idx: int,
    L: int,
    shared_ratio_draw: tuple[int, int] | None = None,
) -> tuple[list[tuple[str, int | None, str]], list[int]]:
    """Insert batch op(s) into a job's discrete op list.

    Returns (tagged_ops, batch_slot_indices) where each tagged op is
    (kind, loop_idx_or_None, machine_id) with kind in {"discrete", "batch"}.
    """
    ops: list[tuple[str, int | None, str]] = [("discrete", lp, mid) for lp, mid in discrete_ops]
    slots: list[int] = []
    j_rng = batch_rng.fork(f"J{job_idx + 1}")
    for b_idx in range(spec.batch_op.ops_per_job):
        bm = batch_machine_ids[b_idx % len(batch_machine_ids)]
        if shared_ratio_draw is not None:
            num, den = shared_ratio_draw
            slot = (len(ops) * num) // den
        else:
            # _choose_batch_slot uses loop indices on current discrete-only view for loop policies
            if spec.batch_op.position_policy in ("uniform_loop_end", "uniform_loop_boundary"):
                disc_only = [(lp, mid) for kind, lp, mid in ops if kind == "discrete" and lp is not None]
                slot = _choose_batch_slot(j_rng, spec.batch_op.position_policy, disc_only, L)
            else:
                slot = _choose_batch_slot(
                    j_rng,
                    spec.batch_op.position_policy,
                    [(lp if lp is not None else 0, mid) for _, lp, mid in ops],
                    L,
                )
        ops.insert(slot, ("batch", None, bm))
        slots.append(slot)
    return ops, slots


def _compute_byte_bound(instance: dict[str, Any]) -> int:
    kinds = {m["id"]: m["kind"] for m in instance["machines"]}
    L_ops = sum(len(j["route"]) for j in instance["jobs"])
    B_ops = sum(1 for j in instance["jobs"] for o in j["route"] if kinds.get(o["machine"]) == "batch")
    return 512 * (3 * L_ops + 4 * B_ops) + 65536


def generate_instance(
    spec: GeneratorSpec,
    config: InstanceConfig,
    seed: int,
    *,
    namespace: str = "dev",
    salt: str = "",
) -> GeneratedInstance:
    """Generate one canonical `fsp-bpm-lb-t/instance@3` instance with full provenance."""
    validate_spec(spec)
    nd, nb = _resolve_machine_counts(spec, config)
    topo = spec.topology
    total_machines = 1 + nd + nb
    if total_machines > 64:
        raise ValueError(f"total machines ({total_machines}) exceeds instance@3 schema max 64")

    buffer_cap = (
        config.n
        if topo.buffer_capacity_mode == "num_jobs"
        else int(topo.buffer_capacity_lots_override)  # validated non-None
    )
    if buffer_cap < config.n:
        raise ValueError(
            f"buffer capacity_lots ({buffer_cap}) < n ({config.n}) violates I.initial_buffer"
        )

    # Machine list: M0 (buffer), M1..M{nd} (discrete), M{nd+1}..M{nd+nb} (batch)
    buffer_id = topo.buffer_id
    discrete_ids = [f"{topo.discrete_id_prefix}{k}" for k in range(1, nd + 1)]
    batch_ids = [f"{topo.batch_id_prefix}{k}" for k in range(nd + 1, nd + nb + 1)]
    machines: list[dict[str, Any]] = [
        {"id": buffer_id, "kind": "buffer", "capacity_lots": buffer_cap}
    ]
    for mid in discrete_ids:
        machines.append({"id": mid, "kind": "discrete"})
    for mid in batch_ids:
        machines.append(
            {
                "id": mid,
                "kind": "batch",
                "capacity": topo.batch_capacity,
                "layout": topo.batch_layout,
            }
        )
    machine_order = [m["id"] for m in machines]

    # Build independent deterministic substreams
    substreams = build_substreams(
        namespace=namespace,
        config_key=config.key,
        master_seed=seed,
        stream_names=spec.seed_strategy.substreams,
        domain=spec.seed_strategy.instance_domain,
        salt=salt,
    )
    if spec.transport.scope == "shared_by_m":
        tt_rng = SHA256CounterRNG(
            derive_substream_seed(
                namespace=namespace,
                config_key=f"m{config.m}",
                master_seed=seed,
                stream_name="tt",
                domain=spec.seed_strategy.instance_domain,
                salt=salt,
            )
        )
    else:
        tt_rng = substreams["tt"]

    # 1. Quantities (qty substream)
    qty_rng = substreams["qty"]
    qtys = [
        qty_rng.randint(spec.quantity.min_qty, spec.quantity.max_qty)
        for _ in range(config.n)
    ]

    # 2. Transport matrix (tt substream)
    tt_matrix, tt_meta = _generate_transport_matrix(tt_rng, len(machine_order), spec)

    # 3. Discrete route skeleton (route substream)
    base_discrete = _build_base_discrete_ops(substreams["route"], spec, discrete_ids, config.n, config.L)

    # 4 & 5. Skipping (skip substream) & batch insertion (batch_pos substream)
    shared_ratio: tuple[int, int] | None = None
    if spec.batch_op.position_independence == "shared_slot_ratio":
        shared_ratio = (substreams["batch_pos"].rand_below(10_001), 10_000)

    batch_slots_by_job: list[list[int]] = []
    tagged_routes: list[list[tuple[str, int | None, str]]] = []

    if spec.batch_op.insert_timing == "after_skip":
        kept_discrete, skip_meta = _apply_skip(substreams["skip"], spec, base_discrete, config.L)
        for j_idx in range(config.n):
            tagged, slots = _insert_batch_ops(
                substreams["batch_pos"],
                spec,
                kept_discrete[j_idx],
                batch_ids,
                j_idx,
                config.L,
                shared_ratio_draw=shared_ratio,
            )
            tagged_routes.append(tagged)
            batch_slots_by_job.append(slots)
    elif spec.batch_op.insert_timing == "before_skip":
        # Insert batch op into pre-skip discrete sequence, then drop skipped discrete ops while keeping batch op
        kept_discrete, skip_meta = _apply_skip(substreams["skip"], spec, base_discrete, config.L)
        for j_idx in range(config.n):
            pre_tagged, _ = _insert_batch_ops(
                substreams["batch_pos"],
                spec,
                base_discrete[j_idx],
                batch_ids,
                j_idx,
                config.L,
                shared_ratio_draw=shared_ratio,
            )
            # Match kept occurrences in order (each (lp, mid) appears once per loop in base_discrete)
            kept_set = set(kept_discrete[j_idx])
            filtered: list[tuple[str, int | None, str]] = []
            slots: list[int] = []
            for kind, lp, mid in pre_tagged:
                if kind == "batch":
                    slots.append(len(filtered))
                    filtered.append((kind, lp, mid))
                elif lp is not None and (lp, mid) in kept_set:
                    filtered.append((kind, lp, mid))
            tagged_routes.append(filtered)
            batch_slots_by_job.append(slots)
    else:
        raise ValueError(f"unsupported insert_timing: {spec.batch_op.insert_timing!r}")

    # 6. Inter-op M0 buffer returns & optional terminal M0 return (route substream)
    final_tagged_routes: list[list[tuple[str, int | None, str]]] = []
    inter_op_buf_count = 0
    for j_idx, tagged in enumerate(tagged_routes):
        ret_rng = substreams["route"].fork(f"buffer_return.J{j_idx + 1}")
        expanded: list[tuple[str, int | None, str]] = []
        for idx_op, op_tuple in enumerate(tagged):
            expanded.append(op_tuple)
            if idx_op + 1 < len(tagged):
                if spec.route.inter_op_buffer_return == "always":
                    expanded.append(("buffer", None, buffer_id))
                    inter_op_buf_count += 1
                elif spec.route.inter_op_buffer_return == "probabilistic":
                    if ret_rng.bernoulli_bps(spec.route.inter_op_buffer_return_bps):
                        expanded.append(("buffer", None, buffer_id))
                        inter_op_buf_count += 1
        if spec.route.append_terminal_buffer_op and (not expanded or expanded[-1][2] != buffer_id):
            expanded.append(("buffer", None, buffer_id))
        final_tagged_routes.append(expanded)

    # 7. Processing times (tp substream)
    tp_rng = substreams["tp"]
    pt_spec = spec.processing_time
    machine_p_cache: dict[str, int] = {}
    if pt_spec.discrete_hierarchy == "per_machine":
        for mid in discrete_ids:
            m_rng = tp_rng.fork(f"machine.{mid}")
            machine_p_cache[mid] = _draw_tick_value(
                m_rng, pt_spec.discrete_min_ticks, pt_spec.discrete_max_ticks, 1, pt_spec.discrete_distribution
            )

    jobs: list[dict[str, Any]] = []
    for j_idx in range(config.n):
        jid = f"{topo.job_id_prefix}{j_idx + 1}"
        jm_p_cache: dict[str, int] = {}
        if pt_spec.discrete_hierarchy == "per_job_machine":
            for mid in discrete_ids:
                jm_rng = tp_rng.fork(f"{jid}.{mid}")
                jm_p_cache[mid] = _draw_tick_value(
                    jm_rng, pt_spec.discrete_min_ticks, pt_spec.discrete_max_ticks, 1, pt_spec.discrete_distribution
                )

        route_objs: list[dict[str, Any]] = []
        for k_idx, (kind, lp, mid) in enumerate(final_tagged_routes[j_idx]):
            op_id = f"{jid}.{k_idx + 1}"
            if kind == "buffer":
                p_ticks = 0
            elif kind == "batch":
                p_ticks = pt_spec.batch_ticks
            else:
                if pt_spec.discrete_hierarchy == "per_job_op":
                    op_rng = tp_rng.fork(f"{jid}.L{lp}.{mid}")
                    p_ticks = _draw_tick_value(
                        op_rng,
                        pt_spec.discrete_min_ticks,
                        pt_spec.discrete_max_ticks,
                        1,
                        pt_spec.discrete_distribution,
                    )
                elif pt_spec.discrete_hierarchy == "per_machine":
                    p_ticks = machine_p_cache[mid]
                elif pt_spec.discrete_hierarchy == "per_job_machine":
                    p_ticks = jm_p_cache[mid]
                else:
                    raise ValueError(f"unsupported discrete_hierarchy: {pt_spec.discrete_hierarchy!r}")
                if p_ticks < 1:
                    raise ValueError(f"non-buffer op {op_id} produced p={p_ticks} < 1")
            route_objs.append({"id": op_id, "machine": mid, "p": p_ticks})
        jobs.append({"id": jid, "qty": qtys[j_idx], "route": route_objs})

    instance: dict[str, Any] = {
        "schema": "fsp-bpm-lb-t/instance@3",
        "time_unit": spec.time_scale.time_unit,
        "machines": machines,
        "robot": {"id": topo.robot_id, "home": topo.robot_home},
        "transport": {"order": machine_order, "matrix": tt_matrix},
        "jobs": jobs,
    }

    # Internal invariants check (I.unique_ids, ID regex, I.too_large)
    all_ids = (
        [m["id"] for m in machines]
        + [topo.robot_id]
        + [j["id"] for j in jobs]
        + [o["id"] for j in jobs for o in j["route"]]
    )
    if len(all_ids) != len(set(all_ids)):
        raise ValueError("generated instance contains duplicate IDs")
    if "SUPPLY" in all_ids:
        raise ValueError("generated instance contains reserved ID SUPPLY")
    for ident in all_ids:
        if not ID_RE.match(ident):
            raise ValueError(f"generated ID {ident!r} fails v3.1.1 regex")

    bbound = _compute_byte_bound(instance)
    if bbound > ABS_CAP_BYTES:
        raise ValueError(f"generated instance byte_bound ({bbound}) exceeds 32 MiB ABS_CAP")

    raw_bytes = canonical_jcs(instance)
    inst_digest = "sha256:" + hashlib.sha256(raw_bytes).hexdigest()

    provenance: dict[str, Any] = {
        "instance_digest": inst_digest,
        "generator_spec_id": spec.spec_id,
        "generator_spec_digest": spec.digest(),
        "namespace": namespace,
        "config": config.to_dict(),
        "config_key": config.key,
        "seed": seed,
        "prng_algorithm": spec.seed_strategy.prng_algorithm,
        "substream_seeds_sha256": {
            name: (tt_rng.seed_hex if name == "tt" else substreams[name].seed_hex)
            for name in spec.seed_strategy.substreams
        },
        "bytes": len(raw_bytes),
        "byte_bound": bbound,
        "skip_stats": skip_meta,
        "tt_stats": tt_meta,
        "batch_slots_by_job": batch_slots_by_job,
        "inter_op_buffer_ops": inter_op_buf_count,
    }
    return GeneratedInstance(
        config=config,
        seed=seed,
        namespace=namespace,
        instance=instance,
        raw_bytes=raw_bytes,
        digest=inst_digest,
        provenance=provenance,
    )


def make_ding_m0_rules(
    *,
    rules_id: str,
    transport_time: str = "per_trip",
    virtual_unload: str = "none",
) -> dict[str, Any]:
    """Construct a valid `fsp-bpm-lb-t/rules@3` object for ding-m0 validation."""
    if transport_time not in ("per_trip", "per_unit_at_batch"):
        raise ValueError(f"invalid transport_time: {transport_time!r}")
    if virtual_unload not in ("none", "trip_to_supply"):
        raise ValueError(f"invalid virtual_unload: {virtual_unload!r}")
    return {
        "schema": "fsp-bpm-lb-t/rules@3",
        "id": rules_id,
        "profile": "ding-m0",
        "transport_time": transport_time,
        "co_loading": False,
        "empty_travel": "ignored",
        "buffer": {
            "occupancy_unit": "lot",
            "in_transit_occupies": False,
            "initial": "all_real_lots_at_buffer_t0",
        },
        "discrete": {"reservation": "inbound_start_to_outbound_end"},
        "route": {
            "transport_required": "iff_lot_not_at_op_machine",
            "self_transport": "forbidden",
        },
        "unblock": {
            "to": "buffer",
            "max_per_op": 1,
            "after_last_op": "allowed",
            "when_next_op_at_buffer": "forbidden",
        },
        "zero_duration": "buffer_ops_only",
        "process": {"start": "at_or_after_arrival", "duration": "exact_p"},
        "completion": "last_route_op_end",
        "objective": {
            "name": "makespan",
            "scope": "real_jobs",
            "unit": "tick",
            "direction": "min",
        },
        "batch": {
            "duration": "max_member_p",
            "release": "after_all_members_leave",
            "capacity_applies_to": "loaded_qty",
            "balance_predicate": "ding2024_layout",
            "virtual": {
                "qty": 1,
                "supply_location": "buffer",
                "occupies_buffer": False,
                "reuse": False,
                "unload": virtual_unload,
                "missing_unload_release": "never",
            },
        },
    }


def generate_batch(
    spec: GeneratorSpec,
    *,
    configs: Sequence[InstanceConfig] = DING_27_CONFIGS,
    seeds: Sequence[int] = (0, 1),
    namespace: str = "dev",
    salt: str = "",
) -> list[GeneratedInstance]:
    """Generate a deterministic batch over configs x seeds."""
    results: list[GeneratedInstance] = []
    for cfg in configs:
        for seed in seeds:
            results.append(generate_instance(spec, cfg, seed, namespace=namespace, salt=salt))
    return results


def build_draft_catalog(
    spec: GeneratorSpec,
    items: Sequence[GeneratedInstance],
    *,
    catalog_id: str = "ding-replica-v0-sample54-draft",
    namespace: str = "dev",
    instances_subdir: str = "instances",
) -> dict[str, Any]:
    """Build a draft content-addressed catalog (outside `spec/`) with full seed provenance."""
    entries: list[dict[str, Any]] = []
    for item in items:
        hex_id = item.digest.split(":", 1)[1]
        entries.append(
            {
                "instance_digest": item.digest,
                "path": f"{instances_subdir}/{hex_id}.json",
                "bytes": len(item.raw_bytes),
                "byte_bound": item.provenance["byte_bound"],
                "stratum": item.config.to_dict(),
                "stratum_key": item.config.key,
                "seed": item.seed,
                "namespace": item.namespace,
                "substream_seeds_sha256": item.provenance["substream_seeds_sha256"],
                "skip_stats": item.provenance["skip_stats"],
                "tt_stats": item.provenance["tt_stats"],
            }
        )
    entries.sort(key=lambda e: (e["stratum"]["n"], e["stratum"]["m"], e["stratum"]["L"], e["seed"]))

    rules_profiles = {}
    for tt_mode in ("per_trip", "per_unit_at_batch"):
        for unload_mode in ("none", "trip_to_supply"):
            rid = f"ding-m0-{tt_mode.replace('_', '-')}-{unload_mode.replace('_', '-')}"
            r_obj = make_ding_m0_rules(rules_id=rid, transport_time=tt_mode, virtual_unload=unload_mode)
            rules_profiles[rid] = canonical_digest(r_obj)

    return {
        "schema": "sapper-lab/draft-catalog@0",
        "status": "draft",
        "catalog_id": catalog_id,
        "instance_schema": "fsp-bpm-lb-t/instance@3",
        "namespace": namespace,
        "generator_spec_id": spec.spec_id,
        "generator_spec_version": spec.version,
        "generator_spec_digest": spec.digest(),
        "generator_spec_path": "generator_spec.json",
        "prng_algorithm": spec.seed_strategy.prng_algorithm,
        "compatible_ding_m0_rules_digests": rules_profiles,
        "count": len(entries),
        "unique_digests": len({e["instance_digest"] for e in entries}),
        "entries": entries,
    }


def write_batch_with_catalog(
    out_dir: Path,
    spec: GeneratorSpec,
    items: Sequence[GeneratedInstance],
    *,
    catalog_id: str = "ding-replica-v0-sample54-draft",
    namespace: str = "dev",
) -> dict[str, Any]:
    """Write canonical instance JSON files, generator_spec.json, and draft catalog.json."""
    out_dir = Path(out_dir)
    inst_dir = out_dir / "instances"
    inst_dir.mkdir(parents=True, exist_ok=True)

    # Write canonical generator spec (no trailing newline mismatch; use indent=2 + newline for readability,
    # while digest is always JCS of parsed object).
    spec_path = out_dir / "generator_spec.json"
    spec_path.write_text(json.dumps(spec.to_dict(), sort_keys=True, indent=2) + "\n", encoding="utf-8")

    # Write canonical JCS bytes for every instance (exact match with spec/schema-v3/examples convention).
    for item in items:
        hex_id = item.digest.split(":", 1)[1]
        (inst_dir / f"{hex_id}.json").write_bytes(item.raw_bytes)

    catalog = build_draft_catalog(spec, items, catalog_id=catalog_id, namespace=namespace)
    catalog_path = out_dir / "catalog.json"
    catalog_path.write_text(json.dumps(catalog, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return catalog
