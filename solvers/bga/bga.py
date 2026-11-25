"""Batching Genetic Algorithm (BGA) following Ding et al. 2024 (§4).

Pure Python 3 standard library implementation:
- Operation-based encoding (§4.2)
- Hybrid initialization: 80% LRT + 20% Branch-and-Bound OB + SPT (§4.4, Alg. 2)
- Binary tournament selection + elitism + diversity reset (§4.5)
- Neighborhood parent selection (radius 5) (§4.6)
- Adaptive crossover P = (a/A)^3 switching {SPX, TPX, POX} -> MSX (§4.6.1)
- 4 mutation operators: swap, shift, substring shift, inversion (§4.6.2)
- 3-position 5-permutation local search (§4.6.3)
"""

from __future__ import annotations

import itertools
import math
import random
import time
from dataclasses import dataclass
from typing import Any, Callable

from .decoder import DECODER_MODES, FlexibleDecoder
from .model import Problem, needed_virtual_units

_INF = 10**18


@dataclass(frozen=True)
class BGAConfig:
    pop_size: int = 40
    max_iter: int = 100
    lrt_ratio: float = 0.8
    reset_threshold: float = 0.01
    reset_count: int = 10
    neighbor_radius: int = 5
    crossover_exp: int = 3
    local_search: bool = True
    max_bb_nodes: int = 20000
    max_cache_size: int = 100000
    decoder: str = "faithful"

    @classmethod
    def from_params(cls, params: dict[str, Any] | None) -> BGAConfig:
        """Build BGAConfig from runspec@4 params (supports int/str/bool/float)."""
        if not params:
            return cls()

        def _get_int(key: str, default: int, min_val: int | None = None) -> int:
            raw = params.get(key)
            if raw is None:
                return default
            val = int(raw)
            if min_val is not None and val < min_val:
                raise ValueError(f"Parameter {key} must be >= {min_val}, got {val}")
            return val

        def _get_bool(key: str, default: bool) -> bool:
            raw = params.get(key)
            if raw is None:
                return default
            if isinstance(raw, bool):
                return raw
            if isinstance(raw, int):
                return bool(raw)
            if isinstance(raw, str):
                low = raw.strip().lower()
                if low in ("1", "true", "yes", "on"):
                    return True
                if low in ("0", "false", "no", "off"):
                    return False
            raise ValueError(f"Invalid boolean for {key}: {raw!r}")

        pop_size = _get_int("pop_size", cls.pop_size, min_val=2)
        max_iter = _get_int("max_iter", cls.max_iter, min_val=0)
        reset_count = _get_int("reset_count", cls.reset_count, min_val=0)
        neighbor_radius = _get_int("neighbor_radius", cls.neighbor_radius, min_val=1)
        crossover_exp = _get_int("crossover_exp", cls.crossover_exp, min_val=1)
        max_bb_nodes = _get_int("max_bb_nodes", cls.max_bb_nodes, min_val=100)
        local_search = _get_bool("local_search", cls.local_search)

        if "lrt_pct" in params:
            lrt_ratio = max(0.0, min(1.0, int(params["lrt_pct"]) / 100.0))
        elif "lrt_ratio" in params:
            lrt_ratio = max(0.0, min(1.0, float(params["lrt_ratio"])))
        else:
            lrt_ratio = cls.lrt_ratio

        if "reset_threshold_bps" in params:
            reset_threshold = max(0.0, int(params["reset_threshold_bps"]) / 10000.0)
        elif "reset_threshold_pct" in params:
            reset_threshold = max(0.0, int(params["reset_threshold_pct"]) / 100.0)
        elif "reset_threshold" in params:
            reset_threshold = max(0.0, float(params["reset_threshold"]))
        else:
            reset_threshold = cls.reset_threshold

        decoder_raw = params.get("decoder", cls.decoder)
        if not isinstance(decoder_raw, str) or decoder_raw not in DECODER_MODES:
            raise ValueError(
                f"Invalid decoder mode {decoder_raw!r} (expected one of {DECODER_MODES})"
            )

        return cls(
            pop_size=pop_size,
            max_iter=max_iter,
            lrt_ratio=lrt_ratio,
            reset_threshold=reset_threshold,
            reset_count=reset_count,
            neighbor_radius=neighbor_radius,
            crossover_exp=crossover_exp,
            local_search=local_search,
            max_bb_nodes=max_bb_nodes,
            decoder=decoder_raw,
        )


