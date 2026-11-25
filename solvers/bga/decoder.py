"""Flexible BGA decoder constructing strictly valid ding-m0 schedule@3 objects.

Derived strictly from spec/d2v3-schema.md (§2, §5, §6, §10, §11) and
Ding et al. 2024 §4.3 (Algorithm 1). Zero dependencies on referee code.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass
from typing import Any

from .model import IdAllocator, Problem, needed_virtual_units

# Maximum deadlock-splitting repair attempts for exotic multi-batch-machine cycles.
_MAX_DEADLOCK_REPAIRS = 16

DECODER_MODES = ("faithful", "extended")


@dataclass(frozen=True)
class _BatchSpec:
    """Pre-grouped batch specification on a specific batch machine."""

    batch_uid: int
    machine_idx: int
    # Tuple of (job_idx, op_idx) in arrival order.
    members: tuple[tuple[int, int], ...]
    need_virtual: int  # 0 or 1
    duration: int  # max(op.p for op in members)


def _group_ops_dp(
    seq: list[tuple[int, int]],
    problem: Problem,
    machine_idx: int,
) -> list[list[tuple[int, int]]] | None:
    """Exact DP fallback partitioning contiguous ops into valid balanced batches.

    Minimizes (num_batches, num_virtual, -sum_sq_sizes_from_end) so that
    valid batches are guaranteed whenever any contiguous valid partition exists,
    while preserving preference for fuller latter batches.
    """
    n = len(seq)
    if n == 0:
        return []
    m = problem.machines[machine_idx]
    cap = m.capacity
    layout = m.layout
    assert layout is not None

    # dp[i] = (num_batches, num_virtual, tie_score, next_idx) for suffix seq[i:]
    dp: list[tuple[int, int, int, int] | None] = [None] * (n + 1)
    dp[n] = (0, 0, 0, n)

    for i in range(n - 1, -1, -1):
        seen_jobs: set[int] = set()
        total_q = 0
        best: tuple[int, int, int, int] | None = None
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
            # Prefer fewer batches, then fewer virtuals, then larger latter batches
            # (smaller first batch -> smaller total_q at earlier i).
            cand = (nxt[0] + 1, nxt[1] + nv, nxt[2] + total_q * (n - i), j + 1)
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
        nxt_idx = entry[3]
        groups.append(seq[idx:nxt_idx])
        idx = nxt_idx
    return groups


def _group_batch_ops_for_machine(
    seq: list[tuple[int, int]],
    problem: Problem,
    machine_idx: int,
) -> list[list[tuple[int, int]]] | None:
    """Group batch operations on one batch machine following Ding 2024 Algorithm 1.

    Principle 1: group adjacent arrivals at M_m (respecting capacity and
    at-most-one-op-per-job-per-batch).
    Principle 2: prioritize filling the latter batches (right-to-left scan).
    Falls back to exact contiguous DP if greedy leaves an unbalanceable batch
    (e.g., circle layout with c=3 leaving r=1, or cross layout with odd c).
    """
    if not seq:
        return []
    m = problem.machines[machine_idx]
    cap = m.capacity
    layout = m.layout
    assert layout is not None
    avoid_odd_full = layout == "cross" and (cap % 2 == 1)

    groups_rev: list[list[tuple[int, int]]] = []
    cur: list[tuple[int, int]] = []
    cur_jobs: set[int] = set()
    cur_qty = 0

    for item in reversed(seq):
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
                cur.reverse()
                groups_rev.append(cur)
            cur = [item]
            cur_jobs = {job_idx}
            cur_qty = q

    if cur:
        cur.reverse()
        groups_rev.append(cur)

    groups_rev.reverse()

    # Validate every group is balanceable; if not, run exact contiguous DP.
    for g in groups_rev:
        rq = sum(problem.jobs[ji].qty for ji, _ in g)
        if needed_virtual_units(rq, cap, layout) is None:
            return _group_ops_dp(seq, problem, machine_idx)
    return groups_rev


def _build_batch_plan(
    problem: Problem,
    queue: list[tuple[int, int]],
) -> tuple[dict[tuple[int, int], _BatchSpec], list[_BatchSpec]] | None:
    """Build initial contiguous batch plan for every batch machine."""
    if not problem.batch_machine_indices:
        return {}, []

    per_machine: dict[int, list[tuple[int, int]]] = {
        m_idx: [] for m_idx in problem.batch_machine_indices
    }
    for item in queue:
        job_idx, op_idx = item
        m_idx = problem.jobs[job_idx].route[op_idx].machine_idx
        if m_idx in per_machine:
            per_machine[m_idx].append(item)

    op_to_batch: dict[tuple[int, int], _BatchSpec] = {}
    all_batches: list[_BatchSpec] = []
    uid = 0
    for m_idx in problem.batch_machine_indices:
        seq = per_machine[m_idx]
        if not seq:
            continue
        groups = _group_batch_ops_for_machine(seq, problem, m_idx)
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
            for member in g:
                op_to_batch[member] = spec
    return op_to_batch, all_batches


def _split_batch_for_deadlock(
    problem: Problem,
    op_to_batch: dict[tuple[int, int], _BatchSpec],
    all_batches: list[_BatchSpec],
    blocked_uid: int,
    arrived_set: set[tuple[int, int]],
) -> tuple[dict[tuple[int, int], _BatchSpec], list[_BatchSpec]] | None:
    """Break a multi-batch-machine circular wait by splitting a stalled batch."""
    target = next((b for b in all_batches if b.batch_uid == blocked_uid), None)
    if target is None:
        return None
    arrived = [m for m in target.members if m in arrived_set]
    unarrived = [m for m in target.members if m not in arrived_set]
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


class FlexibleDecoder:
    """Decodes an operation-based chromosome into a makespan or schedule@3 dict.

    Modes:
    - ``"faithful"`` (default): Ding et al. (2024) §4.3 Algorithm 1 faithful decoder.
    - ``"extended"``: Opt-in M1 comparison extension adding (1) proactive non-blocking
      buffer detours on non-metric shortcuts and (2) virtual ``balance_in`` pre-loading
      into legal robot idle windows.
    """

    def __init__(self, problem: Problem, mode: str = "faithful") -> None:
        if mode not in DECODER_MODES:
            raise ValueError(f"Unsupported decoder mode: {mode!r} (expected one of {DECODER_MODES})")
        self.problem = problem
        self.mode = mode
        self._extended = mode == "extended"
        self._machines = problem.machines
        self._jobs = problem.jobs
        self._buffer_idx = problem.buffer_idx
        self._unload_trip = problem.rules.virtual_unload == "trip_to_supply"
        self._per_unit = problem.rules.transport_time == "per_unit_at_batch"
        self._is_batch = tuple(m.kind == "batch" for m in problem.machines)
        self._is_discrete = tuple(m.kind == "discrete" for m in problem.machines)
        self._tt = problem.tt_matrix
        self._job_qtys = tuple(j.qty for j in problem.jobs)
        self._job_lens = tuple(len(j.route) for j in problem.jobs)

    def chromosome_to_ops(self, chromosome: list[int] | tuple[int, ...]) -> list[tuple[int, int]]:
        """Translate job-index chromosome into ordered (job_idx, op_idx) pairs."""
        n_jobs = len(self._jobs)
        counts = [0] * n_jobs
        queue: list[tuple[int, int]] = []
        append = queue.append
        for j_idx in chromosome:
            k = counts[j_idx]
            append((j_idx, k))
            counts[j_idx] = k + 1
        return queue

    def decode_makespan(self, chromosome: list[int] | tuple[int, ...]) -> int | None:
        """Fast evaluation returning integer makespan or None if infeasible."""
        res = self._decode(chromosome, build_schedule=False)
        if res is None:
            return None
        return res[0]

    def decode_schedule(self, chromosome: list[int] | tuple[int, ...]) -> dict[str, Any] | None:
        """Full decoding returning a strictly valid schedule@3 dict or None."""
        res = self._decode(chromosome, build_schedule=True)
        if res is None:
            return None
        return res[1]

    def _decode(
        self,
        chromosome: list[int] | tuple[int, ...],
        build_schedule: bool,
    ) -> tuple[int, dict[str, Any] | None] | None:
        initial_queue = self.chromosome_to_ops(chromosome)
        plan = _build_batch_plan(self.problem, initial_queue)
        if plan is None:
            return None
        op_to_batch, all_batches = plan

        for _ in range(_MAX_DEADLOCK_REPAIRS + 1):
            outcome = self._simulate(initial_queue, op_to_batch, build_schedule)
            status = outcome[0]
            if status == "ok":
                return outcome[1], outcome[2]
            if status == "deadlock":
                blocked_uid: int = outcome[1]
                arrived_set: set[tuple[int, int]] = outcome[2]
                repaired = _split_batch_for_deadlock(
                    self.problem, op_to_batch, all_batches, blocked_uid, arrived_set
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
        buf_idx = self._buffer_idx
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

        # Schedule records (populated only when build_schedule is True).
        alloc = IdAllocator(problem.used_ids) if build_schedule else None
        transports: list[dict[str, Any]] = []
        processes: list[dict[str, Any]] = []
        batches_out: list[dict[str, Any]] = []
        virtual_out: list[dict[str, Any]] = []

        # Per-job dynamic state.
        job_loc = [buf_idx] * n_jobs
        job_ready = [0] * n_jobs  # Earliest time next transport/op of job can start
        op_done = [[False] * job_lens[j] for j in range(n_jobs)]
        op_end = [[-1] * job_lens[j] for j in range(n_jobs)]

        # Robot state.
        robot_free = 0
        extended = self._extended
        robot_busy: list[tuple[int, int]] = []  # Sorted disjoint [start, end) intervals (extended mode)

        # Discrete machine state:
        # discrete_occ[m] = (job_idx, op_idx) of occupying lot, or None
        discrete_occ: list[tuple[int, int] | None] = [None] * n_machines
        discrete_free = [0] * n_machines

        # Batch machine state:
        # batch_loading[m] = uid of currently open (not yet started) batch on m, or None
        batch_loading: list[int | None] = [None] * n_machines
        # batch_active[m] = uid of completed batch still occupying m, or None
        batch_active: list[int | None] = [None] * n_machines
        batch_free = [0] * n_machines
        # Real occupants still physically on batch machine m after active batch ended:
        # list of (job_idx, op_idx)
        batch_real_occ: list[list[tuple[int, int]]] = [[] for _ in range(n_machines)]
        # Pending virtual unload on batch machine m: (v_id, b_id, batch_end) or None
        batch_virt_occ: list[tuple[str, str, int] | None] = [None] * n_machines
        batch_release_max = [0] * n_machines

        # Per-batch-uid runtime tracking:
        # arrived_ops[uid] = set of (job_idx, op_idx) that arrived
        batch_arrived: dict[int, set[tuple[int, int]]] = {}
        batch_max_arrival: dict[int, int] = {}
        batch_id_str: dict[int, str] = {}
        batch_virt_id: dict[int, str | None] = {}
        batch_done: set[int] = set()

        # Working queue of unscheduled (job_idx, op_idx).
        queue = list(initial_queue)
        # Track ops already executed early (Subcase 2b: next op at buffer executed to clear machine).
        early_done: set[tuple[int, int]] = set()

        def emit_route(
            j_idx: int,
            o_idx: int,
            src: int,
            dst: int,
            t_start: int,
            t_end: int,
        ) -> None:
            if extended:
                bisect.insort(robot_busy, (t_start, t_end))
            if build_schedule:
                assert alloc is not None
                transports.append(
                    {
                        "id": alloc.next_id("T"),
                        "lot": jobs[j_idx].id,
                        "from": machines[src].id,
                        "to": machines[dst].id,
                        "start": t_start,
                        "end": t_end,
                        "purpose": "route",
                        "op": jobs[j_idx].route[o_idx].id,
                    }
                )

        def emit_unblock(
            j_idx: int,
            after_o_idx: int,
            src: int,
            t_start: int,
            t_end: int,
        ) -> None:
            if extended:
                bisect.insort(robot_busy, (t_start, t_end))
            if build_schedule:
                assert alloc is not None
                transports.append(
                    {
                        "id": alloc.next_id("T"),
                        "lot": jobs[j_idx].id,
                        "from": machines[src].id,
                        "to": machines[buf_idx].id,
                        "start": t_start,
                        "end": t_end,
                        "purpose": "unblock",
                        "after_op": jobs[j_idx].route[after_o_idx].id,
                    }
                )

        def emit_balance(
            purpose: str,
            v_id: str,
            b_id: str,
            m_idx: int,
            t_start: int,
            t_end: int,
        ) -> None:
            if extended:
                bisect.insort(robot_busy, (t_start, t_end))
            if build_schedule:
                assert alloc is not None
                if purpose == "balance_in":
                    src_id = "SUPPLY"
                    dst_id = machines[m_idx].id
                else:
                    src_id = machines[m_idx].id
                    dst_id = "SUPPLY"
                transports.append(
                    {
                        "id": alloc.next_id("T"),
                        "lot": v_id,
                        "from": src_id,
                        "to": dst_id,
                        "start": t_start,
                        "end": t_end,
                        "purpose": purpose,
                        "batch": b_id,
                    }
                )

        def find_past_robot_gap(earliest: int, duration: int, limit_end: int) -> int | None:
            """Find earliest idle gap [cur, cur + duration) <= limit_end in robot_busy."""
            cur = earliest
            for s, e in robot_busy:
                if e <= cur:
                    continue
                if s >= cur + duration:
                    if cur + duration <= limit_end:
                        return cur
                    return None
                if e > cur:
                    cur = e
                if cur + duration > limit_end:
                    return None
            if cur + duration <= limit_end:
                return cur
            return None

        def maybe_buffer_detour(j_idx: int, o_idx: int, src: int, dst: int) -> int:
            """In extended mode, proactively detour src -> M0 -> dst when strictly shorter."""
            nonlocal robot_free
            if not extended or o_idx <= 0 or src == buf_idx or dst == buf_idx or src == dst:
                return src
            q = job_qtys[j_idx]
            if t_dur(src, buf_idx, q) + t_dur(buf_idx, dst, q) < t_dur(src, dst, q):
                u_start = robot_free if robot_free >= job_ready[j_idx] else job_ready[j_idx]
                u_end = u_start + t_dur(src, buf_idx, q)
                emit_unblock(j_idx, o_idx - 1, src, u_start, u_end)
                robot_free = u_end
                job_loc[j_idx] = buf_idx
                if u_end > job_ready[j_idx]:
                    job_ready[j_idx] = u_end
                release_source(j_idx, src, u_end)
                return buf_idx
            return src

        def emit_process(j_idx: int, o_idx: int, start: int, end: int, b_id: str | None) -> None:
            if build_schedule:
                rec: dict[str, Any] = {
                    "op": jobs[j_idx].route[o_idx].id,
                    "start": start,
                    "end": end,
                }
                if b_id is not None:
                    rec["batch"] = b_id
                processes.append(rec)

        def release_source(j_idx: int, src: int, dep_end: int) -> None:
            """Update machine occupancy when real lot j_idx departs src at dep_end."""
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
            """Move a completed real lot j_occ off machine m_idx to the buffer."""
            nonlocal robot_free
            done_time = op_end[j_occ][o_occ]
            t_start = robot_free if robot_free >= done_time else done_time
            dur = t_dur(m_idx, buf_idx, job_qtys[j_occ])
            t_end = t_start + dur

            next_o_idx = o_occ + 1
            if (
                next_o_idx < job_lens[j_occ]
                and jobs[j_occ].route[next_o_idx].machine_idx == buf_idx
            ):
                # Subcase 2b: next op IS at the buffer -> execute its route directly
                # (unblock is forbidden by §2.4 when next op is at buffer).
                emit_route(j_occ, next_o_idx, m_idx, buf_idx, t_start, t_end)
                emit_process(j_occ, next_o_idx, t_end, t_end, None)
                op_done[j_occ][next_o_idx] = True
                op_end[j_occ][next_o_idx] = t_end
                early_done.add((j_occ, next_o_idx))
            else:
                # Subcase 2a (terminal unblock) or Subcase 2c (unblock before non-buffer next op).
                emit_unblock(j_occ, o_occ, m_idx, t_start, t_end)

            robot_free = t_end
            job_loc[j_occ] = buf_idx
            if t_end > job_ready[j_occ]:
                job_ready[j_occ] = t_end
            release_source(j_occ, m_idx, t_end)

        def clear_discrete_machine(m_idx: int) -> None:
            occ = discrete_occ[m_idx]
            if occ is not None:
                clear_single_real_occupant(occ[0], occ[1], m_idx)

        def clear_completed_batch_machine(m_idx: int) -> None:
            """Clear all remaining real occupants + virtual unit of active completed batch."""
            nonlocal robot_free
            if batch_active[m_idx] is None:
                return
            # Copy list since release_source pops from batch_real_occ[m_idx].
            while batch_real_occ[m_idx]:
                j_occ, o_occ = batch_real_occ[m_idx][0]
                clear_single_real_occupant(j_occ, o_occ, m_idx)

            v_occ = batch_virt_occ[m_idx]
            if v_occ is not None:
                v_id, b_id, b_end = v_occ
                t_start = robot_free if robot_free >= b_end else b_end
                # Virtual unit always has qty = 1; SUPPLY is at buffer location.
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
                # No real occupants and no virtual unload needed.
                batch_active[m_idx] = None
                if batch_release_max[m_idx] > batch_free[m_idx]:
                    batch_free[m_idx] = batch_release_max[m_idx]

        def defer_after_batch(item: tuple[int, int], wait_uid: int) -> None:
            """Move item behind the last unarrived member of batch wait_uid in queue."""
            last_pos = -1
            for idx_q, q_item in enumerate(queue):
                qb = op_to_batch.get(q_item)
                if qb is not None and qb.batch_uid == wait_uid:
                    last_pos = idx_q
            if last_pos == -1:
                queue.append(item)
            else:
                queue.insert(last_pos + 1, item)

        # Main scheduling loop (Algorithm 1).
        stalled_steps = 0
        while queue:
            item = queue.pop(0)
            if item in early_done:
                stalled_steps = 0
                continue

            j_idx, o_idx = item
            op = jobs[j_idx].route[o_idx]
            dst = op.machine_idx

            # Feasibility check 1: previous op of same job must be completed.
            if o_idx > 0 and not op_done[j_idx][o_idx - 1]:
                prev_b = op_to_batch.get((j_idx, o_idx - 1))
                stalled_steps += 1
                if stalled_steps > len(queue) + 2:
                    # Deadlock across multiple batch machines: find a partially loaded batch.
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

            # Feasibility check 2: if dst is a batch machine with a DIFFERENT batch
            # currently loading (incomplete), defer behind that loading batch.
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

            # Case 1: Buffer operation (p == 0).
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

            # Case 2: Discrete machine operation.
            if is_discrete[dst]:
                if src == dst:
                    # Consecutive op on the same discrete machine: stay in place!
                    p_start = job_ready[j_idx]
                    p_end = p_start + op.p
                    emit_process(j_idx, o_idx, p_start, p_end, None)
                    op_done[j_idx][o_idx] = True
                    op_end[j_idx][o_idx] = p_end
                    job_ready[j_idx] = p_end
                    discrete_occ[dst] = (j_idx, o_idx)
                    continue

                # Clear dst if occupied by another lot.
                if discrete_occ[dst] is not None:
                    clear_discrete_machine(dst)

                # In extended mode, detour via buffer if src -> M0 -> dst is strictly shorter.
                src = maybe_buffer_detour(j_idx, o_idx, src, dst)

                # Re-read src (clearing dst never unblocks j_idx because src != dst).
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

            # Case 3: Batch machine operation.
            bspec = op_to_batch[item]
            b_uid = bspec.batch_uid

            # If a previous completed batch is still occupying dst, clear it first!
            # (Note: if j_idx itself was in that previous batch, clearing dst unblocks
            # j_idx to the buffer, updating job_loc[j_idx] = buf_idx!)
            if batch_active[dst] is not None:
                clear_completed_batch_machine(dst)
                src = job_loc[j_idx]

            # Start loading this batch if not yet opened.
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

            # Extended mode: proactively preload virtual balance_in into an earlier robot
            # idle window (or the idle gap before the first member departs) when legal.
            virtual_preloaded = False
            if extended and is_first_member and bspec.need_virtual:
                v_dur = tt[buf_idx][dst]  # virtual qty = 1
                v_id_s = batch_virt_id[b_uid]
                assert v_id_s is not None
                past_start = find_past_robot_gap(batch_free[dst], v_dur, robot_free)
                if past_start is not None:
                    v_end = past_start + v_dur
                    emit_balance("balance_in", v_id_s, batch_id_str[b_uid], dst, past_start, v_end)
                    if v_end > batch_max_arrival[b_uid]:
                        batch_max_arrival[b_uid] = v_end
                    virtual_preloaded = True
                else:
                    v_start = robot_free if robot_free >= batch_free[dst] else batch_free[dst]
                    will_detour = (
                        o_idx > 0
                        and src != buf_idx
                        and src != dst
                        and t_dur(src, buf_idx, job_qtys[j_idx]) + t_dur(buf_idx, dst, job_qtys[j_idx])
                        < t_dur(src, dst, job_qtys[j_idx])
                    )
                    j_first_t_start = robot_free if robot_free >= job_ready[j_idx] else job_ready[j_idx]
                    if not will_detour and batch_free[dst] > j_first_t_start:
                        j_first_t_start = batch_free[dst]
                    if v_start < j_first_t_start:
                        v_end = v_start + v_dur
                        emit_balance("balance_in", v_id_s, batch_id_str[b_uid], dst, v_start, v_end)
                        robot_free = v_end
                        if v_end > batch_max_arrival[b_uid]:
                            batch_max_arrival[b_uid] = v_end
                        virtual_preloaded = True

            # In extended mode, detour via buffer if src -> M0 -> dst is strictly shorter.
            src = maybe_buffer_detour(j_idx, o_idx, src, dst)

            # Route real lot j_idx to batch machine dst.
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

            # If this is the first member and batch needs a virtual unit (and not preloaded),
            # load it now (matches Ding 2024 Appendix A Table A.2 when batch has 1 member).
            if is_first_member and bspec.need_virtual and not virtual_preloaded:
                v_start = robot_free
                if batch_free[dst] > v_start:
                    v_start = batch_free[dst]
                v_end = v_start + tt[buf_idx][dst]  # virtual qty = 1
                v_id_s = batch_virt_id[b_uid]
                assert v_id_s is not None
                emit_balance("balance_in", v_id_s, batch_id_str[b_uid], dst, v_start, v_end)
                robot_free = v_end
                if v_end > batch_max_arrival[b_uid]:
                    batch_max_arrival[b_uid] = v_end

            # Check if ALL members of batch b_uid have arrived.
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

                batch_done.add(b_uid)
                batch_loading[dst] = None
                batch_active[dst] = b_uid
                batch_real_occ[dst] = list(bspec.members)
                batch_release_max[dst] = b_end
                if unload_trip and v_id_opt is not None:
                    batch_virt_occ[dst] = (v_id_opt, b_id, b_end)
                else:
                    batch_virt_occ[dst] = None

        # Flush any remaining virtual unloads required under trip_to_supply (V.unload_missing).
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

        # Compute objective: max completion time across all real jobs' last route ops (§2.10).
        makespan = 0
        for j_idx in range(n_jobs):
            last_end = op_end[j_idx][job_lens[j_idx] - 1]
            if last_end < 0:
                return ("infeasible", None, None)
            if last_end > makespan:
                makespan = last_end

        if not build_schedule:
            return ("ok", makespan, None)

        if extended:
            transports.sort(key=lambda tr: (tr["start"], tr["end"], tr["id"]))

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
