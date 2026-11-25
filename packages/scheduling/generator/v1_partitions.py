"""M1-1 Dataset partitions (`dev/`, `stress_dev/`, `holdout` spec-only) for GeneratorSpec v1.

Generates and diagnoses:
- `dev/`: 27 Ding configs x 5 seeds [0, 1, 2, 3, 4] = 135 instances (`namespace="dev"`)
- `stress_dev/balance_capacity_conflict/`: 15 structurally defined capacity-conflict instances
- `stress_dev/staggered_batch_arrival/`: 15 structurally defined bimodal arrival-stagger instances
- `holdout/`: spec-only contract (`instances_generated=0`, zero instance files)

Strictly adheres to DESIGN-v1.0 §6.1, §6.2, §6.4 (no Table 6/8 back-fitting), and §6.5.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any, Sequence

from .core import (
    ABS_CAP_BYTES,
    GeneratedInstance,
    _apply_skip,
    _build_base_discrete_ops,
    _compute_byte_bound,
    _draw_tick_value,
    _generate_transport_matrix,
    _insert_batch_ops,
    _resolve_machine_counts,
    floyd_warshall_closure,
    make_ding_m0_rules,
)
from .diagnostics import (
    _mean,
    _std,
    diagnose_batch,
    job_isomorphism_hash,
    structural_multiset_hash,
)
from .rng import SHA256CounterRNG, build_substreams, derive_substream_seed
from .spec import (
    DING_27_CONFIGS,
    ID_RE,
    InstanceConfig,
    _ding2024_balanced,
    canonical_digest,
    canonical_jcs,
    is_solo_balanceable,
)
from .spec_v1 import (
    GeneratorSpecV1,
    build_holdout_spec_v1,
    ding_replica_v1,
    stress_balance_capacity_conflict_v1,
    stress_staggered_batch_arrival_v1,
    validate_spec_v1,
)

DEV_V1_SEEDS: tuple[int, ...] = (0, 1, 2, 3, 4)


def _draw_weighted_bps(rng: SHA256CounterRNG, values: Sequence[int], weights_bps: Sequence[int]) -> int:
    """Exact integer categorical draw using basis-point weights summing to 10000."""
    u = rng.rand_below(10_000)
    acc = 0
    for val, w in zip(values, weights_bps):
        acc += w
        if u < acc:
            return val
    return values[-1]


def _sample_balance_conflict_qtys(
    qty_rng: SHA256CounterRNG,
    n_jobs: int,
    batch_capacity: int,
    batch_layout: str,
    stress_profile: dict[str, Any],
) -> tuple[list[int], dict[str, Any]]:
    """Sample heterogeneous near-capacity + small/odd quantities satisfying conflict predicates."""
    near_vals = [batch_capacity - off for off in stress_profile["near_capacity_offsets"]]
    values = near_vals + list(stress_profile["small_lots"])
    weights = list(stress_profile["near_capacity_weights_bps"]) + list(
        stress_profile["small_lot_weights_bps"]
    )
    min_coll_bps = int(stress_profile["min_pair_collision_bps"])
    require_mixed = bool(stress_profile["require_mixed_parity"])
    require_nc_comp = bool(stress_profile["require_near_capacity_and_complement"])
    max_attempts = int(stress_profile["max_qty_resample_attempts"])
    total_pairs = n_jobs * (n_jobs - 1) // 2

    for attempt in range(max_attempts):
        qtys = [_draw_weighted_bps(qty_rng, values, weights) for _ in range(n_jobs)]
        if require_mixed:
            has_odd = any(q % 2 == 1 for q in qtys)
            has_even = any(q % 2 == 0 for q in qtys)
            if not (has_odd and has_even):
                continue
        if require_nc_comp:
            if (batch_capacity - 1) not in qtys or (batch_capacity - 2) not in qtys or 1 not in qtys:
                continue
        colliding = sum(
            1
            for i in range(n_jobs)
            for j in range(i + 1, n_jobs)
            if qtys[i] + qtys[j] > batch_capacity
        )
        if total_pairs > 0 and colliding * 10_000 < min_coll_bps * total_pairs:
            continue
        if any(q > batch_capacity for q in qtys):
            continue
        if any(not is_solo_balanceable(batch_layout, batch_capacity, q) for q in qtys):
            continue
        return qtys, {
            "family": "balance_capacity_conflict",
            "batch_capacity": batch_capacity,
            "batch_layout": batch_layout,
            "stress_qty_rejections": attempt,
            "pair_collisions": colliding,
            "total_pairs": total_pairs,
        }

    raise RuntimeError(
        f"balance_capacity_conflict qty sampler failed within {max_attempts} attempts "
        f"(n={n_jobs}, c={batch_capacity}, layout={batch_layout})"
    )


def _insert_staggered_batch_ops(
    batch_rng: SHA256CounterRNG,
    kept_discrete: Sequence[Sequence[tuple[int, str]]],
    batch_machine_id: str,
    stress_profile: dict[str, Any],
) -> tuple[list[list[tuple[str, int | None, str]]], list[list[int]], list[str]]:
    """Partition jobs into shuffled early/late cohorts and insert batch op per cohort window."""
    n_jobs = len(kept_discrete)
    n_early = max(1, min(n_jobs - 1, (n_jobs * int(stress_profile["early_cohort_bps"])) // 10_000))
    cohorts = ["early"] * n_early + ["late"] * (n_jobs - n_early)
    if stress_profile.get("shuffle_cohort_order", True):
        cohorts = batch_rng.fork("cohort_assignment").shuffled(cohorts)

    early_max_slot = int(stress_profile["early_max_pre_batch_ops"])
    late_min_bps = int(stress_profile["late_min_slot_bps"])
    late_min_ops = int(stress_profile["late_min_pre_batch_ops"])

    tagged_routes: list[list[tuple[str, int | None, str]]] = []
    batch_slots_by_job: list[list[int]] = []
    for j_idx, disc_ops in enumerate(kept_discrete):
        k = len(disc_ops)
        j_rng = batch_rng.fork(f"J{j_idx + 1}")
        if cohorts[j_idx] == "early":
            hi = min(k, early_max_slot)
            slot = j_rng.randint(0, hi)
        else:
            ratio_lo = (k * late_min_bps + 9_999) // 10_000
            lo = min(k, max(ratio_lo, late_min_ops))
            slot = j_rng.randint(lo, k)
        ops: list[tuple[str, int | None, str]] = [("discrete", lp, mid) for lp, mid in disc_ops]
        ops.insert(slot, ("batch", None, batch_machine_id))
        tagged_routes.append(ops)
        batch_slots_by_job.append([slot])

    return tagged_routes, batch_slots_by_job, cohorts


def generate_instance_v1(
    spec: GeneratorSpecV1,
    config: InstanceConfig,
    seed: int,
    *,
    namespace: str = "dev",
    salt: str = "",
    batch_capacity_override: int | None = None,
    batch_layout_override: str | None = None,
) -> GeneratedInstance:
    """Generate one canonical `fsp-bpm-lb-t/instance@3` instance under GeneratorSpec v1."""
    validate_spec_v1(spec)
    nd, nb = _resolve_machine_counts(spec, config)  # type: ignore[arg-type]
    topo = spec.topology
    batch_capacity = batch_capacity_override if batch_capacity_override is not None else topo.batch_capacity
    batch_layout = batch_layout_override if batch_layout_override is not None else topo.batch_layout

    total_machines = 1 + nd + nb
    if total_machines > 64:
        raise ValueError(f"total machines ({total_machines}) exceeds instance@3 schema max 64")

    buffer_cap = (
        config.n
        if topo.buffer_capacity_mode == "num_jobs"
        else int(topo.buffer_capacity_lots_override)
    )
    if buffer_cap < config.n:
        raise ValueError(
            f"buffer capacity_lots ({buffer_cap}) < n ({config.n}) violates I.initial_buffer"
        )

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
                "capacity": batch_capacity,
                "layout": batch_layout,
            }
        )
    machine_order = [m["id"] for m in machines]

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

    sp = spec.stress_profile
    sp_kind = sp["kind"]
    stress_meta: dict[str, Any] | None = None

    # 1. Quantities (qty substream)
    qty_rng = substreams["qty"]
    if sp_kind == "balance_capacity_conflict":
        qtys, stress_meta = _sample_balance_conflict_qtys(
            qty_rng, config.n, batch_capacity, batch_layout, sp
        )
    else:
        qtys = [
            qty_rng.randint(spec.quantity.min_qty, spec.quantity.max_qty)
            for _ in range(config.n)
        ]

    # 2. Transport matrix (tt substream)
    tt_matrix, tt_meta = _generate_transport_matrix(tt_rng, len(machine_order), spec)  # type: ignore[arg-type]

    # 3. Discrete route skeleton (route substream)
    base_discrete = _build_base_discrete_ops(
        substreams["route"], spec, discrete_ids, config.n, config.L  # type: ignore[arg-type]
    )

    # 4 & 5. Skipping (skip substream) & batch insertion (batch_pos substream)
    cohorts: list[str] | None = None
    batch_slots_by_job: list[list[int]] = []
    tagged_routes: list[list[tuple[str, int | None, str]]] = []

    if sp_kind == "staggered_batch_arrival":
        kept_discrete, skip_meta = _apply_skip(
            substreams["skip"], spec, base_discrete, config.L  # type: ignore[arg-type]
        )
        tagged_routes, batch_slots_by_job, cohorts = _insert_staggered_batch_ops(
            substreams["batch_pos"], kept_discrete, batch_ids[0], sp
        )
        stress_meta = {
            "family": "staggered_batch_arrival",
            "cohorts": cohorts,
            "n_early": sum(1 for c in cohorts if c == "early"),
            "n_late": sum(1 for c in cohorts if c == "late"),
            "stress_qty_rejections": 0,
        }
    else:
        shared_ratio: tuple[int, int] | None = None
        if spec.batch_op.position_independence == "shared_slot_ratio":
            shared_ratio = (substreams["batch_pos"].rand_below(10_001), 10_000)

        if spec.batch_op.insert_timing == "after_skip":
            kept_discrete, skip_meta = _apply_skip(
                substreams["skip"], spec, base_discrete, config.L  # type: ignore[arg-type]
            )
            for j_idx in range(config.n):
                tagged, slots = _insert_batch_ops(
                    substreams["batch_pos"],
                    spec,  # type: ignore[arg-type]
                    kept_discrete[j_idx],
                    batch_ids,
                    j_idx,
                    config.L,
                    shared_ratio_draw=shared_ratio,
                )
                tagged_routes.append(tagged)
                batch_slots_by_job.append(slots)
        elif spec.batch_op.insert_timing == "before_skip":
            kept_discrete, skip_meta = _apply_skip(
                substreams["skip"], spec, base_discrete, config.L  # type: ignore[arg-type]
            )
            for j_idx in range(config.n):
                pre_tagged, _ = _insert_batch_ops(
                    substreams["batch_pos"],
                    spec,  # type: ignore[arg-type]
                    base_discrete[j_idx],
                    batch_ids,
                    j_idx,
                    config.L,
                    shared_ratio_draw=shared_ratio,
                )
                kept_set = set(kept_discrete[j_idx])
                filtered: list[tuple[str, int | None, str]] = []
                slots = []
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

    # 6. Inter-op M0 buffer returns & optional terminal M0 return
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

        # Locate batch position index in final_tagged_routes for cohort-stratified pre-batch p
        batch_pos_final = next(
            (i for i, (kind, _, _) in enumerate(final_tagged_routes[j_idx]) if kind == "batch"),
            len(final_tagged_routes[j_idx]),
        )

        route_objs: list[dict[str, Any]] = []
        for k_idx, (kind, lp, mid) in enumerate(final_tagged_routes[j_idx]):
            op_id = f"{jid}.{k_idx + 1}"
            if kind == "buffer":
                p_ticks = 0
            elif kind == "batch":
                p_ticks = pt_spec.batch_ticks
            else:
                p_min = pt_spec.discrete_min_ticks
                p_max = pt_spec.discrete_max_ticks
                if sp_kind == "staggered_batch_arrival" and cohorts is not None and k_idx < batch_pos_final:
                    if cohorts[j_idx] == "early":
                        p_min = int(sp["early_pre_batch_p_min_ticks"])
                        p_max = int(sp["early_pre_batch_p_max_ticks"])
                    else:
                        p_min = int(sp["late_pre_batch_p_min_ticks"])
                        p_max = int(sp["late_pre_batch_p_max_ticks"])

                if pt_spec.discrete_hierarchy == "per_job_op":
                    op_rng = tp_rng.fork(f"{jid}.L{lp}.{mid}")
                    p_ticks = _draw_tick_value(op_rng, p_min, p_max, 1, pt_spec.discrete_distribution)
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

    # Internal invariants check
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
        "generator_spec_version": spec.version,
        "generator_spec_digest": spec.digest(),
        "namespace": namespace,
        "salt": salt,
        "config": config.to_dict(),
        "config_key": config.key,
        "batch_capacity": batch_capacity,
        "batch_layout": batch_layout,
        "seed": seed,
        "prng_algorithm": spec.seed_strategy.prng_algorithm,
        "instance_domain": spec.seed_strategy.instance_domain,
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
    if stress_meta is not None:
        provenance["stress_stats"] = stress_meta

    return GeneratedInstance(
        config=config,
        seed=seed,
        namespace=namespace,
        instance=instance,
        raw_bytes=raw_bytes,
        digest=inst_digest,
        provenance=provenance,
    )


def generate_dev_v1(
    spec: GeneratorSpecV1 | None = None,
    *,
    configs: Sequence[InstanceConfig] = DING_27_CONFIGS,
    seeds: Sequence[int] = DEV_V1_SEEDS,
    namespace: str = "dev",
    salt: str = "",
) -> list[GeneratedInstance]:
    """Generate the `v1/dev/` partition (27 configs x 5 seeds = 135 instances by default)."""
    if spec is None:
        spec = ding_replica_v1()
    validate_spec_v1(spec)
    return [
        generate_instance_v1(spec, cfg, seed, namespace=namespace, salt=salt)
        for cfg in configs
        for seed in seeds
    ]


def generate_stress_family_v1(
    spec: GeneratorSpecV1,
    *,
    namespace: str = "stress-dev",
    limit: int | None = None,
) -> list[GeneratedInstance]:
    """Generate all instances declared in a v1 stress family's `stress_profile.strata_plan`."""
    validate_spec_v1(spec)
    sp = spec.stress_profile
    if sp["kind"] == "none":
        raise ValueError("generate_stress_family_v1 requires a non-'none' stress_profile")
    family_id = sp["family_id"]
    plan = sp["strata_plan"] if limit is None else sp["strata_plan"][:limit]
    items: list[GeneratedInstance] = []
    for idx, entry in enumerate(plan):
        cfg = InstanceConfig(n=entry["n"], m=entry["m"], L=entry["L"])
        cap = int(entry["batch_capacity"])
        layout = str(entry["batch_layout"])
        seed = int(entry["seed"])
        salt = f"family:{family_id}:slot:{idx}:c{cap}:{layout}"
        items.append(
            generate_instance_v1(
                spec,
                cfg,
                seed,
                namespace=namespace,
                salt=salt,
                batch_capacity_override=cap,
                batch_layout_override=layout,
            )
        )
    return items