@dataclass
class BGAResult:
    best_chromosome: list[int] | None
    best_objective: int | None
    best_schedule: dict[str, Any] | None
    fe: int
    unique_decodes: int
    iterations_completed: int
    elapsed_seconds: float
    stop_reason: str  # "max_iter" | "deadline" | "infeasible"


def _random_chromosome(job_lens: list[int], rng: random.Random) -> list[int]:
    chrom: list[int] = []
    for j_idx, length in enumerate(job_lens):
        chrom.extend([j_idx] * length)
    rng.shuffle(chrom)
    return chrom


def _lrt_chromosome(problem: Problem, rng: random.Random) -> list[int]:
    """Longest Remaining Time (LRT) initialization (§4.4(1))."""
    items: list[tuple[int, float, int]] = []  # (-remaining_time, tie_break, job_idx)
    buf_idx = problem.buffer_idx
    for job in problem.jobs:
        route = job.route
        # Compute nominal (transport + processing) per op, ignoring congestion.
        op_costs: list[int] = []
        prev_m = buf_idx
        for op in route:
            t_cost = 0 if prev_m == op.machine_idx else problem.transport_duration(
                prev_m, op.machine_idx, job.qty
            )
            op_costs.append(t_cost + op.p)
            prev_m = op.machine_idx
        # Suffix sums = remaining time from each op through end of job.
        rem = 0
        rem_list = [0] * len(route)
        for k in range(len(route) - 1, -1, -1):
            rem += op_costs[k]
            rem_list[k] = rem
        for k in range(len(route)):
            # Tiny deterministic-per-seed tie-breaker preserves exact LRT order
            # when remaining times differ while breaking ties randomly.
            items.append((-rem_list[k], rng.random(), job.idx))
    items.sort()
    return [job_idx for _, _, job_idx in items]


def _bb_optimal_batching(
    items: list[tuple[int, int, int, int]],  # (job_idx, op_idx, qty, p)
    cap: int,
    layout: str,
    target_count: int,
    max_nodes: int,
) -> list[list[list[tuple[int, int, int, int]]]]:
    """Branch-and-Bound optimal batching (Ding 2024 Algorithm 2).

    Minimizes lexicographically (num_batches, num_batches_needing_virtual),
    respecting batch capacity, layout balanceability, and at-most-one-op-per-job-per-batch.
    Returns a list of batchings, each a list of batches (each batch a list of items).
    """
    n = len(items)
    if n == 0:
        return []
    # Sort descending by qty so tightest bin-packing bound is reached immediately.
    sorted_items = sorted(items, key=lambda x: (-x[2], x[3], x[0], x[1]))

    # Compute lower bound on batch count.
    total_q = sum(x[2] for x in sorted_items)
    job_counts: dict[int, int] = {}
    for x in sorted_items:
        job_counts[x[0]] = job_counts.get(x[0], 0) + 1
    lb_batches = max(math.ceil(total_q / cap), max(job_counts.values()))

    bound1 = n + 1
    bound2 = n + 1
    results: list[list[int]] = []
    nodes = 0

    sums: list[int] = [0] * n
    batch_jobs: list[set[int]] = [set() for _ in range(n)]
    path: list[int] = [0] * n

    def backtrack(level: int, num_used: int) -> None:
        nonlocal bound1, bound2, nodes
        if nodes >= max_nodes:
            return
        nodes += 1

        if level == n:
            num1 = num_used
            num2 = 0
            for b in range(num_used):
                nv = needed_virtual_units(sums[b], cap, layout)
                if nv is None:
                    return
                num2 += nv
            if num1 < bound1 or (num1 == bound1 and num2 < bound2):
                bound1 = num1
                bound2 = num2
                results.clear()
                results.append(list(path))
            elif num1 == bound1 and num2 == bound2 and len(results) < target_count:
                results.append(list(path))
            return

        # Early stop once we have enough provably optimal (lb_batches, 0) solutions.
        if bound1 <= lb_batches and bound2 == 0 and len(results) >= target_count:
            return

        j_idx, _, q, _ = sorted_items[level]
        # Try placing into existing batches 0..num_used-1 or opening batch num_used.
        max_b = num_used if num_used < bound1 else bound1 - 1
        for b in range(max_b + 1):
            if b >= n:
                break
            if b == num_used and (num_used + 1) > bound1:
                continue
            if sums[b] + q > cap:
                continue
            if j_idx in batch_jobs[b]:
                continue
            # Symmetry breaking: if b is empty (new batch), we only open num_used.
            sums[b] += q
            batch_jobs[b].add(j_idx)
            path[level] = b
            backtrack(level + 1, num_used + 1 if b == num_used else num_used)
            batch_jobs[b].remove(j_idx)
            sums[b] -= q
            if nodes >= max_nodes:
                return
            if bound1 <= lb_batches and bound2 == 0 and len(results) >= target_count:
                return

    # Root: place item 0 into batch 0 (symmetry breaking).
    j0, _, q0, _ = sorted_items[0]
    if q0 > cap:
        return []
    sums[0] = q0
    batch_jobs[0].add(j0)
    path[0] = 0
    backtrack(1, 1)

    decoded: list[list[list[tuple[int, int, int, int]]]] = []
    for p_arr in results:
        k_b = max(p_arr) + 1
        batches: list[list[tuple[int, int, int, int]]] = [[] for _ in range(k_b)]
        for idx_i, b_i in enumerate(p_arr):
            batches[b_i].append(sorted_items[idx_i])
        decoded.append(batches)
    return decoded


