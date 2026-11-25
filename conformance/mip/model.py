"""Independent event-time mixed integer formulation of D2 §2 (registered inputs)."""

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from itertools import combinations, count
import json
import math
from time import monotonic

import highspy as hs

from .problem import MAX_TICK, Problem, Start, balance


@dataclass
class Trip:
    start: object
    end: object
    on: object
    owner: object
    record: dict
    via_buffer: object = 0


def digest(obj):
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return "sha256:" + sha256(raw).hexdigest()


class Model:
    def __init__(self, problem, horizon, seed):
        self.p, self.H, self.seed = problem, horizon, seed
        self.h = hs.Highs()
        self.h.setOptionValue("output_flag", False)
        self.h.setOptionValue("threads", 1)
        self.h.setOptionValue("mip_abs_gap", 0.0)
        self.h.setOptionValue("mip_rel_gap", 0.0)
        self.h.setOptionValue("mip_feasibility_tolerance", 1e-8)
        self.start_values = []
        self.trips, self.slots = [], []
        self.process, self.inbound, self.release = {}, {}, {}
        self.bound = 0
        names = set(problem.names)
        def fresh():
            for k in count(1):
                key = f"Mip{k}"
                if key not in names:
                    yield key
        self.names = fresh()
        for i in problem.ops:
            guess = seed.process.get(i, {})
            self.process[i] = (self.tick(guess.get("start", 0)), self.tick(guess.get("end", 0)))
        ends = [self.process[j["route"][-1]["id"]][1] for j in problem.jobs]
        self.cost = self.tick(max(self.guess(x) for x in ends))
        self.h.changeColCost(self.cost.index, 1)
        for end in ends:
            self.h.addConstr(self.cost >= end)
        self.real_jobs()
        self.machines()
        for a, b in combinations(self.trips, 2):
            if a.owner != b.owner:  # Same lot's trips already form one chain.
                self.disjoint(a.start, a.end, a.on, b.start, b.end, b.on)

    def var(self, ub, guess):
        v = self.h.addVariable(ub=ub, type=hs.HighsVarType.kInteger)
        self.start_values.append(guess)
        return v

    def tick(self, guess):
        return self.var(self.H, guess)

    def bit(self, guess):
        return self.var(1, int(guess))

    @staticmethod
    def value(expr, values):
        if isinstance(expr, (int, float)):
            return expr
        if isinstance(expr, hs.highs_var):
            return values[expr.index]
        return expr.evaluate(values)

    def guess(self, expr):
        return round(self.value(expr, self.start_values))

    def disjoint(self, a, b, on, c, d, other_on):
        # [a,b) then [c,d), or the reverse. All endpoints are in [0,H].
        before = self.bit(self.guess(b) <= self.guess(c))
        self.h.addConstr(b <= c + self.H * (1 - before + 2 - on - other_on))
        self.h.addConstr(d <= a + self.H * (before + 2 - on - other_on))

    def trip(self, owner, source, dest, purpose, ref, on, duration, ready, via_buffer=0, seed_ref=None):
        guessed = self.seed.trips.get((purpose, seed_ref or ref[1]), {})
        ss = self.tick(guessed.get("start", self.guess(ready)))
        ee = self.tick(guessed.get("end", self.guess(ready)))
        self.h.addConstr(ee == ss + duration)
        self.h.addConstr(ss >= ready)
        # For absent transfers manufacture a zero-width handoff at 'ready'.
        if not isinstance(on, int) or on != 1:
            self.h.addConstr(ss <= ready + self.H * on)
        record = {"id": next(self.names), "from": source, "to": dest,
                  "lot": owner, "purpose": purpose, ref[0]: ref[1]}
        result = Trip(ss, ee, on, owner, record, via_buffer)
        self.trips.append(result)
        return result

    def real_jobs(self):
        p, buf = self.p, self.p.buffer
        self.discrete_work = defaultdict(int)
        terminal_departures = defaultdict(list)
        for j in p.jobs:
            prev, prev_end, prev_id, prev_unblock, previous_trip = buf, 0, None, 0, None
            path_bound = 0
            for k, op in enumerate(j["route"]):
                i, m, q = op["id"], op["machine"], j["qty"]
                ready = previous_trip.end if previous_trip is not None else prev_end
                direct = int(prev != m)
                on = 1 if direct else prev_unblock
                duration = (p.travel(prev, m, q) * (1 - prev_unblock)
                            + p.travel(buf, m, q) * prev_unblock)
                inbound = self.trip(j["id"], prev, m, "route", ("op", i), on,
                                    duration, ready, prev_unblock)
                self.inbound[i] = inbound
                s, e = self.process[i]
                self.h.addConstr(s >= inbound.end)
                self.h.addConstr(e >= s + op["p"])
                if m not in p.batch:
                    self.h.addConstr(e == s + op["p"])
                    self.discrete_work[m] += op["p"] + duration
                if prev_id is not None and prev != buf:
                    if prev == m:
                        # In-place discrete handoff splits a single reservation at prev_end.
                        self.release[prev_id] = ready
                    elif previous_trip is None:
                        self.release[prev_id] = inbound.end
                    else:
                        guessed = self.guess(ready if self.guess(prev_unblock) else inbound.end)
                        depart = self.tick(guessed)
                        self.h.addConstr(depart >= ready)
                        self.h.addConstr(depart <= ready + self.H * (1 - prev_unblock))
                        self.h.addConstr(depart <= inbound.end)
                        self.h.addConstr(depart >= inbound.end - self.H * prev_unblock)
                        self.release[prev_id] = depart
                    if prev not in p.batch:
                        self.discrete_work[prev] += (p.travel(prev, m, q) * (1-prev_unblock)
                                                     + p.travel(prev, buf, q) * prev_unblock)
                direct_cost = p.travel(prev, m, q)
                indirect_cost = p.travel(prev, buf, q) + p.travel(buf, m, q)
                path_bound += op["p"] + min(direct_cost, indirect_cost)
                next_machine = j["route"][k+1]["machine"] if k+1 < len(j["route"]) else None
                previous_trip, prev_unblock = None, 0
                if m != buf and next_machine != buf:
                    forced = m in p.batch and next_machine == m
                    prev_unblock = 1 if forced else self.bit(("unblock", i) in self.seed.trips)
                    d = p.travel(m, buf, q)
                    previous_trip = self.trip(j["id"], m, buf, "unblock", ("after_op", i),
                                              prev_unblock, d * prev_unblock, e)
                    if next_machine is None:
                        # An undisturbed last visit holds the machine forever. H
                        # is indistinguishable from infinity to positive later visits.
                        self.release[i] = previous_trip.end + self.H * (1-prev_unblock)
                        # Materialize [0,H] endpoint for safe big-M deactivation.
                        guess = self.guess(previous_trip.end) if self.guess(prev_unblock) else self.H
                        release = self.tick(guess)
                        self.h.addConstr(release >= self.H * (1-prev_unblock))
                        self.h.addConstr(release >= previous_trip.end)
                        self.h.addConstr(release <= self.release[i])
                        self.release[i] = release
                        if m not in p.batch:
                            terminal_departures[m].append(d)
                prev, prev_end, prev_id = m, e, i
            self.bound = max(self.bound, path_bound)
        for m, work in self.discrete_work.items():
            if m != buf:
                ends = terminal_departures[m]
                # All terminal visits except at most the last must leave before C.
                self.h.addConstr(self.cost >= work + sum(ends) - max(ends, default=0))
        self.h.addConstr(self.cost >= self.bound)
        # At registration capacity_lots >= all real lots. A real job is a
        # single continuous-location chain, virtual units never enter the buffer.

    def machines(self):
        for m, ops in self.p.by_machine.items():
            if m in self.p.batch:
                self.batch_machine(m, ops)
            elif m != self.p.buffer:
                for i, j in combinations(ops, 2):
                    if self.p.owner[i] != self.p.owner[j]:
                        self.disjoint(self.inbound[i].start, self.release[i], 1,
                                      self.inbound[j].start, self.release[j], 1)

    def batch_machine(self, m, ops):
        p, cap = self.p, self.p.machines[m]["capacity"]
        memberships = defaultdict(list)
        previous_right, previous_used = 0, 1
        for k in range(len(ops)):
            seed_slots = self.seed.slots[m]
            candidate = seed_slots[k] if k < len(seed_slots) else {}
            members = set(candidate.get("ops", []))
            x = {i: self.bit(i in members) for i in ops}
            used = self.bit(bool(members))
            self.h.addConstr(sum(x.values()) >= used)
            self.h.addConstr(sum(x.values()) <= len(ops)*used)
            self.h.addConstr(used <= previous_used)
            previous_used = used
            grouped = defaultdict(list)
            for i in ops:
                memberships[i].append(x[i])
                grouped[p.owner[i]].append(x[i])
            for same_job in grouped.values():
                if len(same_job) > 1:
                    self.h.addConstr(sum(same_job) <= 1)
            real = sum(p.qty[p.owner[i]] * x[i] for i in ops)
            r0 = self.guess(real)
            v = self.bit(bool(balance(p.machines[m], r0)) if members else False)
            self.h.addConstr(v <= used)
            self.h.addConstr(real + v <= cap)
            if p.machines[m]["layout"] == "cross":
                pairs = self.var(cap//2, (r0+self.guess(v))//2)
                self.h.addConstr(real + v == 2*pairs)
            else:
                # Disjoint integer ranges of valid real totals. A forbidden
                # total can only be used if adding exactly one makes it legal.
                ranges = []
                cuts = sorted({0, 1, 2, max(1, cap-1), cap, cap+1})
                for a, b in zip(cuts, cuts[1:]):
                    virt = balance(p.machines[m], a) if a else 0
                    if a <= cap and virt is not None:
                        ranges.append((a, b-1, virt, self.bit(a <= r0 < b)))
                self.h.addConstr(sum(z for _, _, _, z in ranges) == 1)
                self.h.addConstr(real >= sum(a*z for a, _, _, z in ranges))
                self.h.addConstr(real <= sum(b*z for _, b, _, z in ranges))
                self.h.addConstr(v == sum(vv*z for _, _, vv, z in ranges))
            start = self.tick(candidate.get("start", self.H))
            end = self.tick(candidate.get("end", self.H))
            # Sum of threshold increments equals the maximum member duration.
            dur, prev_p = 0, 0
            for level in sorted({p.ops[i]["p"] for i in ops}):
                group = [x[i] for i in ops if p.ops[i]["p"] >= level]
                reached = used
                if prev_p:
                    reached = self.bit(any(self.guess(xx) for xx in group))
                    self.h.addConstr(sum(group) >= reached)
                    self.h.addConstr(sum(group) <= len(group)*reached)
                dur += (level-prev_p)*reached
                prev_p = level
            self.h.addConstr(end == start + dur)
            bid, vid = next(self.names), next(self.names)
            virtual_trips = []
            for purpose, src, dst, d, ready in [
                ("balance_in", "SUPPLY", m, p.travel(p.buffer,m,1), 0),
                ("balance_out", m, "SUPPLY", p.travel(m,p.buffer,1), end),
            ]:
                if purpose == "balance_out" and not p.unload:
                    continue
                move = self.trip(vid, src, dst, purpose, ("batch",bid), v, d*v, ready,
                                 seed_ref=candidate.get("id", "-"))
                virtual_trips.append(move)
            vin = virtual_trips[0]
            self.h.addConstr(start >= vin.end)
            first = [self.guess(self.inbound[i].start) for i in members if i in x]
            last = [self.guess(self.release[i]) for i in members if i in x]
            if self.guess(v):
                first.append(self.guess(vin.start))
                if p.unload:
                    last.append(self.guess(virtual_trips[-1].end))
            left = self.tick(min(first, default=self.guess(start)))
            right = self.tick(max(last + [self.guess(end)]))
            self.h.addConstr(previous_right <= left)
            previous_right = right
            self.h.addConstr(left <= start)
            self.h.addConstr(right >= end)
            self.h.addConstr(left <= vin.start + self.H*(1-v))
            if p.unload:
                self.h.addConstr(right >= virtual_trips[-1].end)
            for i in ops:
                slack = self.H*(1-x[i])
                s, e = self.process[i]
                self.h.addConstr(s >= start-slack)
                self.h.addConstr(s <= start+slack)
                self.h.addConstr(e >= end-slack)
                self.h.addConstr(e <= end+slack)
                self.h.addConstr(left <= self.inbound[i].start + slack)
                self.h.addConstr(right >= self.release[i] - slack)
            self.slots.append((m, bid, vid, x, v, start, end))
        for i in ops:
            self.h.addConstr(sum(memberships[i]) == 1)

    def vector_feasible(self, vals):
        """Verify the rounded assignment exactly against the built integer matrix."""
        lp = self.h.getLp()
        if any(type(x) is not int or not lo <= x <= hi
               for x, lo, hi in zip(vals, lp.col_lower_, lp.col_upper_)):
            return False
        for row, (lo, hi) in enumerate(zip(lp.row_lower_, lp.row_upper_)):
            _, idx, coefficients = self.h.getRowEntries(row)
            activity = sum(int(c)*vals[int(i)] for i, c in zip(idx, coefficients))
            if not lo <= activity <= hi:
                return False
        return True

    def schedule(self, values):
        val = lambda x: round(self.value(x, values))
        batches, virtual, transports = [], [], []
        assigned = {}
        for m, bid, vid, x, v, ss, ee in self.slots:
            members = [i for i in x if val(x[i])]
            if members:
                vu = [vid] if val(v) else []
                batches.append(dict(id=bid, machine=m, ops=members, virtual=vu,
                                    start=val(ss), end=val(ee)))
                assigned.update(dict.fromkeys(members, bid))
                if vu:
                    virtual.append(dict(id=vid, batch=bid, qty=1))
        for move in self.trips:
            if val(move.on):
                rec = dict(move.record, start=val(move.start), end=val(move.end))
                if val(move.via_buffer):
                    rec["from"] = self.p.buffer
                transports.append(rec)
        processes = []
        for i, (s, e) in self.process.items():
            obj = dict(op=i, start=val(s), end=val(e))
            if i in assigned:
                obj["batch"] = assigned[i]
            processes.append(obj)
        cost = max(val(self.process[j["route"][-1]["id"]][1]) for j in self.p.jobs)
        return dict(schema="fsp-bpm-lb-t/schedule@3", instance=digest(self.p.instance),
                    rules=digest(self.p.rules), batches=batches, virtual_units=virtual,
                    processes=processes, transports=transports, claimed_objective=cost)


def solve(instance, rules, seconds=60, upper_schedule=None):
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("seconds must be positive and finite")
    build_start = monotonic()
    problem = Problem(instance, rules)
    structural, tail = problem.horizons()
    seeds = []
    for source, candidate in [("serial", problem.serial()), ("supplied", upper_schedule)]:
        if candidate is None:
            continue
        try:
            start = Start(candidate)
            cost = max(start.process[j["route"][-1]["id"]]["end"] for j in problem.jobs)
            if type(cost) is int and 0 <= cost <= MAX_TICK:
                seeds.append((cost, source, start))
        except (KeyError, TypeError, IndexError, ValueError):
            continue

    model, incumbent, seed_source = None, None, None
    for cost, source, start in sorted(seeds, key=lambda item: item[0]):
        # This reduced domain is used for optimization ONLY after a complete
        # integer assignment in it has passed every model constraint.
        H = min(structural, max(start.last, cost + tail))
        try:
            candidate = Model(problem, H, start)
            values = candidate.start_values
            if candidate.vector_feasible(values):
                schedule = candidate.schedule(values)
                if schedule["claimed_objective"] == cost:
                    model, incumbent, seed_source = candidate, schedule, source
                    break
        except (KeyError, TypeError, ValueError, OverflowError):
            if source != "supplied":
                raise
    if model is None:
        model = Model(problem, structural, Start(dict(processes=[], transports=[], batches=[])))
    else:
        model.h.addConstr(model.cost <= incumbent["claimed_objective"])
        model.h.setSolution(len(model.start_values), list(range(len(model.start_values))),
                            model.start_values)

    solver = model.h
    solver.setOptionValue("time_limit", seconds)
    solve_start = monotonic()
    solver.run()
    solve_seconds = monotonic() - solve_start
    info = solver.getInfo()
    raw_status = solver.getModelStatus()
    if info.primal_solution_status == hs.kSolutionStatusFeasible:
        values = [round(x) for x in solver.getSolution().col_value]
        if model.vector_feasible(values):
            solution = model.schedule(values)
            if incumbent is None or solution["claimed_objective"] <= incumbent["claimed_objective"]:
                incumbent = solution
    objective = incumbent["claimed_objective"] if incumbent is not None else None
    # The objective is integral. Preserve a downward margin at near-integer
    # numerical dual bounds. A backend limit or an unavailable dual is explicit.
    raw_bound = info.mip_dual_bound
    bound = model.bound
    normal = raw_status in (hs.HighsModelStatus.kOptimal, hs.HighsModelStatus.kTimeLimit)
    if normal and info.valid and math.isfinite(raw_bound) and abs(raw_bound) < 1e19:
        bound = max(bound, math.ceil(raw_bound - 1e-6))
    if objective is not None and bound > objective:
        raise RuntimeError("MIP lower bound exceeds a checked feasible assignment")
    if objective is not None and objective == bound and normal:
        status = "optimal"
    elif raw_status == hs.HighsModelStatus.kTimeLimit:
        status = "time_limit"
    elif raw_status == hs.HighsModelStatus.kInfeasible and incumbent is None:
        status = "infeasible"
    else:
        status = "solver_error"
    return dict(status=status, objective=objective, lower_bound=bound, schedule=incumbent,
                solve_seconds=solve_seconds, build_seconds=solve_start-build_start,
                solver_status=solver.modelStatusToString(raw_status), horizon=model.H,
                seed_source=seed_source, nodes=info.mip_node_count,
                raw_dual_bound=raw_bound if info.valid and math.isfinite(raw_bound) else None)