def compare_tt_triangle_modes_v1(
    base_spec: GeneratorSpecV1 | None = None,
    *,
    configs: Sequence[InstanceConfig] = DING_27_CONFIGS,
    seeds: Sequence[int] = DEV_V1_SEEDS,
    namespace: str = "dev",
) -> dict[str, Any]:
    """CRN 3-mode comparison (`none` vs `reject` vs `shortest_path_closure`) for GeneratorSpec v1."""
    if base_spec is None:
        base_spec = ding_replica_v1()

    modes = ("none", "reject", "shortest_path_closure")
    batches: dict[str, list[GeneratedInstance]] = {}
    mode_summaries: dict[str, Any] = {}

    for mode in modes:
        spec_m = replace(
            base_spec,
            spec_id=f"{base_spec.spec_id}-tt-{mode}",
            transport=replace(base_spec.transport, triangle_inequality=mode),
        )
        batch = generate_dev_v1(spec_m, configs=configs, seeds=seeds, namespace=namespace)
        batches[mode] = batch
        diag = diagnose_batch(batch)
        mode_summaries[mode] = {
            "spec_digest": spec_m.digest(),
            "transport_matrix": diag["transport_matrix"],
            "lb_robot_metric_gap_sum_ticks": sum(
                d["structural_lower_bounds"]["lb_robot_metric_gap_ticks"] for d in diag["per_instance"]
            ),
        }

    crn_identical = True
    for idx in range(len(batches["none"])):
        ref_jobs = batches["none"][idx].instance["jobs"]
        ref_machines = batches["none"][idx].instance["machines"]
        for mode in ("reject", "shortest_path_closure"):
            if (
                batches[mode][idx].instance["jobs"] != ref_jobs
                or batches[mode][idx].instance["machines"] != ref_machines
            ):
                crn_identical = False
                break

    return {
        "n_instances_per_mode": len(batches["none"]),
        "crn_non_tt_fields_identical": crn_identical,
        "modes": mode_summaries,
    }