def _build_ob_chromosomes(
    problem: Problem,
    count: int,
    max_bb_nodes: int,
    rng: random.Random,
) -> list[list[int]]:
    """Generate `count` chromosomes via Optimal Batching (OB) + SPT (§4.4(2)).

    Gracefully falls back to random valid chromosomes if the instance has
    0 batch ops, 1 job, or B&B finds no balanced assignment.
    """
    job_lens = [len(j.route) for j in problem.jobs]
    if count <= 0:
        return []
    if len(problem.jobs) <= 1 or problem.total_batch_ops == 0:
        return [_random_chromosome(job_lens, rng) for _ in range(count)]

    # Run B&B per batch machine (standard Ding instances have 1 batch machine).
    per_machine_solutions: dict[int, list[list[list[tuple[int, int, int, int]]]]] = {}
    for m_idx in problem.batch_machine_indices:
        m = problem.machines[m_idx]
        assert m.layout is not None
        b_items: list[tuple[int, int, int, int]] = []
        for job in problem.jobs:
            for op in job.route:
                if op.machine_idx == m_idx:
                    b_items.append((job.idx, op.op_idx, job.qty, op.p))
        if not b_items:
            continue
        sols = _bb_optimal_batching(
            b_items,
            cap=m.capacity,
            layout=m.layout,
            target_count=max(count, 8),
            max_nodes=max_bb_nodes,
        )
        if not sols:
            return [_random_chromosome(job_lens, rng) for _ in range(count)]
        per_machine_solutions[m_idx] = sols

    if not per_machine_solutions:
        return [_random_chromosome(job_lens, rng) for _ in range(count)]

    chroms: list[list[int]] = []
    for idx_c in range(count):
        # Assign ordered keys to batch ops so that within-batch and between-batch
        # SPT ordering is preserved while non-batch ops are randomly inserted
        # before/between/after each job's batch ops without shifting op indices.
        op_keys: dict[tuple[int, int], float] = {}
        # Collect ordered batch ops across batch machines.
        ordered_batch_ops: list[tuple[int, int]] = []
        for m_idx, sols in per_machine_solutions.items():
            batches = sols[idx_c % len(sols)]
            # Sort within each batch by SPT (op.p ascending, then qty/job).
            sorted_batches = [
                sorted(b, key=lambda x: (x[3], x[2], rng.random())) for b in batches
            ]
            # Sort batches by SPT (max p in batch ascending, then batch size ascending).
            sorted_batches.sort(key=lambda b: (max(x[3] for x in b), len(b), rng.random()))
            for b in sorted_batches:
                for j_idx, o_idx, _, _ in b:
                    ordered_batch_ops.append((j_idx, o_idx))

        # Place batch ops tightly around [0.4, 0.6] in exact SPT batch order.
        n_bo = len(ordered_batch_ops)
        step = 0.2 / max(n_bo, 1)
        for pos, (j_idx, o_idx) in enumerate(ordered_batch_ops):
            op_keys[(j_idx, o_idx)] = 0.4 + (pos + 0.5) * step

        # Ensure within-job monotonicity of batch op keys (if a job visits batch
        # machines multiple times, sort that job's batch keys in op_idx order).
        for job in problem.jobs:
            j_bops = [op.op_idx for op in job.route if (job.idx, op.op_idx) in op_keys]
            if len(j_bops) >= 2:
                ks = sorted(op_keys[(job.idx, oi)] for oi in j_bops)
                for oi, k_val in zip(j_bops, ks):
                    op_keys[(job.idx, oi)] = k_val

        # Randomly insert each job's non-batch ops strictly within the key intervals
        # delimited by that job's batch ops.
        all_keyed: list[tuple[float, int, int]] = []
        for job in problem.jobs:
            L_j = len(job.route)
            b_positions = [oi for oi in range(L_j) if (job.idx, oi) in op_keys]
            # Partition 0..L_j-1 into segments between batch ops.
            prev_oi = -1
            prev_key = 0.0
            for b_oi in b_positions + [L_j]:
                hi_key = op_keys[(job.idx, b_oi)] if b_oi < L_j else 1.0
                seg_len = b_oi - prev_oi - 1
                if seg_len > 0:
                    # Sample seg_len keys strictly inside (prev_key, hi_key) and sort
                    # them so job op indices remain exact.
                    span = hi_key - prev_key
                    raw_ks = sorted(
                        prev_key + span * (0.01 + 0.98 * rng.random()) for _ in range(seg_len)
                    )
                    for offset, k_val in enumerate(raw_ks):
                        oi = prev_oi + 1 + offset
                        all_keyed.append((k_val, job.idx, oi))
                if b_oi < L_j:
                    all_keyed.append((hi_key, job.idx, b_oi))
                prev_oi = b_oi
                prev_key = hi_key

        all_keyed.sort()
        chroms.append([j_idx for _, j_idx, _ in all_keyed])
    return chroms


