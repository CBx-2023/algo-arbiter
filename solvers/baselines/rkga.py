"""Baseline A: Biased Random-Key Genetic Algorithm (RKGA / BRKGA) for ding-m0.

Why RKGA (explicitly distinct from Ding et al. 2024 §5.3.4 comparators):
  Ding et al. (2024) §5.3.4 (p. 346, Tables 6-7) cites three external algorithms
  (IMOEA/D [11], MCO-GA [37], IGA [38]) solely by name and iteration counts
  (200 / 200 / 100), omitting population sizes, operator probabilities, multi-
  objective reduction (for IMOEA/D), and crucially how each HFSP/FJSP algorithm
  was adapted to FSP-BPM&LB&T's triple constraints and decoding. Per M1-6
  protocol, rather than fabricating undocumented paper adaptations, Baseline A
  is implemented as a clean, general-purpose Biased Random-Key Genetic Algorithm
  (Bean 1994; Goncalves & Resende 2011) with distinct naming and zero BGA-
  specific initialization/crossover/local-search heuristics.

Algorithm summary (pure Python 3 stdlib):
  1. Representation: real-valued key vector u in [0, 1)^L (L = total operations),
     partitioned by job. Within each job, keys are sorted ascending to guarantee
     intra-job precedence 0 < 1 < ... < L_j - 1 without repair/legalization.
     Sorting all L operations globally by (key, job_idx, op_idx) yields a valid
     operation priority sequence.
  2. Schedule builder: left-to-right greedy batch grouping along each batch
     machine's arrival sequence (with exact contiguous DP fallback when greedy
     leaves an unbalanceable group, plus multi-batch-machine deadlock splitting)
     coupled with an event-driven ding-m0 simulator producing strictly valid
     schedule@3 objects under all rules@3 variants.
  3. Evolution: uniform random initialization; elitism (top 20%); biased
     parameterized uniform crossover (elite parent with probability 0.70,
     non-elite parent with probability 0.30); uniform random mutants (15%).

CLI entrypoint: `python3 -B -m solvers.baselines.rkga`
"""

from __future__ import annotations

import random
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable

from .io_contract import build_common_arg_parser, compute_soft_deadline, run_solver_cli
from .model import IdAllocator, Problem, needed_virtual_units

_INF = 10**18
_MAX_DEADLOCK_REPAIRS = 16


@dataclass(frozen=True)
class _BatchSpec:
    batch_uid: int
    machine_idx: int
    members: tuple[tuple[int, int], ...]
    need_virtual: int
    duration: int


def _group_ops_dp(
    seq: list[tuple[int, int]],
    problem: Problem,
    machine_idx: int,
) -> list[list[tuple[int, int]]] | None:
    """Exact contiguous DP minimizing (num_batches, num_virtual) as fallback."""
    n = len(seq)
    if n == 0:
        return []
    m = problem.machines[machine_idx]
    cap = m.capacity
    layout = m.layout
    assert layout is not None

    dp: list[tuple[int, int, int] | None] = [None] * (n + 1)
    dp[n] = (0, 0, n)

    for i in range(n - 1, -1, -1):
        seen_jobs: set[int] = set()
        total_q = 0
        best: tuple[int, int, int] | None = None
        for j in range(i, n):
            job_idx, _ = seq[j]
            if job_idx in seen_jobs:
                break
            q = problem.jobs[job_idx].qty
            if total_q + q > cap:
                break
            seen_jobs.add(job_idx)
            total_q += q
            nv = needed_virtual_units(total_q, cap, layout)
            if nv is None:
                continue
            nxt = dp[j + 1]
            if nxt is None:
                continue
            cand = (nxt[0] + 1, nxt[1] + nv, j + 1)
            if best is None or cand < best:
                best = cand
        dp[i] = best

    if dp[0] is None:
        return None

    groups: list[list[tuple[int, int]]] = []
    idx = 0
    while idx < n:
        entry = dp[idx]
        assert entry is not None
        nxt_idx = entry[2]
        groups.append(seq[idx:nxt_idx])
        idx = nxt_idx
    return groups