def compute_balance_capacity_metrics(instance: dict[str, Any]) -> dict[str, Any]:
    """Compute structural balance & capacity-conflict stress metrics for one instance@3."""
    bm = next(m for m in instance["machines"] if m["kind"] == "batch")
    cap = int(bm["capacity"])
    layout = str(bm["layout"])
    qtys = [int(j["qty"]) for j in instance["jobs"]]
    n = len(qtys)
    Q = sum(qtys)
    min_batches = math.ceil(Q / cap)
    total_pairs = n * (n - 1) // 2

    exceed_c = 0
    feasible_pairs = 0
    feasible_needing_virtual = 0
    feasible_tight_virtual_c = 0
    exact_c_zero_virtual = 0
    for i in range(n):
        for j in range(i + 1, n):
            s = qtys[i] + qtys[j]
            if s > cap:
                exceed_c += 1
            else:
                feasible_pairs += 1
                if _ding2024_balanced(layout, cap, s):
                    if s == cap:
                        exact_c_zero_virtual += 1
                else:
                    feasible_needing_virtual += 1
                    if s + 1 == cap:
                        feasible_tight_virtual_c += 1

    q_eq_c_minus_1 = sum(1 for q in qtys if q == cap - 1)
    near_cap = sum(1 for q in qtys if q >= cap - 2)
    nat_unbal_solo = sum(1 for q in qtys if not _ding2024_balanced(layout, cap, q))
    solo_feas_with_v = sum(1 for q in qtys if is_solo_balanceable(layout, cap, q))
    odd_cnt = sum(1 for q in qtys if q % 2 == 1)

    pair_exceed_rate = exceed_c / total_pairs if total_pairs else 0.0
    feas_virtual_rate = feasible_needing_virtual / feasible_pairs if feasible_pairs else 0.0
    feas_tight_virtual_rate = feasible_tight_virtual_c / feasible_pairs if feasible_pairs else 0.0
    nat_unbal_rate = nat_unbal_solo / n if n else 0.0
    vb_pressure_index = 0.5 * (nat_unbal_rate + feas_virtual_rate)

    return {
        "batch_capacity": cap,
        "batch_layout": layout,
        "n_jobs": n,
        "total_qty_Q": Q,
        "Q_over_c": round(Q / cap, 4),
        "min_batches": min_batches,
        "packing_tightness_ratio": round(Q / (cap * min_batches), 4),
        "odd_qty_fraction": round(odd_cnt / n, 4),
        "has_mixed_parity": 0 < odd_cnt < n,
        "q_eq_c_minus_1_count": q_eq_c_minus_1,
        "q_eq_c_minus_1_share": round(q_eq_c_minus_1 / n, 4),
        "near_capacity_lot_share": round(near_cap / n, 4),
        "naturally_unbalanced_solo_share": round(nat_unbal_rate, 4),
        "solo_balanceable_with_virtual_share": round(solo_feas_with_v / n, 4),
        "total_pairs": total_pairs,
        "pairs_exceeding_c": exceed_c,
        "pair_capacity_collision_rate": round(pair_exceed_rate, 4),
        "feasible_pairs": feasible_pairs,
        "feasible_pairs_needing_virtual": feasible_needing_virtual,
        "feasible_pairs_needing_virtual_rate": round(feas_virtual_rate, 4),
        "feasible_pairs_hitting_c_with_virtual": feasible_tight_virtual_c,
        "feasible_pairs_hitting_c_with_virtual_rate": round(feas_tight_virtual_rate, 4),
        "exact_c_zero_virtual_pairs": exact_c_zero_virtual,
        "virtual_balance_pressure_index": round(vb_pressure_index, 4),
    }