def _legalize(child: list[int], target_counts: list[int], rng: random.Random) -> list[int]:
    """Repair an operation-based chromosome to restore exact per-job op counts (§4.6.1)."""
    n_jobs = len(target_counts)
    counts = [0] * n_jobs
    for g in child:
        counts[g] += 1

    deficits: list[int] = []
    excess_jobs: set[int] = set()
    for j in range(n_jobs):
        diff = counts[j] - target_counts[j]
        if diff < 0:
            deficits.extend([j] * (-diff))
        elif diff > 0:
            excess_jobs.add(j)

    if not deficits:
        return child

    rng.shuffle(deficits)
    # Collect positions belonging to jobs with excess occurrences.
    excess_positions: dict[int, list[int]] = {j: [] for j in excess_jobs}
    for pos, g in enumerate(child):
        if g in excess_positions:
            excess_positions[g].append(pos)

    replace_positions: list[int] = []
    for j, positions in excess_positions.items():
        excess_n = counts[j] - target_counts[j]
        picked = rng.sample(positions, excess_n)
        replace_positions.extend(picked)

    rng.shuffle(replace_positions)
    for pos, new_job in zip(replace_positions, deficits):
        child[pos] = new_job
    return child


def _crossover_spx(
    p1: list[int],
    p2: list[int],
    target_counts: list[int],
    rng: random.Random,
) -> tuple[list[int], list[int]]:
    L = len(p1)
    if L < 2:
        return list(p1), list(p2)
    pt = rng.randint(1, L - 1)
    c1 = _legalize(p1[:pt] + p2[pt:], target_counts, rng)
    c2 = _legalize(p2[:pt] + p1[pt:], target_counts, rng)
    return c1, c2


def _crossover_tpx(
    p1: list[int],
    p2: list[int],
    target_counts: list[int],
    rng: random.Random,
) -> tuple[list[int], list[int]]:
    L = len(p1)
    if L < 3:
        return _crossover_spx(p1, p2, target_counts, rng)
    a, b = sorted(rng.sample(range(1, L), 2))
    c1 = _legalize(p1[:a] + p2[a:b] + p1[b:], target_counts, rng)
    c2 = _legalize(p2[:a] + p1[a:b] + p2[b:], target_counts, rng)
    return c1, c2