def _group_batch_ops_ltr(
    seq: list[tuple[int, int]],
    problem: Problem,
    machine_idx: int,
) -> list[list[tuple[int, int]]] | None:
    """Left-to-right greedy batch grouping along sequence, with exact DP fallback."""
    if not seq:
        return []
    m = problem.machines[machine_idx]
    cap = m.capacity
    layout = m.layout
    assert layout is not None
    avoid_odd_full = layout == "cross" and (cap % 2 == 1)

    groups: list[list[tuple[int, int]]] = []
    cur: list[tuple[int, int]] = []
    cur_jobs: set[int] = set()
    cur_qty = 0

    for item in seq:
        job_idx, _ = item
        q = problem.jobs[job_idx].qty
        can_add = (
            job_idx not in cur_jobs
            and cur_qty + q <= cap
            and not (avoid_odd_full and (cur_qty + q == cap))
        )
        if can_add:
            cur.append(item)
            cur_jobs.add(job_idx)
            cur_qty += q
        else:
            if cur:
                groups.append(cur)
            cur = [item]
            cur_jobs = {job_idx}
            cur_qty = q

    if cur:
        groups.append(cur)

    for g in groups:
        rq = sum(problem.jobs[ji].qty for ji, _ in g)
        if needed_virtual_units(rq, cap, layout) is None:
            return _group_ops_dp(seq, problem, machine_idx)
    return groups


def _build_batch_plan_ltr(
    problem: Problem,
    queue: list[tuple[int, int]],
) -> tuple[dict[tuple[int, int], _BatchSpec], list[_BatchSpec]] | None:
    if not problem.batch_machine_indices:
        return {}, []
    per_machine: dict[int, list[tuple[int, int]]] = {
        m_idx: [] for m_idx in problem.batch_machine_indices
    }
    for item in queue:
        j_idx, o_idx = item
        m_idx = problem.jobs[j_idx].route[o_idx].machine_idx
        if m_idx in per_machine:
            per_machine[m_idx].append(item)

    op_to_batch: dict[tuple[int, int], _BatchSpec] = {}
    all_batches: list[_BatchSpec] = []
    uid = 0
    for m_idx in problem.batch_machine_indices:
        seq = per_machine[m_idx]
        if not seq:
            continue
        groups = _group_batch_ops_ltr(seq, problem, m_idx)
        if groups is None:
            return None
        m = problem.machines[m_idx]
        assert m.layout is not None
        for g in groups:
            rq = sum(problem.jobs[ji].qty for ji, _ in g)
            nv = needed_virtual_units(rq, m.capacity, m.layout)
            if nv is None:
                return None
            dur = max(problem.jobs[ji].route[oi].p for ji, oi in g)
            spec = _BatchSpec(
                batch_uid=uid,
                machine_idx=m_idx,
                members=tuple(g),
                need_virtual=nv,
                duration=dur,
            )
            uid += 1
            all_batches.append(spec)
            for mem in g:
                op_to_batch[mem] = spec
    return op_to_batch, all_batches


def _split_batch_for_deadlock(
    problem: Problem,
    op_to_batch: dict[tuple[int, int], _BatchSpec],
    all_batches: list[_BatchSpec],
    blocked_uid: int,
    arrived_set: set[tuple[int, int]],
) -> tuple[dict[tuple[int, int], _BatchSpec], list[_BatchSpec]] | None:
    target = next((b for b in all_batches if b.batch_uid == blocked_uid), None)
    if target is None:
        return None
    arrived = [mem for mem in target.members if mem in arrived_set]
    unarrived = [mem for mem in target.members if mem not in arrived_set]
    if not arrived or not unarrived:
        return None

    m = problem.machines[target.machine_idx]
    assert m.layout is not None
    q1 = sum(problem.jobs[ji].qty for ji, _ in arrived)
    q2 = sum(problem.jobs[ji].qty for ji, _ in unarrived)
    nv1 = needed_virtual_units(q1, m.capacity, m.layout)
    nv2 = needed_virtual_units(q2, m.capacity, m.layout)
    if nv1 is None or nv2 is None:
        return None

    next_uid = max((b.batch_uid for b in all_batches), default=-1) + 1
    b1 = _BatchSpec(
        batch_uid=target.batch_uid,
        machine_idx=target.machine_idx,
        members=tuple(arrived),
        need_virtual=nv1,
        duration=max(problem.jobs[ji].route[oi].p for ji, oi in arrived),
    )
    b2 = _BatchSpec(
        batch_uid=next_uid,
        machine_idx=target.machine_idx,
        members=tuple(unarrived),
        need_virtual=nv2,
        duration=max(problem.jobs[ji].route[oi].p for ji, oi in unarrived),
    )

    new_all: list[_BatchSpec] = []
    for b in all_batches:
        if b.batch_uid == blocked_uid:
            new_all.append(b1)
            new_all.append(b2)
        else:
            new_all.append(b)
    new_map = dict(op_to_batch)
    for mem in arrived:
        new_map[mem] = b1
    for mem in unarrived:
        new_map[mem] = b2
    return new_map, new_all