def diagnose_balance_capacity_family(
    items: Sequence[GeneratedInstance],
    *,
    baseline_dev_items: Sequence[GeneratedInstance] | None = None,
) -> dict[str, Any]:
    """Aggregate balance-capacity-conflict family metrics (with optional dev baseline contrast)."""
    per_inst = [compute_balance_capacity_metrics(it.instance) for it in items]
    circle_inst = [m for m in per_inst if m["batch_layout"] == "circle"]
    cross_inst = [m for m in per_inst if m["batch_layout"] == "cross"]

    def _agg(ms: Sequence[dict[str, Any]]) -> dict[str, Any]:
        if not ms:
            return {"instances": 0}
        return {
            "instances": len(ms),
            "pair_capacity_collision_rate_mean": round(_mean([m["pair_capacity_collision_rate"] for m in ms]), 4),
            "pair_capacity_collision_rate_min": round(min(m["pair_capacity_collision_rate"] for m in ms), 4),
            "pair_capacity_collision_rate_max": round(max(m["pair_capacity_collision_rate"] for m in ms), 4),
            "feasible_pairs_needing_virtual_rate_mean": round(
                _mean([m["feasible_pairs_needing_virtual_rate"] for m in ms]), 4
            ),
            "feasible_pairs_hitting_c_with_virtual_rate_mean": round(
                _mean([m["feasible_pairs_hitting_c_with_virtual_rate"] for m in ms]), 4
            ),
            "q_eq_c_minus_1_share_mean": round(_mean([m["q_eq_c_minus_1_share"] for m in ms]), 4),
            "near_capacity_lot_share_mean": round(_mean([m["near_capacity_lot_share"] for m in ms]), 4),
            "naturally_unbalanced_solo_share_mean": round(
                _mean([m["naturally_unbalanced_solo_share"] for m in ms]), 4
            ),
            "all_solo_balanceable_with_virtual": all(
                m["solo_balanceable_with_virtual_share"] == 1.0 for m in ms
            ),
            "virtual_balance_pressure_index_mean": round(
                _mean([m["virtual_balance_pressure_index"] for m in ms]), 4
            ),
            "odd_qty_fraction_mean": round(_mean([m["odd_qty_fraction"] for m in ms]), 4),
            "all_mixed_parity_not_all_odd": all(m["has_mixed_parity"] for m in ms),
            "Q_over_c_mean": round(_mean([m["Q_over_c"] for m in ms]), 4),
            "packing_tightness_ratio_mean": round(_mean([m["packing_tightness_ratio"] for m in ms]), 4),
        }

    cap_counts = Counter(m["batch_capacity"] for m in per_inst)
    layout_counts = Counter(m["batch_layout"] for m in per_inst)
    qty_rej_total = sum(
        int(it.provenance.get("stress_stats", {}).get("stress_qty_rejections", 0)) for it in items
    )

    out: dict[str, Any] = {
        "family": "balance_capacity_conflict",
        "capacity_counts": {str(k): cap_counts[k] for k in sorted(cap_counts)},
        "layout_counts": {k: layout_counts[k] for k in sorted(layout_counts)},
        "stress_qty_rejections_total": qty_rej_total,
        "overall": _agg(per_inst),
        "by_layout": {
            "cross": _agg(cross_inst),
            "circle": _agg(circle_inst),
        },
        "per_instance_stress": per_inst,
    }
    if baseline_dev_items is not None:
        base_ms = [compute_balance_capacity_metrics(it.instance) for it in baseline_dev_items]
        out["dev_baseline_contrast"] = _agg(base_ms)
    return out