def _crossover_pox(
    p1: list[int],
    p2: list[int],
    n_jobs: int,
    rng: random.Random,
) -> tuple[list[int], list[int]]:
    if n_jobs < 2:
        return list(p1), list(p2)
    k = rng.randint(1, n_jobs - 1)
    keep_set = set(rng.sample(range(n_jobs), k))

    def _build(a: list[int], b: list[int]) -> list[int]:
        fill_iter = (g for g in b if g not in keep_set)
        return [g if g in keep_set else next(fill_iter) for g in a]

    return _build(p1, p2), _build(p2, p1)


def _crossover_msx(
    p_worse: list[int],
    ms_worse: int,
    p_better: list[int],
    evaluate: Callable[[list[int]], int],
    deadline_hit: Callable[[], bool],
) -> list[list[int]]:
    """Modified Swap Crossover (MSX) (Ding 2024 §4.6.1, Fig. 5(d)).

    Transforms worse parent P1 into better parent P2 via sequential swaps,
    recording every intermediate solution strictly better than P1 and distinct
    from P2, returning up to the top 2 offspring.
    """
    L = len(p_worse)
    c = list(p_worse)
    candidates: list[tuple[int, list[int]]] = []
    for u in range(L):
        if deadline_hit():
            break
        target = p_better[u]
        if c[u] != target:
            # Find first position v > u in c where c[v] == target.
            v = c.index(target, u + 1)
            c[u], c[v] = c[v], c[u]
            if c != p_better:
                ms = evaluate(c)
                if ms < ms_worse:
                    candidates.append((ms, list(c)))
    candidates.sort(key=lambda item: item[0])
    return [chrom for _, chrom in candidates[:2]]