class SequenceScheduleBuilder:
    """Self-contained ding-m0 schedule@3 simulator from a precedence-feasible op sequence."""

    def __init__(self, problem: Problem) -> None:
        self.problem = problem
        self._machines = problem.machines
        self._jobs = problem.jobs
        self._buf_idx = problem.buffer_idx
        self._unload_trip = problem.rules.virtual_unload == "trip_to_supply"
        self._per_unit = problem.rules.transport_time == "per_unit_at_batch"
        self._is_batch = tuple(m.kind == "batch" for m in problem.machines)
        self._is_discrete = tuple(m.kind == "discrete" for m in problem.machines)
        self._tt = problem.tt_matrix
        self._job_qtys = tuple(j.qty for j in problem.jobs)
        self._job_lens = tuple(len(j.route) for j in problem.jobs)

    def build(
        self,
        op_sequence: list[tuple[int, int]],
        *,
        build_schedule: bool,
    ) -> tuple[int, dict[str, Any] | None] | None:
        plan = _build_batch_plan_ltr(self.problem, op_sequence)
        if plan is None:
            return None
        op_to_batch, all_batches = plan

        for _ in range(_MAX_DEADLOCK_REPAIRS + 1):
            outcome = self._simulate(op_sequence, op_to_batch, build_schedule)
            status = outcome[0]
            if status == "ok":
                return outcome[1], outcome[2]
            if status == "deadlock":
                repaired = _split_batch_for_deadlock(
                    self.problem, op_to_batch, all_batches, outcome[1], outcome[2]
                )
                if repaired is None:
                    return None
                op_to_batch, all_batches = repaired
                continue
            return None
        return None

    def _simulate(
        self,
        initial_queue: list[tuple[int, int]],
        op_to_batch: dict[tuple[int, int], _BatchSpec],
        build_schedule: bool,
    ) -> tuple[str, Any, Any]:
        problem = self.problem
        machines = self._machines
        jobs = self._jobs
        buf_idx = self._buf_idx
        unload_trip = self._unload_trip
        per_unit = self._per_unit
        is_batch = self._is_batch
        is_discrete = self._is_discrete
        tt = self._tt
        job_qtys = self._job_qtys
        job_lens = self._job_lens
        n_jobs = len(jobs)
        n_machines = len(machines)

        def t_dur(src: int, dst: int, qty: int) -> int:
            base = tt[src][dst]
            if per_unit and (is_batch[src] or is_batch[dst]):
                return base * qty
            return base

        alloc = IdAllocator(problem.used_ids) if build_schedule else None
        transports: list[dict[str, Any]] = []
        processes: list[dict[str, Any]] = []
        batches_out: list[dict[str, Any]] = []
        virtual_out: list[dict[str, Any]] = []

        job_loc = [buf_idx] * n_jobs
        job_ready = [0] * n_jobs
        op_done = [[False] * job_lens[j] for j in range(n_jobs)]
        op_end = [[-1] * job_lens[j] for j in range(n_jobs)]

        robot_free = 0
        discrete_occ: list[tuple[int, int] | None] = [None] * n_machines
        discrete_free = [0] * n_machines

        batch_loading: list[int | None] = [None] * n_machines
        batch_active: list[int | None] = [None] * n_machines
        batch_free = [0] * n_machines
        batch_real_occ: list[list[tuple[int, int]]] = [[] for _ in range(n_machines)]
        batch_virt_occ: list[tuple[str, str, int] | None] = [None] * n_machines
        batch_release_max = [0] * n_machines

        batch_arrived: dict[int, set[tuple[int, int]]] = {}
        batch_max_arrival: dict[int, int] = {}
        batch_id_str: dict[int, str] = {}
        batch_virt_id: dict[int, str | None] = {}

        queue = list(initial_queue)
        early_done: set[tuple[int, int]] = set()

        def emit_route(j_idx: int, o_idx: int, src: int, dst: int, t0: int, t1: int) -> None:
            if build_schedule:
                assert alloc is not None
                transports.append(
                    {
                        "id": alloc.next_id("T"),
                        "lot": jobs[j_idx].id,
                        "from": machines[src].id,
                        "to": machines[dst].id,
                        "start": t0,
                        "end": t1,
                        "purpose": "route",
                        "op": jobs[j_idx].route[o_idx].id,
                    }
                )

        def emit_unblock(j_idx: int, after_o_idx: int, src: int, t0: int, t1: int) -> None:
            if build_schedule:
                assert alloc is not None
                transports.append(
                    {
                        "id": alloc.next_id("T"),
                        "lot": jobs[j_idx].id,
                        "from": machines[src].id,
                        "to": machines[buf_idx].id,
                        "start": t0,
                        "end": t1,
                        "purpose": "unblock",
                        "after_op": jobs[j_idx].route[after_o_idx].id,
                    }
                )

        def emit_balance(purpose: str, v_id: str, b_id: str, m_idx: int, t0: int, t1: int) -> None:
            if build_schedule:
                assert alloc is not None
                src_id = "SUPPLY" if purpose == "balance_in" else machines[m_idx].id
                dst_id = machines[m_idx].id if purpose == "balance_in" else "SUPPLY"
                transports.append(
                    {
                        "id": alloc.next_id("T"),
                        "lot": v_id,
                        "from": src_id,
                        "to": dst_id,
                        "start": t0,
                        "end": t1,
                        "purpose": purpose,
                        "batch": b_id,
                    }
                )

        def emit_process(j_idx: int, o_idx: int, t0: int, t1: int, b_id: str | None) -> None:
            if build_schedule:
                rec: dict[str, Any] = {
                    "op": jobs[j_idx].route[o_idx].id,
                    "start": t0,
                    "end": t1,
                }
                if b_id is not None:
                    rec["batch"] = b_id
                processes.append(rec)

        def release_source(j_idx: int, src: int, dep_end: int) -> None:
            if is_discrete[src]:
                discrete_occ[src] = None
                if dep_end > discrete_free[src]:
                    discrete_free[src] = dep_end
            elif is_batch[src]:
                ro = batch_real_occ[src]
                for idx_r, (rj, _) in enumerate(ro):
                    if rj == j_idx:
                        ro.pop(idx_r)
                        break
                if dep_end > batch_release_max[src]:
                    batch_release_max[src] = dep_end
                if not ro and batch_virt_occ[src] is None and batch_active[src] is not None:
                    batch_active[src] = None
                    if batch_release_max[src] > batch_free[src]:
                        batch_free[src] = batch_release_max[src]

        def clear_single_real_occupant(j_occ: int, o_occ: int, m_idx: int) -> None:
            nonlocal robot_free
            done_time = op_end[j_occ][o_occ]
            t_start = robot_free if robot_free >= done_time else done_time
            t_end = t_start + t_dur(m_idx, buf_idx, job_qtys[j_occ])

            next_o_idx = o_occ + 1
            if (
                next_o_idx < job_lens[j_occ]
                and jobs[j_occ].route[next_o_idx].machine_idx == buf_idx
            ):
                emit_route(j_occ, next_o_idx, m_idx, buf_idx, t_start, t_end)
                emit_process(j_occ, next_o_idx, t_end, t_end, None)
                op_done[j_occ][next_o_idx] = True
                op_end[j_occ][next_o_idx] = t_end
                early_done.add((j_occ, next_o_idx))
            else:
                emit_unblock(j_occ, o_occ, m_idx, t_start, t_end)

            robot_free = t_end
            job_loc[j_occ] = buf_idx
            if t_end > job_ready[j_occ]:
                job_ready[j_occ] = t_end
            release_source(j_occ, m_idx, t_end)

        def clear_completed_batch_machine(m_idx: int) -> None:
            nonlocal robot_free
            if batch_active[m_idx] is None:
                return
            while batch_real_occ[m_idx]:
                j_occ, o_occ = batch_real_occ[m_idx][0]
                clear_single_real_occupant(j_occ, o_occ, m_idx)

            v_occ = batch_virt_occ[m_idx]
            if v_occ is not None:
                v_id, b_id, b_end = v_occ
                t_start = robot_free if robot_free >= b_end else b_end
                t_end = t_start + tt[m_idx][buf_idx]
                emit_balance("balance_out", v_id, b_id, m_idx, t_start, t_end)
                robot_free = t_end
                batch_virt_occ[m_idx] = None
                if t_end > batch_release_max[m_idx]:
                    batch_release_max[m_idx] = t_end
                batch_active[m_idx] = None
                if batch_release_max[m_idx] > batch_free[m_idx]:
                    batch_free[m_idx] = batch_release_max[m_idx]
            elif batch_active[m_idx] is not None:
                batch_active[m_idx] = None
                if batch_release_max[m_idx] > batch_free[m_idx]:
                    batch_free[m_idx] = batch_release_max[m_idx]

        def defer_after_batch(item: tuple[int, int], wait_uid: int) -> None:
            last_pos = -1
            for idx_q, q_item in enumerate(queue):
                qb = op_to_batch.get(q_item)
                if qb is not None and qb.batch_uid == wait_uid:
                    last_pos = idx_q
            if last_pos == -1:
                queue.append(item)
            else:
                queue.insert(last_pos + 1, item)

        stalled_steps = 0
        while queue:
            item = queue.pop(0)
            if item in early_done:
                stalled_steps = 0
                continue

            j_idx, o_idx = item
            op = jobs[j_idx].route[o_idx]
            dst = op.machine_idx

            if o_idx > 0 and not op_done[j_idx][o_idx - 1]:
                prev_b = op_to_batch.get((j_idx, o_idx - 1))
                stalled_steps += 1
                if stalled_steps > len(queue) + 2:
                    for m_i in problem.batch_machine_indices:
                        l_uid = batch_loading[m_i]
                        if l_uid is not None:
                            return ("deadlock", l_uid, set(batch_arrived[l_uid]))
                    return ("infeasible", None, None)
                if prev_b is not None:
                    defer_after_batch(item, prev_b.batch_uid)
                else:
                    queue.append(item)
                continue

            if is_batch[dst]:
                bspec = op_to_batch[item]
                loading_uid = batch_loading[dst]
                if loading_uid is not None and loading_uid != bspec.batch_uid:
                    stalled_steps += 1
                    if stalled_steps > len(queue) + 2:
                        return ("deadlock", loading_uid, set(batch_arrived[loading_uid]))
                    defer_after_batch(item, loading_uid)
                    continue

            stalled_steps = 0
            src = job_loc[j_idx]

            # Buffer op (p == 0).
            if dst == buf_idx:
                if src != buf_idx:
                    t_start = robot_free if robot_free >= job_ready[j_idx] else job_ready[j_idx]
                    t_end = t_start + t_dur(src, buf_idx, job_qtys[j_idx])
                    emit_route(j_idx, o_idx, src, buf_idx, t_start, t_end)
                    robot_free = t_end
                    job_loc[j_idx] = buf_idx
                    job_ready[j_idx] = t_end
                    release_source(j_idx, src, t_end)
                arr = job_ready[j_idx]
                emit_process(j_idx, o_idx, arr, arr, None)
                op_done[j_idx][o_idx] = True
                op_end[j_idx][o_idx] = arr
                continue

            # Discrete machine op.
            if is_discrete[dst]:
                if src == dst:
                    p_start = job_ready[j_idx]
                    p_end = p_start + op.p
                    emit_process(j_idx, o_idx, p_start, p_end, None)
                    op_done[j_idx][o_idx] = True
                    op_end[j_idx][o_idx] = p_end
                    job_ready[j_idx] = p_end
                    discrete_occ[dst] = (j_idx, o_idx)
                    continue

                if discrete_occ[dst] is not None:
                    occ = discrete_occ[dst]
                    assert occ is not None
                    clear_single_real_occupant(occ[0], occ[1], dst)

                t_start = robot_free
                if job_ready[j_idx] > t_start:
                    t_start = job_ready[j_idx]
                if discrete_free[dst] > t_start:
                    t_start = discrete_free[dst]
                t_end = t_start + t_dur(src, dst, job_qtys[j_idx])
                emit_route(j_idx, o_idx, src, dst, t_start, t_end)
                robot_free = t_end
                job_loc[j_idx] = dst
                release_source(j_idx, src, t_end)

                p_start = t_end
                p_end = p_start + op.p
                emit_process(j_idx, o_idx, p_start, p_end, None)
                op_done[j_idx][o_idx] = True
                op_end[j_idx][o_idx] = p_end
                job_ready[j_idx] = p_end
                discrete_occ[dst] = (j_idx, o_idx)
                continue

            # Batch machine op.
            bspec = op_to_batch[item]
            b_uid = bspec.batch_uid

            if batch_active[dst] is not None:
                clear_completed_batch_machine(dst)
                src = job_loc[j_idx]

            is_first_member = batch_loading[dst] is None
            if is_first_member:
                batch_loading[dst] = b_uid
                batch_arrived[b_uid] = set()
                batch_max_arrival[b_uid] = 0
                if build_schedule:
                    assert alloc is not None
                    b_id = alloc.next_id("B")
                    batch_id_str[b_uid] = b_id
                    if bspec.need_virtual:
                        v_id = alloc.next_id("V")
                        batch_virt_id[b_uid] = v_id
                        virtual_out.append({"id": v_id, "qty": 1, "batch": b_id})
                    else:
                        batch_virt_id[b_uid] = None
                else:
                    batch_id_str[b_uid] = ""
                    batch_virt_id[b_uid] = "" if bspec.need_virtual else None

            t_start = robot_free
            if job_ready[j_idx] > t_start:
                t_start = job_ready[j_idx]
            if batch_free[dst] > t_start:
                t_start = batch_free[dst]
            t_end = t_start + t_dur(src, dst, job_qtys[j_idx])
            emit_route(j_idx, o_idx, src, dst, t_start, t_end)
            robot_free = t_end
            job_loc[j_idx] = dst
            job_ready[j_idx] = t_end
            release_source(j_idx, src, t_end)

            batch_arrived[b_uid].add(item)
            if t_end > batch_max_arrival[b_uid]:
                batch_max_arrival[b_uid] = t_end

            if is_first_member and bspec.need_virtual:
                v_start = robot_free
                if batch_free[dst] > v_start:
                    v_start = batch_free[dst]
                v_end = v_start + tt[buf_idx][dst]
                v_id_s = batch_virt_id[b_uid]
                assert v_id_s is not None
                emit_balance("balance_in", v_id_s, batch_id_str[b_uid], dst, v_start, v_end)
                robot_free = v_end
                if v_end > batch_max_arrival[b_uid]:
                    batch_max_arrival[b_uid] = v_end

            if len(batch_arrived[b_uid]) == len(bspec.members):
                b_start = batch_max_arrival[b_uid]
                b_end = b_start + bspec.duration
                b_id = batch_id_str[b_uid]
                v_id_opt = batch_virt_id[b_uid]

                if build_schedule:
                    batches_out.append(
                        {
                            "id": b_id,
                            "machine": machines[dst].id,
                            "ops": [jobs[mj].route[mo].id for mj, mo in bspec.members],
                            "virtual": [v_id_opt] if v_id_opt is not None else [],
                            "start": b_start,
                            "end": b_end,
                        }
                    )

                for mj, mo in bspec.members:
                    emit_process(mj, mo, b_start, b_end, b_id)
                    op_done[mj][mo] = True
                    op_end[mj][mo] = b_end
                    job_ready[mj] = b_end

                batch_loading[dst] = None
                batch_active[dst] = b_uid
                batch_real_occ[dst] = list(bspec.members)
                batch_release_max[dst] = b_end
                if unload_trip and v_id_opt is not None:
                    batch_virt_occ[dst] = (v_id_opt, b_id, b_end)
                else:
                    batch_virt_occ[dst] = None

        if unload_trip:
            for m_i in problem.batch_machine_indices:
                v_occ = batch_virt_occ[m_i]
                if v_occ is not None:
                    v_id, b_id, b_end = v_occ
                    t_start = robot_free if robot_free >= b_end else b_end
                    t_end = t_start + tt[m_i][buf_idx]
                    emit_balance("balance_out", v_id, b_id, m_i, t_start, t_end)
                    robot_free = t_end
                    batch_virt_occ[m_i] = None

        makespan = 0
        for j_idx in range(n_jobs):
            last_end = op_end[j_idx][job_lens[j_idx] - 1]
            if last_end < 0:
                return ("infeasible", None, None)
            if last_end > makespan:
                makespan = last_end

        if not build_schedule:
            return ("ok", makespan, None)

        schedule: dict[str, Any] = {
            "schema": "fsp-bpm-lb-t/schedule@3",
            "instance": problem.instance_digest,
            "rules": problem.rules.digest,
            "transports": transports,
            "processes": processes,
            "batches": batches_out,
            "virtual_units": virtual_out,
            "claimed_objective": makespan,
        }
        return ("ok", makespan, schedule)