def compute_staggered_arrival_metrics(
    instance: dict[str, Any],
    *,
    cohorts: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Compute earliest-batch-arrival-time (EBAT) spread & bimodal gap metrics for one instance@3."""
    kinds = {m["id"]: m["kind"] for m in instance["machines"]}
    buf = next(m["id"] for m in instance["machines"] if m["kind"] == "buffer")
    order_idx = {mid: i for i, mid in enumerate(instance["transport"]["order"])}
    sp, _ = floyd_warshall_closure(instance["transport"]["matrix"])

    ebats: list[int] = []
    pre_ops_counts: list[int] = []
    pre_p_lists: list[list[int]] = []
    batch_ticks = 150

    for j in instance["jobs"]:
        cur = buf
        t = 0
        pre_cnt = 0
        pre_ps: list[int] = []
        for o in j["route"]:
            dst = o["machine"]
            if dst != cur:
                t += sp[order_idx[cur]][order_idx[dst]]
                cur = dst
            if kinds[dst] == "batch":
                batch_ticks = int(o["p"])
                break
            t += int(o["p"])
            if kinds[dst] == "discrete":
                pre_cnt += 1
                pre_ps.append(int(o["p"]))
        ebats.append(t)
        pre_ops_counts.append(pre_cnt)
        pre_p_lists.append(pre_ps)

    sorted_ebats = sorted(ebats)
    spread = sorted_ebats[-1] - sorted_ebats[0] if len(sorted_ebats) >= 2 else 0
    adj_gaps = [sorted_ebats[i + 1] - sorted_ebats[i] for i in range(len(sorted_ebats) - 1)]
    max_gap = max(adj_gaps) if adj_gaps else 0
    bimodal_gap_ratio = max_gap / spread if spread > 0 else 0.0

    out: dict[str, Any] = {
        "n_jobs": len(ebats),
        "ebat_min_ticks": sorted_ebats[0],
        "ebat_max_ticks": sorted_ebats[-1],
        "ebat_mean_ticks": round(_mean(ebats), 2),
        "ebat_std_ticks": round(_std(ebats), 2),
        "arrival_window_spread_ticks": spread,
        "max_adjacent_gap_ticks": max_gap,
        "bimodal_gap_ratio": round(bimodal_gap_ratio, 4),
        "bimodal_gap_to_batch_p_ratio": round(max_gap / batch_ticks, 4) if batch_ticks else 0.0,
    }

    if cohorts is not None and len(cohorts) == len(ebats):
        early_ebats = [e for e, c in zip(ebats, cohorts) if c == "early"]
        late_ebats = [e for e, c in zip(ebats, cohorts) if c == "late"]
        early_ps = [p for ps, c in zip(pre_p_lists, cohorts) for p in ps if c == "early"]
        late_ps = [p for ps, c in zip(pre_p_lists, cohorts) for p in ps if c == "late"]
        early_q = sum(j["qty"] for j, c in zip(instance["jobs"], cohorts) if c == "early")
        late_q = sum(j["qty"] for j, c in zip(instance["jobs"], cohorts) if c == "late")
        cohort_gap = min(late_ebats) - max(early_ebats)
        out.update(
            {
                "n_early": len(early_ebats),
                "n_late": len(late_ebats),
                "early_ebat_max_ticks": max(early_ebats),
                "early_ebat_mean_ticks": round(_mean(early_ebats), 2),
                "late_ebat_min_ticks": min(late_ebats),
                "late_ebat_mean_ticks": round(_mean(late_ebats), 2),
                "cohort_gap_ticks": cohort_gap,
                "cohort_gap_to_batch_p_ratio": round(cohort_gap / batch_ticks, 4) if batch_ticks else 0.0,
                "strictly_separated_cohorts": cohort_gap > 0,
                "early_pre_batch_p_mean_ticks": round(_mean(early_ps), 2),
                "late_pre_batch_p_mean_ticks": round(_mean(late_ps), 2),
                "early_cohort_total_qty": early_q,
                "late_cohort_total_qty": late_q,
                "early_cohort_qty_is_odd": (early_q % 2 == 1),
            }
        )
    return out


def diagnose_staggered_arrival_family(
    items: Sequence[GeneratedInstance],
    *,
    baseline_dev_items: Sequence[GeneratedInstance] | None = None,
) -> dict[str, Any]:
    """Aggregate staggered-batch-arrival family metrics (with optional dev baseline contrast)."""
    per_inst = [
        compute_staggered_arrival_metrics(
            it.instance,
            cohorts=it.provenance.get("stress_stats", {}).get("cohorts"),
        )
        for it in items
    ]

    out: dict[str, Any] = {
        "family": "staggered_batch_arrival",
        "instances": len(per_inst),
        "arrival_window_spread_ticks_min": min(m["arrival_window_spread_ticks"] for m in per_inst),
        "arrival_window_spread_ticks_mean": round(
            _mean([m["arrival_window_spread_ticks"] for m in per_inst]), 2
        ),
        "arrival_window_spread_ticks_max": max(m["arrival_window_spread_ticks"] for m in per_inst),
        "cohort_gap_ticks_min": min(m["cohort_gap_ticks"] for m in per_inst),
        "cohort_gap_ticks_mean": round(_mean([m["cohort_gap_ticks"] for m in per_inst]), 2),
        "cohort_gap_ticks_max": max(m["cohort_gap_ticks"] for m in per_inst),
        "cohort_gap_to_batch_p_ratio_min": round(
            min(m["cohort_gap_to_batch_p_ratio"] for m in per_inst), 4
        ),
        "cohort_gap_to_batch_p_ratio_mean": round(
            _mean([m["cohort_gap_to_batch_p_ratio"] for m in per_inst]), 4
        ),
        "bimodal_gap_ratio_mean": round(_mean([m["bimodal_gap_ratio"] for m in per_inst]), 4),
        "bimodal_gap_ratio_min": round(min(m["bimodal_gap_ratio"] for m in per_inst), 4),
        "all_strictly_separated_cohorts": all(m["strictly_separated_cohorts"] for m in per_inst),
        "early_ebat_mean_ticks": round(_mean([m["early_ebat_mean_ticks"] for m in per_inst]), 2),
        "late_ebat_mean_ticks": round(_mean([m["late_ebat_mean_ticks"] for m in per_inst]), 2),
        "early_pre_batch_p_mean_ticks": round(
            _mean([m["early_pre_batch_p_mean_ticks"] for m in per_inst]), 2
        ),
        "late_pre_batch_p_mean_ticks": round(
            _mean([m["late_pre_batch_p_mean_ticks"] for m in per_inst]), 2
        ),
        "early_cohort_odd_qty_instances": sum(1 for m in per_inst if m["early_cohort_qty_is_odd"]),
        "per_instance_stress": per_inst,
    }
    if baseline_dev_items is not None:
        base_ms = [compute_staggered_arrival_metrics(it.instance) for it in baseline_dev_items]
        out["dev_baseline_contrast"] = {
            "instances": len(base_ms),
            "arrival_window_spread_ticks_mean": round(
                _mean([m["arrival_window_spread_ticks"] for m in base_ms]), 2
            ),
            "max_adjacent_gap_ticks_mean": round(
                _mean([m["max_adjacent_gap_ticks"] for m in base_ms]), 2
            ),
            "bimodal_gap_ratio_mean": round(_mean([m["bimodal_gap_ratio"] for m in base_ms]), 4),
            "bimodal_gap_to_batch_p_ratio_mean": round(
                _mean([m["bimodal_gap_to_batch_p_ratio"] for m in base_ms]), 4
            ),
        }
    return out


def check_cross_partition_isolation(
    partition_instances: dict[str, Sequence[dict[str, Any]]],
) -> dict[str, Any]:
    """Audit exact digest, job-relabeling isomorphism, and structural multiset disjointness across partitions."""
    per_part: dict[str, dict[str, set[str]]] = {}
    all_digests: list[tuple[str, str]] = []
    all_isos: list[tuple[str, str]] = []
    all_multisets: list[tuple[str, str]] = []

    for name, insts in sorted(partition_instances.items()):
        ds = {canonical_digest(i) for i in insts}
        isos = {job_isomorphism_hash(i) for i in insts}
        ms = {structural_multiset_hash(i) for i in insts}
        per_part[name] = {"digests": ds, "isos": isos, "multisets": ms}
        for i in insts:
            all_digests.append((name, canonical_digest(i)))
            all_isos.append((name, job_isomorphism_hash(i)))
            all_multisets.append((name, structural_multiset_hash(i)))

    names = sorted(per_part)
    pairwise: dict[str, Any] = {}
    for idx_a in range(len(names)):
        for idx_b in range(idx_a + 1, len(names)):
            a, b = names[idx_a], names[idx_b]
            key = f"{a}__vs__{b}"
            pairwise[key] = {
                "exact_digest_overlap": len(per_part[a]["digests"] & per_part[b]["digests"]),
                "job_iso_overlap": len(per_part[a]["isos"] & per_part[b]["isos"]),
                "structural_multiset_overlap": len(per_part[a]["multisets"] & per_part[b]["multisets"]),
            }

    total_count = len(all_digests)
    unique_digests = len({d for _, d in all_digests})
    unique_isos = len({h for _, h in all_isos})
    unique_multisets = len({h for _, h in all_multisets})
    return {
        "partition_counts": {k: len(partition_instances[k]) for k in names},
        "total_instances": total_count,
        "unique_exact_digests": unique_digests,
        "unique_job_iso_hashes": unique_isos,
        "unique_structural_multiset_hashes": unique_multisets,
        "zero_exact_duplicates": unique_digests == total_count,
        "zero_job_isomorphisms": unique_isos == total_count,
        "pairwise": pairwise,
    }


def compare_v1_dev_against_sample54(
    dev_diag: dict[str, Any],
    dev_items: Sequence[GeneratedInstance],
    sample_54_dir: Path,
) -> dict[str, Any]:
    """Quantitative side-by-side comparison of v1/dev (135) against WP11 sample_54 (54)."""
    s54_diag_full = json.loads((sample_54_dir / "diagnostics.json").read_text(encoding="utf-8"))
    s54_cat = json.loads((sample_54_dir / "catalog.json").read_text(encoding="utf-8"))
    s54_insts = [
        json.loads((sample_54_dir / e["path"]).read_text(encoding="utf-8"))
        for e in s54_cat["entries"]
    ]
    s54 = s54_diag_full["summary"]

    iso_check = check_cross_partition_isolation(
        {"v1_dev": [it.instance for it in dev_items], "wp11_sample_54": s54_insts}
    )

    def _delta(a: float, b: float) -> float:
        return round(a - b, 4)

    return {
        "domain_separation_note": (
            "v1 uses instance-seed@v1 whereas WP11 sample_54 used instance-seed@v0; "
            "therefore v1/dev (135) is intentionally cryptographically disjoint from sample_54 (54) "
            "and provides an independent distributional cross-check."
        ),
        "sample_54_spec_digest": s54_diag_full["generator_spec_digest"],
        "cross_version_isolation": iso_check["pairwise"]["v1_dev__vs__wp11_sample_54"],
        "counts": {
            "v1_dev_instances": dev_diag["n_instances"],
            "sample_54_instances": s54["n_instances"],
            "v1_dev_jobs": dev_diag["n_total_jobs"],
            "sample_54_jobs": s54["n_total_jobs"],
        },
        "qty_and_load": {
            "qty_mean": {
                "v1_dev": dev_diag["qty_and_load"]["qty_mean"],
                "sample_54": s54["qty_and_load"]["qty_mean"],
                "delta": _delta(dev_diag["qty_and_load"]["qty_mean"], s54["qty_and_load"]["qty_mean"]),
                "theoretical": 3.5,
            },
            "qty_std": {
                "v1_dev": dev_diag["qty_and_load"]["qty_std"],
                "sample_54": s54["qty_and_load"]["qty_std"],
                "delta": _delta(dev_diag["qty_and_load"]["qty_std"], s54["qty_and_load"]["qty_std"]),
                "theoretical": 1.7078,
            },
            "odd_qty_fraction": {
                "v1_dev": dev_diag["qty_and_load"]["odd_qty_fraction"],
                "sample_54": s54["qty_and_load"]["odd_qty_fraction"],
                "delta": _delta(
                    dev_diag["qty_and_load"]["odd_qty_fraction"],
                    s54["qty_and_load"]["odd_qty_fraction"],
                ),
                "theoretical": 0.5,
            },
            "total_load_Q_mean_by_n": {
                n_str: {
                    "v1_dev": dev_diag["qty_and_load"]["total_load_Q_by_n"][n_str]["mean"],
                    "sample_54": s54["qty_and_load"]["total_load_Q_by_n"][n_str]["mean"],
                    "delta": _delta(
                        dev_diag["qty_and_load"]["total_load_Q_by_n"][n_str]["mean"],
                        s54["qty_and_load"]["total_load_Q_by_n"][n_str]["mean"],
                    ),
                    "theoretical": round(int(n_str) * 3.5, 3),
                }
                for n_str in ("6", "10", "15")
            },
        },
        "skip_rates_by_L": {
            L_str: {
                "nominal_rate": dev_diag["skip_rates_by_L"][L_str]["nominal_rate"],
                "v1_dev_empirical": dev_diag["skip_rates_by_L"][L_str]["empirical_rate"],
                "sample_54_empirical": s54["skip_rates_by_L"][L_str]["empirical_rate"],
                "v1_dev_within_95_ci": dev_diag["skip_rates_by_L"][L_str]["nominal_within_95_ci"],
                "sample_54_within_95_ci": s54["skip_rates_by_L"][L_str]["nominal_within_95_ci"],
            }
            for L_str in ("1", "2", "5")
        },
        "batch_position": {
            "at_slot_0_rate": {
                "v1_dev": dev_diag["batch_position"]["at_slot_0_rate"],
                "sample_54": s54["batch_position"]["at_slot_0_rate"],
                "expected_uniform": dev_diag["batch_position"]["expected_slot_0_rate_uniform"],
            },
            "at_last_slot_rate": {
                "v1_dev": dev_diag["batch_position"]["at_last_slot_rate"],
                "sample_54": s54["batch_position"]["at_last_slot_rate"],
            },
            "norm_pos_mean": {
                "v1_dev": dev_diag["batch_position"]["norm_pos_mean"],
                "sample_54": s54["batch_position"]["norm_pos_mean"],
                "theoretical": 0.5,
            },
            "within_instance_pos_std_mean": {
                "v1_dev": dev_diag["batch_position"]["within_instance_pos_std_mean"],
                "sample_54": s54["batch_position"]["within_instance_pos_std_mean"],
            },
        },
        "discrete_processing_time": {
            "mean_ticks": {
                "v1_dev": dev_diag["route_and_processing_time"]["discrete_p_mean_ticks"],
                "sample_54": s54["route_and_processing_time"]["discrete_p_mean_ticks"],
                "theoretical": 35.5,
            },
            "std_ticks": {
                "v1_dev": dev_diag["route_and_processing_time"]["discrete_p_std_ticks"],
                "sample_54": s54["route_and_processing_time"]["discrete_p_std_ticks"],
                "theoretical": 20.2052,
            },
        },
        "transport_matrix": {
            "offdiag_mean_ticks": {
                "v1_dev": dev_diag["transport_matrix"]["offdiag_mean_ticks"],
                "sample_54": s54["transport_matrix"]["offdiag_mean_ticks"],
                "theoretical": 5.0,
            },
            "fraction_instances_with_violation": {
                "v1_dev": dev_diag["transport_matrix"]["fraction_instances_with_violation"],
                "sample_54": s54["transport_matrix"]["fraction_instances_with_violation"],
            },
            "pair_violation_rate": {
                "v1_dev": dev_diag["transport_matrix"]["pair_violation_rate"],
                "sample_54": s54["transport_matrix"]["pair_violation_rate"],
            },
        },
        "byte_bounds": {
            "v1_dev_max_bytes": dev_diag["byte_bounds"]["raw_bytes_max"],
            "sample_54_max_bytes": s54["byte_bounds"]["raw_bytes_max"],
            "v1_dev_max_byte_bound": dev_diag["byte_bounds"]["byte_bound_max"],
            "sample_54_max_byte_bound": s54["byte_bounds"]["byte_bound_max"],
            "v1_dev_max_ratio_abs_cap": dev_diag["byte_bounds"]["max_ratio_of_abs_cap"],
            "sample_54_max_ratio_abs_cap": s54["byte_bounds"]["max_ratio_of_abs_cap"],
        },
    }


def build_v1_catalog(
    spec: GeneratorSpecV1,
    items: Sequence[GeneratedInstance],
    *,
    catalog_id: str,
    namespace: str,
    partition_status: str = "dev",
    instances_subdir: str = "instances",
) -> dict[str, Any]:
    """Build an integer-strict v1 dataset catalog with per-stratum counts and rejection totals."""
    entries: list[dict[str, Any]] = []
    stratum_counts: Counter[str] = Counter()
    rej_totals = {
        "skip_job_rejections": 0,
        "skip_loop_rejections": 0,
        "empty_loops_observed": 0,
        "tt_rejections": 0,
        "stress_qty_rejections": 0,
    }

    for item in items:
        hex_id = item.digest.split(":", 1)[1]
        stratum_counts[item.config.key] += 1
        sk = item.provenance["skip_stats"]
        tt = item.provenance["tt_stats"]
        rej_totals["skip_job_rejections"] += int(sk["skip_job_rejections"])
        rej_totals["skip_loop_rejections"] += int(sk["skip_loop_rejections"])
        rej_totals["empty_loops_observed"] += int(sk["empty_loops_observed"])
        rej_totals["tt_rejections"] += int(tt["tt_rejections"])

        entry: dict[str, Any] = {
            "instance_digest": item.digest,
            "path": f"{instances_subdir}/{hex_id}.json",
            "bytes": len(item.raw_bytes),
            "byte_bound": int(item.provenance["byte_bound"]),
            "stratum": item.config.to_dict(),
            "stratum_key": item.config.key,
            "batch_capacity": int(item.provenance["batch_capacity"]),
            "batch_layout": str(item.provenance["batch_layout"]),
            "seed": int(item.seed),
            "namespace": item.namespace,
            "salt": str(item.provenance.get("salt", "")),
            "substream_seeds_sha256": item.provenance["substream_seeds_sha256"],
            "skip_stats": sk,
            "tt_stats": tt,
        }
        if "stress_stats" in item.provenance:
            st = item.provenance["stress_stats"]
            rej_totals["stress_qty_rejections"] += int(st.get("stress_qty_rejections", 0))
            entry["stress_stats"] = st
        entries.append(entry)

    entries.sort(
        key=lambda e: (
            e["stratum"]["n"],
            e["stratum"]["m"],
            e["stratum"]["L"],
            e["batch_capacity"],
            e["batch_layout"],
            e["seed"],
            e["salt"],
        )
    )

    rules_profiles = {}
    for tt_mode in ("per_trip", "per_unit_at_batch"):
        for unload_mode in ("none", "trip_to_supply"):
            rid = f"ding-m0-{tt_mode.replace('_', '-')}-{unload_mode.replace('_', '-')}"
            r_obj = make_ding_m0_rules(rules_id=rid, transport_time=tt_mode, virtual_unload=unload_mode)
            rules_profiles[rid] = canonical_digest(r_obj)

    return {
        "schema": "sapper-lab/dataset-catalog@1",
        "status": partition_status,
        "catalog_id": catalog_id,
        "instance_schema": "fsp-bpm-lb-t/instance@3",
        "namespace": namespace,
        "generator_spec_schema": spec.schema,
        "generator_spec_id": spec.spec_id,
        "generator_spec_version": spec.version,
        "generator_spec_digest": spec.digest(),
        "generator_spec_path": "generator_spec.json",
        "prng_algorithm": spec.seed_strategy.prng_algorithm,
        "instance_domain": spec.seed_strategy.instance_domain,
        "algorithm_domain": spec.seed_strategy.algorithm_domain,
        "compatible_ding_m0_rules_digests": rules_profiles,
        "count": len(entries),
        "unique_digests": len({e["instance_digest"] for e in entries}),
        "per_stratum_counts": {k: stratum_counts[k] for k in sorted(stratum_counts)},
        "rejection_totals": rej_totals,
        "entries": entries,
    }


def write_v1_partition(
    out_dir: Path,
    spec: GeneratorSpecV1,
    items: Sequence[GeneratedInstance],
    *,
    catalog_id: str,
    namespace: str,
    partition_status: str = "dev",
) -> dict[str, Any]:
    """Write canonical instance@3 JCS files, generator_spec.json, and catalog.json."""
    out_dir = Path(out_dir)
    inst_dir = out_dir / "instances"
    inst_dir.mkdir(parents=True, exist_ok=True)

    # Clean stale instance files when writing into an existing directory
    expected_files = {f"{item.digest.split(':', 1)[1]}.json" for item in items}
    for old in inst_dir.glob("*.json"):
        if old.name not in expected_files:
            old.unlink()

    (out_dir / "generator_spec.json").write_text(
        json.dumps(spec.to_dict(), sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    for item in items:
        hex_id = item.digest.split(":", 1)[1]
        (inst_dir / f"{hex_id}.json").write_bytes(item.raw_bytes)

    catalog = build_v1_catalog(
        spec,
        items,
        catalog_id=catalog_id,
        namespace=namespace,
        partition_status=partition_status,
    )
    (out_dir / "catalog.json").write_text(
        json.dumps(catalog, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    return catalog


def write_v1_holdout_spec_only(out_dir: Path, base_spec: GeneratorSpecV1 | None = None) -> dict[str, Any]:
    """Write spec-only holdout directory (STRICTLY ZERO instances generated or written)."""
    if base_spec is None:
        base_spec = ding_replica_v1()
    validate_spec_v1(base_spec)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Enforce spec-only invariant: never leave an instances/ directory in holdout/
    inst_dir = out_dir / "instances"
    if inst_dir.exists():
        raise RuntimeError(f"holdout directory must not contain an instances/ subdirectory: {inst_dir}")

    (out_dir / "generator_spec.json").write_text(
        json.dumps(base_spec.to_dict(), sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    holdout_spec = build_holdout_spec_v1(base_spec)
    (out_dir / "holdout_spec.json").write_text(
        json.dumps(holdout_spec, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    return holdout_spec


def generate_all_v1_partitions(
    out_root: Path,
    *,
    sample_54_dir: Path | None = None,
    smoke: bool = False,
) -> dict[str, Any]:
    """Generate `v1/dev/`, `v1/stress_dev/` (2 families + index), and `v1/holdout/` (spec-only)."""
    out_root = Path(out_root)
    if sample_54_dir is None:
        sample_54_dir = Path(__file__).resolve().parent / "sample_54"

    # 1. dev/ partition
    dev_spec = ding_replica_v1()
    if smoke:
        dev_configs = (DING_27_CONFIGS[0], DING_27_CONFIGS[13], DING_27_CONFIGS[26])
        dev_seeds: tuple[int, ...] = (0, 1)
    else:
        dev_configs = DING_27_CONFIGS
        dev_seeds = DEV_V1_SEEDS

    dev_items = generate_dev_v1(dev_spec, configs=dev_configs, seeds=dev_seeds, namespace="dev")
    dev_dir = out_root / "dev"
    dev_catalog = write_v1_partition(
        dev_dir,
        dev_spec,
        dev_items,
        catalog_id="ding-replica-v1-dev-smoke" if smoke else "ding-replica-v1-dev",
        namespace="dev",
        partition_status="dev_smoke" if smoke else "dev",
    )
    dev_diag = diagnose_batch(dev_items)
    dev_tt_cmp = compare_tt_triangle_modes_v1(
        dev_spec, configs=dev_configs, seeds=dev_seeds, namespace="dev"
    )

    dev_diag_report: dict[str, Any] = {
        "generator_spec_schema": dev_spec.schema,
        "generator_spec_id": dev_spec.spec_id,
        "generator_spec_version": dev_spec.version,
        "generator_spec_digest": dev_spec.digest(),
        "catalog_id": dev_catalog["catalog_id"],
        "namespace": "dev",
        "seeds": list(dev_seeds),
        "per_stratum_counts": dev_catalog["per_stratum_counts"],
        "rejection_totals": dev_catalog["rejection_totals"],
        "summary": {k: v for k, v in dev_diag.items() if k != "per_instance"},
        "tt_triangle_inequality_comparison": dev_tt_cmp,
    }
    if not smoke and (sample_54_dir / "diagnostics.json").exists():
        dev_diag_report["comparison_vs_wp11_sample_54"] = compare_v1_dev_against_sample54(
            dev_diag, dev_items, sample_54_dir
        )
    (dev_dir / "diagnostics.json").write_text(
        json.dumps(dev_diag_report, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )

    # 2. stress_dev/ partitions
    stress_root = out_root / "stress_dev"
    stress_limit = 2 if smoke else None

    bal_spec = stress_balance_capacity_conflict_v1()
    bal_items = generate_stress_family_v1(bal_spec, namespace="stress-dev", limit=stress_limit)
    bal_dir = stress_root / "balance_capacity_conflict"
    bal_catalog = write_v1_partition(
        bal_dir,
        bal_spec,
        bal_items,
        catalog_id="ding-stress-balance-capacity-conflict-v1",
        namespace="stress-dev",
        partition_status="stress_dev",
    )
    bal_base_diag = diagnose_batch(bal_items)
    bal_stress_diag = diagnose_balance_capacity_family(bal_items, baseline_dev_items=dev_items)
    bal_diag_report = {
        "generator_spec_schema": bal_spec.schema,
        "generator_spec_id": bal_spec.spec_id,
        "generator_spec_version": bal_spec.version,
        "generator_spec_digest": bal_spec.digest(),
        "catalog_id": bal_catalog["catalog_id"],
        "namespace": "stress-dev",
        "family": "balance_capacity_conflict",
        "per_stratum_counts": bal_catalog["per_stratum_counts"],
        "rejection_totals": bal_catalog["rejection_totals"],
        "summary": {k: v for k, v in bal_base_diag.items() if k != "per_instance"},
        "stress_metrics": {k: v for k, v in bal_stress_diag.items() if k != "per_instance_stress"},
        "per_instance_stress": bal_stress_diag["per_instance_stress"],
    }
    (bal_dir / "diagnostics.json").write_text(
        json.dumps(bal_diag_report, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )

    stag_spec = stress_staggered_batch_arrival_v1()
    stag_items = generate_stress_family_v1(stag_spec, namespace="stress-dev", limit=stress_limit)
    stag_dir = stress_root / "staggered_batch_arrival"
    stag_catalog = write_v1_partition(
        stag_dir,
        stag_spec,
        stag_items,
        catalog_id="ding-stress-staggered-batch-arrival-v1",
        namespace="stress-dev",
        partition_status="stress_dev",
    )
    stag_base_diag = diagnose_batch(stag_items)
    stag_stress_diag = diagnose_staggered_arrival_family(stag_items, baseline_dev_items=dev_items)
    stag_diag_report = {
        "generator_spec_schema": stag_spec.schema,
        "generator_spec_id": stag_spec.spec_id,
        "generator_spec_version": stag_spec.version,
        "generator_spec_digest": stag_spec.digest(),
        "catalog_id": stag_catalog["catalog_id"],
        "namespace": "stress-dev",
        "family": "staggered_batch_arrival",
        "per_stratum_counts": stag_catalog["per_stratum_counts"],
        "rejection_totals": stag_catalog["rejection_totals"],
        "summary": {k: v for k, v in stag_base_diag.items() if k != "per_instance"},
        "stress_metrics": {k: v for k, v in stag_stress_diag.items() if k != "per_instance_stress"},
        "per_instance_stress": stag_stress_diag["per_instance_stress"],
    }
    (stag_dir / "diagnostics.json").write_text(
        json.dumps(stag_diag_report, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )

    # Combined stress_dev/index.json with cross-family & cross-partition isolation audit
    part_map: dict[str, list[dict[str, Any]]] = {
        "dev": [it.instance for it in dev_items],
        "stress_dev/balance_capacity_conflict": [it.instance for it in bal_items],
        "stress_dev/staggered_batch_arrival": [it.instance for it in stag_items],
    }
    if (sample_54_dir / "catalog.json").exists():
        s54_cat = json.loads((sample_54_dir / "catalog.json").read_text(encoding="utf-8"))
        part_map["wp11_sample_54"] = [
            json.loads((sample_54_dir / e["path"]).read_text(encoding="utf-8"))
            for e in s54_cat["entries"]
        ]
    isolation = check_cross_partition_isolation(part_map)

    stress_index = {
        "schema": "sapper-lab/stress-dev-index@1",
        "namespace": "stress-dev",
        "total_stress_instances": len(bal_items) + len(stag_items),
        "families": [
            {
                "family": "balance_capacity_conflict",
                "dir": "balance_capacity_conflict",
                "generator_spec_id": bal_spec.spec_id,
                "generator_spec_version": bal_spec.version,
                "generator_spec_digest": bal_spec.digest(),
                "count": bal_catalog["count"],
                "unique_digests": bal_catalog["unique_digests"],
                "catalog_path": "balance_capacity_conflict/catalog.json",
                "diagnostics_path": "balance_capacity_conflict/diagnostics.json",
                "spec_path": "balance_capacity_conflict/generator_spec.json",
            },
            {
                "family": "staggered_batch_arrival",
                "dir": "staggered_batch_arrival",
                "generator_spec_id": stag_spec.spec_id,
                "generator_spec_version": stag_spec.version,
                "generator_spec_digest": stag_spec.digest(),
                "count": stag_catalog["count"],
                "unique_digests": stag_catalog["unique_digests"],
                "catalog_path": "staggered_batch_arrival/catalog.json",
                "diagnostics_path": "staggered_batch_arrival/diagnostics.json",
                "spec_path": "staggered_batch_arrival/generator_spec.json",
            },
        ],
        "cross_partition_isolation": isolation,
    }
    (stress_root / "index.json").write_text(
        json.dumps(stress_index, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )

    # 3. holdout/ (SPEC ONLY — zero instances!)
    holdout_dir = out_root / "holdout"
    holdout_spec = write_v1_holdout_spec_only(holdout_dir, dev_spec)

    return {
        "smoke": smoke,
        "dev_spec_digest": dev_spec.digest(),
        "dev_count": dev_catalog["count"],
        "stress_balance_count": bal_catalog["count"],
        "stress_staggered_count": stag_catalog["count"],
        "holdout_instances_generated": holdout_spec["instances_generated"],
        "cross_partition_isolation": {
            "total_instances": isolation["total_instances"],
            "unique_exact_digests": isolation["unique_exact_digests"],
            "unique_job_iso_hashes": isolation["unique_job_iso_hashes"],
            "zero_exact_duplicates": isolation["zero_exact_duplicates"],
            "zero_job_isomorphisms": isolation["zero_job_isomorphisms"],
        },
    }
