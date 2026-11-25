"""Baseline B: Deterministic LRPT + Earliest-Available-Robot Dispatch Rule for ding-m0.

A simple, 100% deterministic list scheduler (seed-invariant naive baseline reference):
  1. For every job j and operation index k, precompute remaining processing time:
       R(j, k) = sum_{u=k}^{L_j - 1} p_{j, u}   (Longest Remaining Processing Time / MWKR).
  2. Maintain live machine occupancy, robot availability, and job locations/readiness.
  3. At each decision step, evaluate every uncompleted job whose next operation is
     legally dispatchable and compute its earliest feasible start time est(j) given the
     earliest available robot and machine state (accounting for any required machine-
     unblocking transfers to M0).
  4. Select the dispatchable job minimizing (est(j), -R(j, next_op[j]), job_idx):
     earliest available machine/robot first, breaking simultaneous availability by
     Longest Remaining Processing Time, then deterministic lowest job index.
  5. When a batch machine is selected, greedily co-batch the anchor job with other jobs
     whose current next operation is also on the same batch machine (prioritizing already-
     ready jobs, ordered by (max(est_anchor, job_ready[j2]), -R, j2)) up to capacity while
     maintaining ding2024 layout balanceability (adding at most 1 virtual unit if needed).

Pure Python 3 standard library; zero search, zero randomness, strictly obeys §12 I/O.
CLI entrypoint: `python3 -B -m solvers.baselines.lrpt`
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from typing import Any, Callable

from .io_contract import build_common_arg_parser, run_solver_cli
from .model import IdAllocator, Problem, needed_virtual_units


@dataclass
class LRPTResult:
    objective: int | None
    schedule: dict[str, Any] | None
    steps: int
    elapsed_seconds: float
    stop_reason: str  # "completed" | "infeasible"


class LRPTSolver:
    """Deterministic event-driven LRPT + earliest-available-robot dispatch scheduler."""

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

        # Precompute suffix processing-time sums R(j, k) for LRPT priority.
        rem_p: list[tuple[int, ...]] = []
        for job in problem.jobs:
            L_j = len(job.route)
            suffix = [0] * (L_j + 1)
            acc = 0
            for k in range(L_j - 1, -1, -1):
                acc += job.route[k].p
                suffix[k] = acc
            rem_p.append(tuple(suffix))
        self._rem_p = tuple(rem_p)

    def _t_dur(self, src: int, dst: int, qty: int) -> int:
        base = self._tt[src][dst]
        if self._per_unit and (self._is_batch[src] or self._is_batch[dst]):
            return base * qty
        return base

    def _select_online_batch(
        self,
        anchor_j: int,
        dst: int,
        anchor_est: int,
        next_op: list[int],
        job_ready: list[int],
    ) -> tuple[list[int], int] | None:
        """Greedily form a valid balanced batch on `dst` anchored at `anchor_j`."""
        m = self._machines[dst]
        cap = m.capacity
        layout = m.layout
        assert layout is not None
        avoid_odd_full = layout == "cross" and (cap % 2 == 1)

        q_anchor = self._job_qtys[anchor_j]
        if q_anchor > cap:
            return None

        # Other jobs whose current next operation is also on batch machine `dst`.
        peers: list[tuple[int, int, int]] = []
        for j2 in range(len(self._jobs)):
            if j2 == anchor_j:
                continue
            o2 = next_op[j2]
            if o2 < self._job_lens[j2] and self._jobs[j2].route[o2].machine_idx == dst:
                # Only co-batch jobs already ready by anchor_est (online list rule),
                # unless anchor alone is unbalanceable and needs a waiting partner.
                peers.append((max(anchor_est, job_ready[j2]), -self._rem_p[j2][o2], j2))
        peers.sort()

        chosen = [anchor_j]
        cur_q = q_anchor

        # Pass 1: greedily pack peers already ready at or before anchor_est.
        deferred_peers: list[tuple[int, int, int]] = []
        for eff_ready, neg_rem, j2 in peers:
            if eff_ready > anchor_est:
                deferred_peers.append((eff_ready, neg_rem, j2))
                continue
            q2 = self._job_qtys[j2]
            if cur_q + q2 <= cap and not (avoid_odd_full and cur_q + q2 == cap):
                chosen.append(j2)
                cur_q += q2

        nv = needed_virtual_units(cur_q, cap, layout)
        if nv is not None:
            return chosen, nv

        # Pass 2 (only if greedy subset is not yet balanceable, e.g. circle c=3 r=1):
        # try adding already-waiting-at-dst peers with job_ready > anchor_est.
        for _, _, j2 in deferred_peers:
            q2 = self._job_qtys[j2]
            if cur_q + q2 <= cap and not (avoid_odd_full and cur_q + q2 == cap):
                chosen.append(j2)
                cur_q += q2
                nv = needed_virtual_units(cur_q, cap, layout)
                if nv is not None:
                    return chosen, nv

        # Pass 3: try dropping last-added ready peer(s) if shrinking fixes parity/layout.
        while len(chosen) > 1:
            removed = chosen.pop()
            cur_q -= self._job_qtys[removed]
            nv = needed_virtual_units(cur_q, cap, layout)
            if nv is not None:
                return chosen, nv

        return None

    def solve(self) -> LRPTResult:
        """Build the unique deterministic LRPT schedule@3."""
        t0 = time.monotonic()
        problem = self.problem
        machines = self._machines
        jobs = self._jobs
        buf_idx = self._buf_idx
        unload_trip = self._unload_trip
        is_batch = self._is_batch
        is_discrete = self._is_discrete
        tt = self._tt
        job_qtys = self._job_qtys
        job_lens = self._job_lens
        n_jobs = len(jobs)
        n_machines = len(machines)

        alloc = IdAllocator(problem.used_ids)
        transports: list[dict[str, Any]] = []
        processes: list[dict[str, Any]] = []
        batches_out: list[dict[str, Any]] = []
        virtual_out: list[dict[str, Any]] = []

        job_loc = [buf_idx] * n_jobs
        job_ready = [0] * n_jobs
        next_op = [0] * n_jobs
        op_end = [[-1] * job_lens[j] for j in range(n_jobs)]

        robot_free = 0
        discrete_occ: list[tuple[int, int] | None] = [None] * n_machines
        discrete_free = [0] * n_machines

        batch_active: list[bool] = [False] * n_machines
        batch_free = [0] * n_machines
        batch_real_occ: list[list[tuple[int, int]]] = [[] for _ in range(n_machines)]
        batch_virt_occ: list[tuple[str, str, int] | None] = [None] * n_machines
        batch_release_max = [0] * n_machines

        def emit_route(j_idx: int, o_idx: int, src: int, dst: int, s: int, e: int) -> None:
            transports.append(
                {
                    "id": alloc.next_id("T"),
                    "lot": jobs[j_idx].id,
                    "from": machines[src].id,
                    "to": machines[dst].id,
                    "start": s,
                    "end": e,
                    "purpose": "route",
                    "op": jobs[j_idx].route[o_idx].id,
                }
            )

        def emit_unblock(j_idx: int, after_o_idx: int, src: int, s: int, e: int) -> None:
            transports.append(
                {
                    "id": alloc.next_id("T"),
                    "lot": jobs[j_idx].id,
                    "from": machines[src].id,
                    "to": machines[buf_idx].id,
                    "start": s,
                    "end": e,
                    "purpose": "unblock",
                    "after_op": jobs[j_idx].route[after_o_idx].id,
                }
            )

        def emit_balance(purpose: str, v_id: str, b_id: str, m_idx: int, s: int, e: int) -> None:
            src_id = "SUPPLY" if purpose == "balance_in" else machines[m_idx].id
            dst_id = machines[m_idx].id if purpose == "balance_in" else "SUPPLY"
            transports.append(
                {
                    "id": alloc.next_id("T"),
                    "lot": v_id,
                    "from": src_id,
                    "to": dst_id,
                    "start": s,
                    "end": e,
                    "purpose": purpose,
                    "batch": b_id,
                }
            )

        def emit_process(j_idx: int, o_idx: int, s: int, e: int, b_id: str | None) -> None:
            rec: dict[str, Any] = {
                "op": jobs[j_idx].route[o_idx].id,
                "start": s,
                "end": e,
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
                if not ro and batch_virt_occ[src] is None and batch_active[src]:
                    batch_active[src] = False
                    if batch_release_max[src] > batch_free[src]:
                        batch_free[src] = batch_release_max[src]

        def clear_single_real_occupant(j_occ: int, o_occ: int, m_idx: int) -> None:
            nonlocal robot_free
            done_time = op_end[j_occ][o_occ]
            t_start = robot_free if robot_free >= done_time else done_time
            t_end = t_start + self._t_dur(m_idx, buf_idx, job_qtys[j_occ])

            nxt = o_occ + 1
            if (
                nxt < job_lens[j_occ]
                and next_op[j_occ] == nxt
                and jobs[j_occ].route[nxt].machine_idx == buf_idx
            ):
                emit_route(j_occ, nxt, m_idx, buf_idx, t_start, t_end)
                emit_process(j_occ, nxt, t_end, t_end, None)
                op_end[j_occ][nxt] = t_end
                next_op[j_occ] = nxt + 1
            else:
                emit_unblock(j_occ, o_occ, m_idx, t_start, t_end)

            robot_free = t_end
            job_loc[j_occ] = buf_idx
            if t_end > job_ready[j_occ]:
                job_ready[j_occ] = t_end
            release_source(j_occ, m_idx, t_end)

        def clear_completed_batch_machine(m_idx: int) -> None:
            nonlocal robot_free
            if not batch_active[m_idx]:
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
                batch_active[m_idx] = False
                if batch_release_max[m_idx] > batch_free[m_idx]:
                    batch_free[m_idx] = batch_release_max[m_idx]
            elif batch_active[m_idx]:
                batch_active[m_idx] = False
                if batch_release_max[m_idx] > batch_free[m_idx]:
                    batch_free[m_idx] = batch_release_max[m_idx]

        def estimate_batch_clear_time(m_idx: int) -> int:
            if not batch_active[m_idx]:
                return batch_free[m_idx]
            sim_r = robot_free
            sim_rel = batch_release_max[m_idx]
            for j_occ, o_occ in batch_real_occ[m_idx]:
                dt = op_end[j_occ][o_occ]
                s = sim_r if sim_r >= dt else dt
                e = s + self._t_dur(m_idx, buf_idx, job_qtys[j_occ])
                sim_r = e
                if e > sim_rel:
                    sim_rel = e
            v_occ = batch_virt_occ[m_idx]
            if v_occ is not None:
                _, _, b_end = v_occ
                s = sim_r if sim_r >= b_end else b_end
                e = s + tt[m_idx][buf_idx]
                sim_r = e
                if e > sim_rel:
                    sim_rel = e
            return sim_rel if sim_rel > batch_free[m_idx] else batch_free[m_idx]

        def estimate_earliest_start(j_idx: int) -> int:
            o_idx = next_op[j_idx]
            dst = jobs[j_idx].route[o_idx].machine_idx
            src = job_loc[j_idx]
            if dst == buf_idx:
                if src == buf_idx:
                    return job_ready[j_idx]
                return robot_free if robot_free >= job_ready[j_idx] else job_ready[j_idx]
            if is_discrete[dst]:
                if src == dst:
                    return job_ready[j_idx]
                occ = discrete_occ[dst]
                if occ is None:
                    return max(robot_free, job_ready[j_idx], discrete_free[dst])
                j_occ, o_occ = occ
                t_clr = max(robot_free, op_end[j_occ][o_occ]) + self._t_dur(
                    dst, buf_idx, job_qtys[j_occ]
                )
                return max(t_clr, job_ready[j_idx])
            # Batch machine dst.
            t_clr = estimate_batch_clear_time(dst)
            return max(robot_free, job_ready[j_idx], t_clr)

        steps = 0
        while any(next_op[j] < job_lens[j] for j in range(n_jobs)):
            # Pick dispatchable job minimizing (est, -remaining_p, job_idx).
            best_choice: tuple[int, int, int, list[int] | None, int] | None = None
            for j_idx in range(n_jobs):
                o_idx = next_op[j_idx]
                if o_idx >= job_lens[j_idx]:
                    continue
                est = estimate_earliest_start(j_idx)
                dst = jobs[j_idx].route[o_idx].machine_idx
                if is_batch[dst]:
                    batch_sel = self._select_online_batch(j_idx, dst, est, next_op, job_ready)
                    if batch_sel is None:
                        continue
                    members, nv = batch_sel
                else:
                    members, nv = None, 0

                key = (est, -self._rem_p[j_idx][o_idx], j_idx)
                if best_choice is None or key < best_choice[:3]:
                    best_choice = (key[0], key[1], key[2], members, nv)

            if best_choice is None:
                return LRPTResult(
                    objective=None,
                    schedule=None,
                    steps=steps,
                    elapsed_seconds=time.monotonic() - t0,
                    stop_reason="infeasible",
                )

            _, _, j_idx, batch_members, need_virtual = best_choice
            o_idx = next_op[j_idx]
            op = jobs[j_idx].route[o_idx]
            dst = op.machine_idx
            src = job_loc[j_idx]
            steps += 1

            # Case 1: Buffer op (p == 0).
            if dst == buf_idx:
                if src != buf_idx:
                    t_start = robot_free if robot_free >= job_ready[j_idx] else job_ready[j_idx]
                    t_end = t_start + self._t_dur(src, buf_idx, job_qtys[j_idx])
                    emit_route(j_idx, o_idx, src, buf_idx, t_start, t_end)
                    robot_free = t_end
                    job_loc[j_idx] = buf_idx
                    job_ready[j_idx] = t_end
                    release_source(j_idx, src, t_end)
                arr = job_ready[j_idx]
                emit_process(j_idx, o_idx, arr, arr, None)
                op_end[j_idx][o_idx] = arr
                next_op[j_idx] = o_idx + 1
                continue

            # Case 2: Discrete machine op.
            if is_discrete[dst]:
                if src == dst:
                    p_start = job_ready[j_idx]
                    p_end = p_start + op.p
                    emit_process(j_idx, o_idx, p_start, p_end, None)
                    op_end[j_idx][o_idx] = p_end
                    job_ready[j_idx] = p_end
                    discrete_occ[dst] = (j_idx, o_idx)
                    next_op[j_idx] = o_idx + 1
                    continue

                if discrete_occ[dst] is not None:
                    occ = discrete_occ[dst]
                    assert occ is not None
                    clear_single_real_occupant(occ[0], occ[1], dst)

                t_start = max(robot_free, job_ready[j_idx], discrete_free[dst])
                t_end = t_start + self._t_dur(src, dst, job_qtys[j_idx])
                emit_route(j_idx, o_idx, src, dst, t_start, t_end)
                robot_free = t_end
                job_loc[j_idx] = dst
                release_source(j_idx, src, t_end)

                p_start = t_end
                p_end = p_start + op.p
                emit_process(j_idx, o_idx, p_start, p_end, None)
                op_end[j_idx][o_idx] = p_end
                job_ready[j_idx] = p_end
                discrete_occ[dst] = (j_idx, o_idx)
                next_op[j_idx] = o_idx + 1
                continue

            # Case 3: Batch machine op (online greedy batch).
            assert batch_members is not None
            if batch_active[dst]:
                clear_completed_batch_machine(dst)

            # Re-order chosen batch members by earliest arrival readiness, then LRPT, then job_idx.
            ordered_members = sorted(
                batch_members,
                key=lambda mj: (job_ready[mj], -self._rem_p[mj][next_op[mj]], mj),
            )
            member_ops: list[tuple[int, int]] = [(mj, next_op[mj]) for mj in ordered_members]

            b_id = alloc.next_id("B")
            v_id: str | None = None
            if need_virtual:
                v_id = alloc.next_id("V")
                virtual_out.append({"id": v_id, "qty": 1, "batch": b_id})

            max_arrival = 0
            for idx_m, (mj, mo) in enumerate(member_ops):
                msrc = job_loc[mj]
                t_start = max(robot_free, job_ready[mj], batch_free[dst])
                t_end = t_start + self._t_dur(msrc, dst, job_qtys[mj])
                emit_route(mj, mo, msrc, dst, t_start, t_end)
                robot_free = t_end
                job_loc[mj] = dst
                job_ready[mj] = t_end
                release_source(mj, msrc, t_end)
                if t_end > max_arrival:
                    max_arrival = t_end

                # Load virtual unit right after first real member arrives.
                if idx_m == 0 and v_id is not None:
                    v_start = max(robot_free, batch_free[dst])
                    v_end = v_start + tt[buf_idx][dst]
                    emit_balance("balance_in", v_id, b_id, dst, v_start, v_end)
                    robot_free = v_end
                    if v_end > max_arrival:
                        max_arrival = v_end

            b_dur = max(jobs[mj].route[mo].p for mj, mo in member_ops)
            b_start = max_arrival
            b_end = b_start + b_dur
            batches_out.append(
                {
                    "id": b_id,
                    "machine": machines[dst].id,
                    "ops": [jobs[mj].route[mo].id for mj, mo in member_ops],
                    "virtual": [v_id] if v_id is not None else [],
                    "start": b_start,
                    "end": b_end,
                }
            )
            for mj, mo in member_ops:
                emit_process(mj, mo, b_start, b_end, b_id)
                op_end[mj][mo] = b_end
                job_ready[mj] = b_end
                next_op[mj] = mo + 1

            batch_active[dst] = True
            batch_real_occ[dst] = list(member_ops)
            batch_release_max[dst] = b_end
            batch_virt_occ[dst] = (v_id, b_id, b_end) if (unload_trip and v_id is not None) else None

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
                return LRPTResult(
                    objective=None,
                    schedule=None,
                    steps=steps,
                    elapsed_seconds=time.monotonic() - t0,
                    stop_reason="infeasible",
                )
            if last_end > makespan:
                makespan = last_end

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
        return LRPTResult(
            objective=makespan,
            schedule=schedule,
            steps=steps,
            elapsed_seconds=time.monotonic() - t0,
            stop_reason="completed",
        )


def solve_lrpt(instance: dict[str, Any], rules: dict[str, Any]) -> LRPTResult:
    problem = Problem.from_dicts(instance, rules)
    return LRPTSolver(problem).solve()


def main(argv: list[str] | None = None) -> int:
    parser = build_common_arg_parser(
        prog="solvers.baselines.lrpt",
        description="M1-6 Baseline B: Deterministic LRPT + Earliest-Available-Robot dispatcher for ding-m0.",
    )
    args = parser.parse_args(argv)

    def _exec(
        problem: Problem,
        _user_params: dict[str, Any],
        _seed: int,
        _wall_seconds: float | None,
        on_improvement: Callable[[int, dict[str, Any], int, int, float], None],
        _on_iteration: Callable[[int, int | None, int, float], None],
    ) -> dict[str, Any]:
        res = LRPTSolver(problem).solve()
        if res.objective is not None and res.schedule is not None:
            on_improvement(res.objective, res.schedule, 1, 1, res.elapsed_seconds)
        return {
            "best_objective": res.objective,
            "best_schedule": res.schedule,
            "fe": 1,
            "unique_decodes": 1,
            "iterations_completed": 1,
            "stop_reason": res.stop_reason,
        }

    return run_solver_cli(
        solver_name="lrpt",
        input_dir=args.input_dir,
        output_dir=args.output_dir,
        work_dir=args.work_dir,
        mode_override=args.mode,
        execute_fn=_exec,
    )


if __name__ == "__main__":
    sys.exit(main())