@dataclass(frozen=True)
class RKGAConfig:
    """Explicit configuration for Biased Random-Key Genetic Algorithm (Baseline A)."""

    pop_size: int = 40
    max_iter: int = 1000
    elite_ratio: float = 0.20
    mutant_ratio: float = 0.15
    crossover_bias: float = 0.70
    max_cache_size: int = 100_000

    @classmethod
    def from_params(cls, params: dict[str, Any] | None) -> RKGAConfig:
        if not params:
            return cls()

        def _get_int(key: str, default: int, min_val: int) -> int:
            raw = params.get(key)
            if raw is None:
                return default
            val = int(raw)
            if val < min_val:
                raise ValueError(f"Parameter {key} must be >= {min_val}, got {val}")
            return val

        def _get_ratio(key: str, bps_key: str, default: float) -> float:
            if bps_key in params:
                val = int(params[bps_key]) / 10000.0
            elif key in params:
                val = float(params[key])
            else:
                val = default
            if not (0.0 < val < 1.0):
                raise ValueError(f"Parameter {key} must lie in (0, 1), got {val}")
            return val

        pop_size = _get_int("pop_size", cls.pop_size, 4)
        max_iter = _get_int("max_iter", cls.max_iter, 0)
        elite_ratio = _get_ratio("elite_ratio", "elite_bps", cls.elite_ratio)
        mutant_ratio = _get_ratio("mutant_ratio", "mutant_bps", cls.mutant_ratio)
        crossover_bias = _get_ratio("crossover_bias", "crossover_bias_bps", cls.crossover_bias)
        if elite_ratio + mutant_ratio >= 1.0:
            raise ValueError("elite_ratio + mutant_ratio must be < 1.0")

        return cls(
            pop_size=pop_size,
            max_iter=max_iter,
            elite_ratio=elite_ratio,
            mutant_ratio=mutant_ratio,
            crossover_bias=crossover_bias,
        )