def _mutate(chrom: list[int], rng: random.Random) -> list[int]:
    """Apply one of 4 mutation operators chosen uniformly at random (§4.6.2)."""
    L = len(chrom)
    c = list(chrom)
    if L < 2:
        return c
    op = rng.randint(0, 3)
    if op == 0:
        # Swap mutation.
        i, j = rng.sample(range(L), 2)
        c[i], c[j] = c[j], c[i]
    elif op == 1:
        # Shift mutation (single element relocation).
        i = rng.randrange(L)
        val = c.pop(i)
        j = rng.randrange(L)
        if j == i:
            j = (j + 1) % L
        c.insert(j, val)
    elif op == 2:
        # Substring shift mutation.
        if L == 2:
            c[0], c[1] = c[1], c[0]
        else:
            a = rng.randrange(L)
            max_len = min(L - 1, max(1, L // 2))
            seg_len = rng.randint(1, max_len)
            b = min(L, a + seg_len)
            if b - a == L:
                b -= 1
            seg = c[a:b]
            rest = c[:a] + c[b:]
            ins = rng.randrange(len(rest) + 1)
            if ins == a and len(rest) > 0:
                ins = (ins + 1) % (len(rest) + 1)
            c = rest[:ins] + seg + rest[ins:]
    else:
        # Inversion mutation.
        i, j = sorted(rng.sample(range(L), 2))
        c[i : j + 1] = reversed(c[i : j + 1])
    return c


class BGASolver:
    """Full Batching Genetic Algorithm solver for ding-m0."""

    def __init__(self, problem: Problem, config: BGAConfig | None = None) -> None:
        self.problem = problem
        self.config = config or BGAConfig()
        self.decoder = FlexibleDecoder(problem, mode=self.config.decoder)

    def solve(
        self,
        seed: int = 0,
        wall_seconds: float | None = None,
        on_improvement: Callable[[int, dict[str, Any], int, int, float], None] | None = None,
        on_iteration: Callable[[int, int | None, int, float], None] | None = None,
    ) -> BGAResult:
        """Run BGA deterministically for `seed`, invoking callbacks on improvements."""
        t0 = time.monotonic()
        soft_deadline: float | None = None
        if wall_seconds is not None and wall_seconds > 0:
            margin = min(1.0, max(0.05, wall_seconds * 0.05))
            soft_deadline = t0 + max(0.01, wall_seconds - margin)

        def deadline_hit() -> bool:
            return soft_deadline is not None and time.monotonic() >= soft_deadline

        rng = random.Random(seed)
        problem = self.problem
        cfg = self.config
        n_jobs = len(problem.jobs)
        job_lens = [len(j.route) for j in problem.jobs]
        L = problem.total_ops

        # Fitness evaluation counter & memoization cache.
        fe = 0
        unique_decodes = 0
        cache: dict[tuple[int, ...], int] = {}

        best_chrom: list[int] | None = None
        best_obj: int = _INF
        best_sched: dict[str, Any] | None = None
        current_iter = 0

        def evaluate(chrom: list[int]) -> int:
            nonlocal fe, unique_decodes, best_chrom, best_obj, best_sched
            fe += 1
            key = tuple(chrom)
            cached = cache.get(key)
            if cached is not None:
                return cached
            unique_decodes += 1
            ms = self.decoder.decode_makespan(chrom)
            val = _INF if ms is None else ms
            if len(cache) < cfg.max_cache_size:
                cache[key] = val
            if val < best_obj:
                sched = self.decoder.decode_schedule(chrom)
                if sched is not None:
                    best_obj = val
                    best_chrom = list(chrom)
                    best_sched = sched
                    if on_improvement is not None:
                        on_improvement(
                            val,
                            sched,
                            fe,
                            current_iter,
                            time.monotonic() - t0,
                        )
            return val

        # 1. Hybrid Population Initialization (§4.4): 80% LRT + 20% OB.
        n_lrt = round(cfg.pop_size * cfg.lrt_ratio)
        n_ob = cfg.pop_size - n_lrt
        population: list[list[int]] = []
        for _ in range(n_lrt):
            population.append(_lrt_chromosome(problem, rng))
        population.extend(_build_ob_chromosomes(problem, n_ob, cfg.max_bb_nodes, rng))

        # Initial evaluation.
        fitness: list[int] = [evaluate(ind) for ind in population]

        # If every single individual in the initial population is infeasible, try a
        # quick batch of random chromosomes; if still none feasible, return early.
        if best_obj >= _INF:
            for _ in range(max(10, cfg.pop_size)):
                if deadline_hit():
                    break
                rc = _random_chromosome(job_lens, rng)
                ms = evaluate(rc)
                if ms < _INF:
                    population.append(rc)
                    fitness.append(ms)
                    break
            if best_obj >= _INF:
                return BGAResult(
                    best_chromosome=None,
                    best_objective=None,
                    best_schedule=None,
                    fe=fe,
                    unique_decodes=unique_decodes,
                    iterations_completed=0,
                    elapsed_seconds=time.monotonic() - t0,
                    stop_reason="deadline" if deadline_hit() else "infeasible",
                )

        # Main generational loop (Fig. 2).
        iterations_completed = 0
        stop_reason = "max_iter"
        A = max(cfg.max_iter, 1)

        for a in range(1, cfg.max_iter + 1):
            if deadline_hit():
                stop_reason = "deadline"
                break
            current_iter = a

            # 2. Selection: Elitism (keep best) + Binary Tournament (§4.5).
            pop_n = len(population)
            best_idx = min(range(pop_n), key=lambda idx: fitness[idx])
            selected_pop: list[list[int]] = [list(population[best_idx])]
            selected_fit: list[int] = [fitness[best_idx]]

            for _ in range(cfg.pop_size - 1):
                i1 = rng.randrange(pop_n)
                i2 = rng.randrange(pop_n)
                win = i1 if fitness[i1] <= fitness[i2] else i2
                selected_pop.append(list(population[win]))
                selected_fit.append(fitness[win])

            population = selected_pop
            fitness = selected_fit

            # 3. Diversity Reset (§4.5): if (max - min) / mean < reset_threshold,
            # inject reset_count random chromosomes.
            finite_fits = [f for f in fitness if f < _INF]
            if finite_fits and cfg.reset_count > 0:
                mean_f = sum(finite_fits) / len(finite_fits)
                if mean_f > 0.0:
                    spread = (max(finite_fits) - min(finite_fits)) / mean_f
                    if spread < cfg.reset_threshold:
                        for _ in range(cfg.reset_count):
                            if deadline_hit():
                                break
                            rc = _random_chromosome(job_lens, rng)
                            population.append(rc)
                            fitness.append(evaluate(rc))

            if deadline_hit():
                stop_reason = "deadline"
                break

            # 4. Population Updating (§4.6): sort by makespan, neighborhood parents,
            # adaptive crossover, 4 mutations, combine with parents.
            order = sorted(range(len(population)), key=lambda idx: fitness[idx])
            population = [population[idx] for idx in order]
            fitness = [fitness[idx] for idx in order]

            cur_n = len(population)
            p_msx = (a / A) ** cfg.crossover_exp
            num_pairs = max(1, cfg.pop_size // 2)
            offspring_pop: list[list[int]] = []
            offspring_fit: list[int] = []

            if cur_n >= 2 and L >= 2:
                for _ in range(num_pairs):
                    if deadline_hit():
                        break
                    i1 = rng.randrange(cur_n)
                    lo = max(0, i1 - cfg.neighbor_radius)
                    hi = min(cur_n - 1, i1 + cfg.neighbor_radius)
                    if hi == lo:
                        continue
                    i2 = rng.randrange(lo, hi + 1)
                    if i2 == i1:
                        i2 = i1 + 1 if i1 < hi else i1 - 1
                    p1, f1 = population[i1], fitness[i1]
                    p2, f2 = population[i2], fitness[i2]

                    # Adaptive crossover (§4.6.1).
                    if rng.random() < p_msx:
                        if f1 >= f2:
                            raw_children = _crossover_msx(p1, f1, p2, evaluate, deadline_hit)
                        else:
                            raw_children = _crossover_msx(p2, f2, p1, evaluate, deadline_hit)
                    else:
                        op_choice = rng.randint(0, 2)
                        if op_choice == 0:
                            c1, c2 = _crossover_spx(p1, p2, job_lens, rng)
                        elif op_choice == 1:
                            c1, c2 = _crossover_tpx(p1, p2, job_lens, rng)
                        else:
                            c1, c2 = _crossover_pox(p1, p2, n_jobs, rng)
                        raw_children = [c1, c2]

                    # Mutation (§4.6.2): apply 1 random mutation to each child;
                    # keep children distinct from both parents.
                    for child in raw_children:
                        if deadline_hit():
                            break
                        mutated = _mutate(child, rng)
                        if mutated != p1 and mutated != p2:
                            offspring_pop.append(mutated)
                            offspring_fit.append(evaluate(mutated))

            population.extend(offspring_pop)
            fitness.extend(offspring_fit)

            # 5. Local Search (§4.6.3): 3 random positions -> up to 5 unique
            # permutations; accept strictly better replacement.
            if cfg.local_search and L >= 3 and n_jobs >= 2:
                for idx_ind in range(len(population)):
                    if deadline_hit():
                        stop_reason = "deadline"
                        break
                    ind = population[idx_ind]
                    ind_fit = fitness[idx_ind]
                    pos0, pos1, pos2 = sorted(rng.sample(range(L), 3))
                    vals = (ind[pos0], ind[pos1], ind[pos2])
                    # All unique non-identity permutations of those 3 values (at most 5).
                    unique_perms = {p for p in itertools.permutations(vals) if p != vals}
                    if not unique_perms:
                        continue
                    best_local_fit = ind_fit
                    best_local_chrom: list[int] | None = None
                    for perm in unique_perms:
                        if deadline_hit():
                            stop_reason = "deadline"
                            break
                        cand = list(ind)
                        cand[pos0], cand[pos1], cand[pos2] = perm
                        c_fit = evaluate(cand)
                        if c_fit < best_local_fit:
                            best_local_fit = c_fit
                            best_local_chrom = cand
                    if best_local_chrom is not None:
                        population[idx_ind] = best_local_chrom
                        fitness[idx_ind] = best_local_fit

            iterations_completed = a
            if on_iteration is not None:
                on_iteration(
                    a,
                    best_obj if best_obj < _INF else None,
                    fe,
                    time.monotonic() - t0,
                )
            if stop_reason == "deadline":
                break

        return BGAResult(
            best_chromosome=best_chrom,
            best_objective=best_obj if best_obj < _INF else None,
            best_schedule=best_sched,
            fe=fe,
            unique_decodes=unique_decodes,
            iterations_completed=iterations_completed,
            elapsed_seconds=time.monotonic() - t0,
            stop_reason=stop_reason,
        )


def solve_instance(
    instance: dict[str, Any],
    rules: dict[str, Any],
    seed: int = 0,
    params: dict[str, Any] | None = None,
    wall_seconds: float | None = None,
) -> BGAResult:
    """Convenience entry point solving an in-memory instance + rules pair."""
    problem = Problem.from_dicts(instance, rules)
    config = BGAConfig.from_params(params)
    solver = BGASolver(problem, config)
    return solver.solve(seed=seed, wall_seconds=wall_seconds)
