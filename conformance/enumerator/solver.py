"""Enumerate batch memberships, optional unblocks and disjunctive resource orders.

Times are integer ticks. There is no time discretization beyond the input tick.
This module does not import a referee, a constraint solver or another optimizer.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations
import hashlib
import json
import time

from .inputs import validate

MAX_TICK = 2**31 - 1


class SearchLimit(RuntimeError):
    """No optimality certificate is available when the tiny search budget expires."""


def digest(value):
    # Registered instance/rule fields and key names are in the frozen JSON domain.
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(data).hexdigest()


class Names:
    def __init__(self, taken):
        self.taken = set(taken)
        self.counters = {}

    def next(self, prefix):
        n = self.counters.get(prefix, 0)
        while f"{prefix}{n}" in self.taken:
            n += 1
        self.counters[prefix] = n + 1
        name = f"{prefix}{n}"
        self.taken.add(name)
        return name


@dataclass(frozen=True)
class Visit:
    # Node numbers of start/end anchors. None means a member never leaves.
    enters: tuple[int, ...]
    exits: tuple[int, ...] | None


@dataclass
class Plan:
    durations: list = field(default_factory=list)
    precedences: set = field(default_factory=set)
    resources: list = field(default_factory=list)
    transports: dict = field(default_factory=dict)
    processes: dict = field(default_factory=dict)
    batches: dict = field(default_factory=dict)
    virtuals: list = field(default_factory=list)
    terminals: list = field(default_factory=list)

    def node(self, duration):
        number = len(self.durations)
        self.durations.append(duration)
        return number

    def earliest(self, arcs):
        """Earliest feasible node start times, or None for a positive cycle."""
        n = len(self.durations)
        starts = [0] * n
        degree = [0] * n
        children = [[] for _ in range(n)]
        for src, dst in arcs:
            children[src].append(dst)
            degree[dst] += 1
        ready = [a for a in range(n) if degree[a] == 0]
        visited = 0
        while ready:
            src = ready.pop()
            visited += 1
            end = starts[src] + self.durations[src]
            for dst in children[src]:
                starts[dst] = max(starts[dst], end)
                degree[dst] -= 1
                if degree[dst] == 0:
                    ready.append(dst)
        return starts if visited == n else None

    def conflict(self, starts, ends):
        for visits in self.resources:
            intervals = []
            for i, visit in enumerate(visits):
                a = min(starts[k] for k in visit.enters)
                z = max(ends[k] for k in visit.exits) if visit.exits else float("inf")
                intervals.append((a, z, i))
            intervals.sort()
            for first, second in zip(intervals, intervals[1:]):
                if first[1] > second[0]:
                    return visits[first[2]], visits[second[2]]
        return None

    def witness(self, ctx, starts, ends, objective):
        def interval(n):
            return {"start": starts[n], "end": ends[n]}
        transports = [record | interval(n) for n, record in self.transports.items()]
        processes = [record | interval(n) for n, record in self.processes.values()]
        batches = [record | interval(n) for n, record in self.batches.items()]
        return {
            "schema": "fsp-bpm-lb-t/schedule@3", "instance": ctx.inst_hash,
            "rules": ctx.rule_hash, "claimed_objective": objective,
            "transports": sorted(transports, key=lambda t: (t["start"], t["end"], t["id"])),
            "processes": sorted(processes, key=lambda p: (p["start"], p["end"], p["op"])),
            "batches": sorted(batches, key=lambda b: (b["start"], b["id"])),
            "virtual_units": self.virtuals,
        }


class Search:
    def __init__(self, instance, rules, max_states, max_seconds):
        if max_states < 1 or max_seconds <= 0:
            raise ValueError("positive state and wall budgets required")
        self.i = instance
        self.r = rules
        self.inst_hash, self.rule_hash = digest(instance), digest(rules)
        self.machines = {m["id"]: m for m in instance["machines"]}
        self.buffer, = [k for k, m in self.machines.items() if m["kind"] == "buffer"]
        self.jobs = instance["jobs"]
        self.owner = {o["id"]: j["id"] for j in self.jobs for o in j["route"]}
        self.qty = {j["id"]: j["qty"] for j in self.jobs}
        self.ops = {o["id"]: o for j in self.jobs for o in j["route"]}
        self.order = {k: n for n, k in enumerate(instance["transport"]["order"])}
        self.limit, self.deadline = max_states, time.monotonic() + max_seconds
        self.states = self.plans = self.pruned_bound = self.pruned_cycles = 0
        self.first_upper = None
        self.best = MAX_TICK + 1
        self.schedule = None

    def count(self):
        if self.states >= self.limit or time.monotonic() > self.deadline:
            raise SearchLimit(f"unproven: search budget exhausted after {self.states} states")
        self.states += 1

    def virtual_count(self, group):
        m = self.machines[self.ops[group[0]]["machine"]]
        total = sum(self.qty[self.owner[o]] for o in group)
        for extra in (0, 1):
            q = total + extra
            balanced = q % 2 == 0 if m["layout"] == "cross" else q not in (1, m["capacity"] - 1)
            if balanced and q <= m["capacity"]:
                return extra
        return None

    def partitions(self, remaining, prefix=()):
        """Partition unlabeled operations by anchoring the first uncovered member."""
        self.count()
        if not remaining:
            yield prefix
            return
        head, *tail = remaining
        m = self.ops[head]["machine"]
        pool = [o for o in tail if self.ops[o]["machine"] == m and self.owner[o] != self.owner[head]]
        for size in reversed(range(len(pool) + 1)):
            for peers in combinations(pool, size):
                self.count()
                group = (head,) + peers
                if len({self.owner[o] for o in group}) == len(group) and self.virtual_count(group) is not None:
                    left = [o for o in tail if o not in peers]
                    yield from self.partitions(left, prefix + (group,))

    def build(self, groups, unblocks):
        plan = Plan()
        names = Names(set(self.machines) | set(self.owner) | set(self.qty) |
                      {"SUPPLY", self.i["robot"]["id"]})
        visits = {k: [] for k in self.machines}

        def trip(lot, qty, a, b, purpose, **links):
            src = self.buffer if a == "SUPPLY" else a
            dst = self.buffer if b == "SUPPLY" else b
            length = self.i["transport"]["matrix"][self.order[src]][self.order[dst]]
            if self.r["transport_time"] == "per_unit_at_batch" and any(
                self.machines[k]["kind"] == "batch" for k in (src, dst)
            ):
                length *= qty
            n = plan.node(length)
            plan.transports[n] = {"id": names.next("T"), "lot": lot, "from": a, "to": b,
                                  "purpose": purpose, **links}
            return n

        batch_of = {}
        arrivals = {}
        releases = {}
        for group in groups:
            m = self.ops[group[0]]["machine"]
            b = names.next("B")
            n = plan.node(max(self.ops[o]["p"] for o in group))
            arrivals[n], releases[n] = [], []
            virtuals = []
            if self.virtual_count(group):
                v = names.next("V")
                plan.virtuals.append({"id": v, "qty": 1, "batch": b})
                virtuals.append(v)
                arrive = trip(v, 1, "SUPPLY", m, "balance_in", batch=b)
                arrivals[n].append(arrive)
                plan.precedences.add((arrive, n))
                if self.r["batch"]["virtual"]["unload"] == "trip_to_supply":
                    leave = trip(v, 1, m, "SUPPLY", "balance_out", batch=b)
                    releases[n].append(leave)
                    plan.precedences.add((n, leave))
            plan.batches[n] = {"id": b, "machine": m, "ops": sorted(group), "virtual": virtuals}
            for o in group:
                batch_of[o] = n

        for j in self.jobs:
            pos = self.buffer
            activities = []
            real_moves = []
            for op in j["route"]:
                o, dst = op["id"], op["machine"]
                if pos != dst:
                    t = trip(j["id"], j["qty"], pos, dst, "route", op=o)
                    activities.append(t)
                    real_moves.append(t)
                    if o in batch_of:
                        arrivals[batch_of[o]].append(t)
                elif o in batch_of:
                    # In-place transition from a preceding batch permanently occupies it (§2.9).
                    return None

                material = {"op": o}
                if o in batch_of:
                    n = batch_of[o]
                    material["batch"] = plan.batches[n]["id"]
                else:
                    n = plan.node(op["p"])
                plan.processes[o] = (n, material)
                activities.append(n)
                pos = dst
                if o in unblocks:
                    t = trip(j["id"], j["qty"], pos, self.buffer, "unblock", after_op=o)
                    activities.append(t)
                    real_moves.append(t)
                    pos = self.buffer
            plan.precedences.update(zip(activities, activities[1:]))
            plan.terminals.append(plan.processes[j["route"][-1]["id"]][0])

            for index, enter in enumerate(real_moves):
                t = plan.transports[enter]
                m = t["to"]
                leave = real_moves[index + 1] if index + 1 < len(real_moves) else None
                if self.machines[m]["kind"] == "discrete":
                    visits[m].append(Visit((enter,), None if leave is None else (leave,)))
                elif self.machines[m]["kind"] == "batch":
                    releases[batch_of[t["op"]]].append(leave)

        for n, record in plan.batches.items():
            exits = releases[n]
            visits[record["machine"]].append(Visit(tuple(arrivals[n]),
                                                   None if None in exits else tuple(exits)))
        plan.resources = [v for v in visits.values() if len(v) > 1]
        plan.resources.append([Visit((t,), (t,)) for t in plan.transports])
        return plan

    def explore(self, plan):
        pending = [plan.precedences]
        while pending:
            self.count()
            arcs = pending.pop()
            starts = plan.earliest(arcs)
            if starts is None:
                self.pruned_cycles += 1
                continue
            ends = [a + d for a, d in zip(starts, plan.durations)]
            lower = max(ends[k] for k in plan.terminals)
            if lower >= self.best or max(ends) > MAX_TICK:
                self.pruned_bound += 1
                continue
            conflict = plan.conflict(starts, ends)
            if conflict is None:
                self.best = lower
                self.schedule = plan.witness(self, starts, ends, lower)
                if self.first_upper is None:
                    self.first_upper = lower
                continue
            a, b = conflict
            # Before means ALL outgoing trips end before ANY incoming trip starts.
            # A permanently occupied reservation cannot be the first one.
            for first, second in ((b, a), (a, b)):
                if first.exits is not None:
                    pending.append(arcs | {(src, dst) for src in first.exits for dst in second.enters})

    def run(self):
        batch_ops = [o for o, op in self.ops.items() if self.machines[op["machine"]]["kind"] == "batch"]
        optional = []
        for j in self.jobs:
            route = j["route"]
            for k, o in enumerate(route):
                if o["machine"] != self.buffer and (k + 1 == len(route) or route[k + 1]["machine"] != self.buffer):
                    optional.append(o["id"])
        for groups in self.partitions(batch_ops):
            for size in range(len(optional) + 1):
                for us in combinations(optional, size):
                    self.count()
                    plan = self.build(groups, frozenset(us))
                    self.plans += 1
                    if plan is not None:
                        self.explore(plan)
        return {"status": "optimal" if self.schedule is not None else "infeasible",
                "objective": self.best if self.schedule is not None else None,
                "schedule": self.schedule, "first_feasible_upper": self.first_upper,
                "states": self.states, "plans": self.plans, "pruned_bound": self.pruned_bound,
                "pruned_cycles": self.pruned_cycles}


def solve(instance, rules, *, max_states=500_000, max_seconds=60):
    """Solve one registered ding-m0 instance. Limit expiry raises; never labels an incumbent optimal."""
    validate(instance, rules)
    if sum(len(j["route"]) for j in instance["jobs"]) > 24:
        raise SearchLimit("unproven: tiny enumerator capped at 24 operations")
    return Search(instance, rules, max_states, max_seconds).run()