@dataclass
class RKGAResult:
    best_keys: list[float] | None
    best_objective: int | None
    best_schedule: dict[str, Any] | None
    fe: int
    unique_decodes: int
    iterations_completed: int
    elapsed_seconds: float
    stop_reason: str  # "max_iter" | "deadline" | "infeasible"


class RKGASolver:
    """Biased Random-Key Genetic Algorithm (BRKGA) baseline solver."""

    def __init__(self, problem: Problem, config: RKGAConfig | None = None) -> None:
        self.problem = problem
        self.config = config or RKGAConfig()
        self.builder = SequenceScheduleBuilder(problem)
        # Precompute per-job key slices [start, end) inside the flat key vector of length L.
        slices: list[tuple[int, int, int]] = []
        offset = 0
        for job in problem.jobs:
            length = len(job.route)
            slices.append((job.idx, offset, offset + length))
            offset += length
        self._job_slices = tuple(slices)

    def keys_to_sequence(self, keys: list[float]) -> list[tuple[int, int]]:
        """Map continuous random keys u in [0, 1)^L to a precedence-feasible op sequence."""
        tagged: list[tuple[float, int, int]] = []
        append = tagged.append
        for j_idx, start, end in self._job_slices:
            seg = sorted(keys[start:end])
            for o_idx, k_val in enumerate(seg):
                append((k_val, j_idx, o_idx))
        tagged.sort()
        return [(j_idx, o_idx) for _, j_idx, o_idx in tagged]

    def solve(
        self,
        seed: int = 0,
        wall_seconds: float | None = None,
        on_improvement: Callable[[int, dict[str, Any], int, int, float], None] | None = None,
        on_iteration: Callable[[int, int | None, int, float], None] | None = None,
    ) -> RKGAResult:
        t0 = time.monotonic()
        soft_deadline = compute_soft_deadline(t0, wall_seconds)

        def deadline_hit() -> bool:
            return soft_deadline is not None and time.monotonic() >= soft_deadline

        rng = random.Random(seed)
        cfg = self.config
        L = self.problem.total_ops

        n_elite = max(1, round(cfg.pop_size * cfg.elite_ratio))
        n_mutants = max(1, round(cfg.pop_size * cfg.mutant_ratio))
        if n_elite + n_mutants >= cfg.pop_size:
            n_mutants = max(1, cfg.pop_size - n_elite - 1)
        n_offspring = cfg.pop_size - n_elite - n_mutants

        fe = 0
        unique_decodes = 0
        cache: dict[tuple[tuple[int, int], ...], int] = {}

        best_keys: list[float] | None = None
        best_obj = _INF
        best_sched: dict[str, Any] | None = None
        current_iter = 0

        def evaluate(keys: list[float]) -> int:
            nonlocal fe, unique_decodes, best_keys, best_obj, best_sched
            fe += 1
            seq = self.keys_to_sequence(keys)
            seq_key = tuple(seq)
            cached = cache.get(seq_key)
            if cached is not None:
                return cached
            unique_decodes += 1
            res = self.builder.build(seq, build_schedule=False)
            val = _INF if res is None else res[0]
            if len(cache) < cfg.max_cache_size:
                cache[seq_key] = val
            if val < best_obj:
                full = self.builder.build(seq, build_schedule=True)
                if full is not None and full[1] is not None:
                    best_obj = full[0]
                    best_keys = list(keys)
                    best_sched = full[1]
                    if on_improvement is not None:
                        on_improvement(
                            best_obj,
                            best_sched,
                            fe,
                            current_iter,
                            time.monotonic() - t0,
                        )
            return val

        def random_keys() -> list[float]:
            return [rng.random() for _ in range(L)]

        # Generation 0: pure uniform random initialization.
        population: list[list[float]] = [random_keys() for _ in range(cfg.pop_size)]
        fitness: list[int] = []
        for ind in population:
            if deadline_hit() and fitness:
                fitness.append(_INF)
                continue
            fitness.append(evaluate(ind))

        if best_obj >= _INF:
            return RKGAResult(
                best_keys=None,
                best_objective=None,
                best_schedule=None,
                fe=fe,
                unique_decodes=unique_decodes,
                iterations_completed=0,
                elapsed_seconds=time.monotonic() - t0,
                stop_reason="deadline" if deadline_hit() else "infeasible",
            )

        iterations_completed = 0
        stop_reason = "max_iter"
        bias = cfg.crossover_bias

        for gen in range(1, cfg.max_iter + 1):
            if deadline_hit():
                stop_reason = "deadline"
                break
            current_iter = gen

            # Partition into elite and non-elite sets.
            order = sorted(range(len(population)), key=lambda idx: fitness[idx])
            elites = [population[idx] for idx in order[:n_elite]]
            elite_fits = [fitness[idx] for idx in order[:n_elite]]
            non_elites = [population[idx] for idx in order[n_elite:]]
            if not non_elites:
                non_elites = elites

            next_pop: list[list[float]] = [list(e) for e in elites]
            next_fit: list[int] = list(elite_fits)

            # Biased parameterized uniform crossover (Goncalves & Resende 2011).
            for _ in range(n_offspring):
                if deadline_hit():
                    stop_reason = "deadline"
                    break
                p_e = elites[rng.randrange(len(elites))]
                p_ne = non_elites[rng.randrange(len(non_elites))]
                child = [
                    p_e[k] if rng.random() < bias else p_ne[k]
                    for k in range(L)
                ]
                next_pop.append(child)
                next_fit.append(evaluate(child))

            # Uniform random mutants for diversity preservation.
            if stop_reason != "deadline":
                for _ in range(n_mutants):
                    if deadline_hit():
                        stop_reason = "deadline"
                        break
                    mutant = random_keys()
                    next_pop.append(mutant)
                    next_fit.append(evaluate(mutant))

            if len(next_pop) == cfg.pop_size:
                population = next_pop
                fitness = next_fit
            else:
                # Deadline hit mid-generation: preserve already-evaluated elites + partial children.
                population = next_pop
                fitness = next_fit

            iterations_completed = gen
            if on_iteration is not None:
                on_iteration(
                    gen,
                    best_obj if best_obj < _INF else None,
                    fe,
                    time.monotonic() - t0,
                )
            if stop_reason == "deadline":
                break

        return RKGAResult(
            best_keys=best_keys,
            best_objective=best_obj if best_obj < _INF else None,
            best_schedule=best_sched,
            fe=fe,
            unique_decodes=unique_decodes,
            iterations_completed=iterations_completed,
            elapsed_seconds=time.monotonic() - t0,
            stop_reason=stop_reason,
        )


def solve_rkga(
    instance: dict[str, Any],
    rules: dict[str, Any],
    seed: int = 0,
    params: dict[str, Any] | None = None,
    wall_seconds: float | None = None,
) -> RKGAResult:
    problem = Problem.from_dicts(instance, rules)
    config = RKGAConfig.from_params(params)
    return RKGASolver(problem, config).solve(seed=seed, wall_seconds=wall_seconds)


def main(argv: list[str] | None = None) -> int:
    parser = build_common_arg_parser(
        prog="solvers.baselines.rkga",
        description="M1-6 Baseline A: Biased Random-Key Genetic Algorithm (RKGA) for ding-m0.",
    )
    args = parser.parse_args(argv)

    def _exec(
        problem: Problem,
        user_params: dict[str, Any],
        seed: int,
        wall_seconds: float | None,
        on_improvement: Callable[[int, dict[str, Any], int, int, float], None],
        on_iteration: Callable[[int, int | None, int, float], None],
    ) -> dict[str, Any]:
        cfg = RKGAConfig.from_params(user_params)
        res = RKGASolver(problem, cfg).solve(
            seed=seed,
            wall_seconds=wall_seconds,
            on_improvement=on_improvement,
            on_iteration=on_iteration,
        )
        return {
            "best_objective": res.best_objective,
            "best_schedule": res.best_schedule,
            "fe": res.fe,
            "unique_decodes": res.unique_decodes,
            "iterations_completed": res.iterations_completed,
            "stop_reason": res.stop_reason,
        }

    return run_solver_cli(
        solver_name="rkga",
        input_dir=args.input_dir,
        output_dir=args.output_dir,
        work_dir=args.work_dir,
        mode_override=args.mode,
        execute_fn=_exec,
    )


if __name__ == "__main__":
    sys.exit(main())
