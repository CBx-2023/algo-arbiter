"""Independent CP-SAT formulation for small, registered ding-m0 instances (spec §2).

The model has one process per required operation, one optional unblock per eligible
operation, and one optional group per admissible subset of each batch machine's visits.
No reference-checker or enumerator code is used to create a plan.
"""

from dataclasses import dataclass
from hashlib import sha256
from itertools import combinations
import json

from ortools.sat.python import cp_model


def digest(obj):
    # Registered M0 instances/rules have ASCII field names and bounded integers.
    data = json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()
    return "sha256:" + sha256(data).hexdigest()


@dataclass
class Visit:
    op: dict
    job: dict
    start: object
    end: object
    arrival_start: object
    arrival_end: object
    unblock: object
    unload_start: object
    unload_end: object
    release: object = None


@dataclass
class Move:
    event: dict
    start: object
    end: object
    present: object


@dataclass
class Batch:
    record: dict
    start: object
    end: object
    present: object


class TinyModel:
    """Inputs must have passed M0 registration. Limits bound subset generation for tiny runs."""

    def __init__(self, instance, rules):
        if (
            instance["schema"] != "fsp-bpm-lb-t/instance@3"
            or rules["profile"] != "ding-m0"
            or rules["schema"] != "fsp-bpm-lb-t/rules@3"
        ):
            raise ValueError("registered ding-m0 instance@3 and rules@3 required")
        self.instance, self.rules = instance, rules
        self.m = cp_model.CpModel()
        self.machines = {m["id"]: m for m in instance["machines"]}
        self.buffer = next(m["id"] for m in instance["machines"] if m["kind"] == "buffer")
        self.order = {m: i for i, m in enumerate(instance["transport"]["order"])}
        self.matrix = instance["transport"]["matrix"]
        jobs = instance["jobs"]
        ops = [o for j in jobs for o in j["route"]]
        batch_ops = sum(self.is_batch(o["machine"]) for o in ops)
        longest_trip = max(max(row) for row in self.matrix) * max(j["qty"] for j in jobs)
        # A compact schedule has no idle-only gap. Sum of ALL possible positive
        # action lengths covers even mandatory cleanup after the objective.
        serial = sum(o["p"] for o in ops) + (2 * len(ops) + 2 * batch_ops) * longest_trip
        self.h = min(2**31 - 1, serial)
        self.infinity = self.h + 1
        self.yes, self.no = self.m.new_constant(1), self.m.new_constant(0)
        self.robot = []
        self.resource = {k: [] for k in self.machines}
        self.moves, self.batches, self.visits, self.terminals = [], [], [], []
        self.names = set(self.machines) | {j["id"] for j in jobs} | {o["id"] for o in ops} | {"SUPPLY"}
        self.serials = {}
        for j in jobs:
            self.add_job(j)
        self.add_batches()
        self.m.add_no_overlap(self.robot)
        for spans in self.resource.values():
            self.m.add_no_overlap(spans)
        self.objective = self.time("real_makespan")
        self.m.add_max_equality(self.objective, self.terminals)
        self.m.minimize(self.objective)

    def is_batch(self, k):
        return self.machines[k]["kind"] == "batch"

    def fresh(self, prefix):
        n = self.serials.get(prefix, 0) + 1
        while f"{prefix}{n}" in self.names:
            n += 1
        self.serials[prefix] = n
        name = f"{prefix}{n}"
        self.names.add(name)
        return name

    def time(self, label):
        return self.m.new_int_var(0, self.h, label)

    def add_move(self, src, dst, lot, qty, start, end, active, purpose, link):
        a = self.buffer if src == "SUPPLY" else src
        b = self.buffer if dst == "SUPPLY" else dst
        duration = self.matrix[self.order[a]][self.order[b]]
        if self.rules["transport_time"] == "per_unit_at_batch" and (
            self.is_batch(a) or self.is_batch(b)
        ):
            duration *= qty
        name = self.fresh("T")
        span = self.m.new_optional_interval_var(start, duration, end, active, name)
        self.robot.append(span)
        event = {"id": name, "lot": lot, "from": src, "to": dst, "purpose": purpose, **link}
        self.moves.append(Move(event, start, end, active))

    def reserve(self, machine, start, end, label, active):
        size = self.m.new_int_var(0, self.infinity, label + "/size")
        self.resource[machine].append(self.m.new_optional_interval_var(start, size, end, active, label))

    def add_job(self, job):
        job_visits = []
        prev = None
        for n, op in enumerate(job["route"]):
            oid, k = op["id"], op["machine"]
            next_op = job["route"][n + 1] if n + 1 < len(job["route"]) else None
            can_unblock = k != self.buffer and (next_op is None or next_op["machine"] != self.buffer)
            # Two successive batches on the same machine cannot hand over in place.
            unblock = self.m.new_bool_var(oid + "/unblock") if can_unblock else self.no
            if self.is_batch(k) and next_op and next_op["machine"] == k:
                self.m.add(unblock == 1)
            a, z = self.time(oid + "/enter"), self.time(oid + "/arrive")
            ps, pe = self.time(oid + "/process"), self.time(oid + "/complete")
            us, ue = self.time(oid + "/unload"), self.time(oid + "/back")
            v = Visit(op, job, ps, pe, a, z, unblock, us, ue)
            previous_machine = prev.op["machine"] if prev else self.buffer
            pre_end = prev.end if prev else self.no
            direct = prev.unblock.Not() if prev else self.yes
            if previous_machine == k:
                self.m.add(a == pre_end).only_enforce_if(direct)
                self.m.add(z == pre_end).only_enforce_if(direct)
            else:
                self.m.add(a >= pre_end).only_enforce_if(direct)
                self.add_move(
                    previous_machine, k, job["id"], job["qty"], a, z, direct, "route", {"op": oid}
                )
            if prev is not None and previous_machine != self.buffer and k != self.buffer:
                self.m.add(a >= prev.unload_end).only_enforce_if(prev.unblock)
                self.add_move(
                    self.buffer, k, job["id"], job["qty"], a, z, prev.unblock, "route", {"op": oid}
                )
            self.m.add(ps >= z)
            if not self.is_batch(k):
                self.m.add(pe == ps + op["p"])
            if can_unblock:
                self.m.add(us >= pe).only_enforce_if(unblock)
                self.add_move(
                    k, self.buffer, job["id"], job["qty"], us, ue, unblock, "unblock", {"after_op": oid}
                )
            prev = v
            job_visits.append(v)

        for index, v in enumerate(job_visits):
            k, oid = v.op["machine"], v.op["id"]
            if k == self.buffer:
                continue
            following = job_visits[index + 1] if index + 1 < len(job_visits) else None
            release = self.m.new_int_var(0, self.infinity, oid + "/release")
            v.release = release
            # Consecutive discrete ops at the same machine form one continuous reservation.
            # Split that reservation at the first op's completion; adjacent pieces touch.
            if following is None:
                direct_release = self.infinity
            elif following.op["machine"] == k:
                direct_release = v.end
            else:
                direct_release = following.arrival_end
            self.m.add(release == v.unload_end).only_enforce_if(v.unblock)
            self.m.add(release == direct_release).only_enforce_if(v.unblock.Not())
            if not self.is_batch(k):
                self.reserve(k, v.arrival_start, release, oid + "/held", self.yes)
        self.visits.extend(job_visits)
        self.terminals.append(job_visits[-1].end)

    def add_batches(self):
        for k, machine in self.machines.items():
            if not self.is_batch(k):
                continue
            visits = [v for v in self.visits if v.op["machine"] == k]
            if len(visits) > 12:
                raise ValueError("tiny CP-SAT model supports at most 12 batch visits per machine")
            choices = {v.op["id"]: [] for v in visits}
            capacity = machine["capacity"]

            def balanced(q):
                return q % 2 == 0 if machine["layout"] == "cross" else q not in (1, capacity - 1)

            for count in range(1, len(visits) + 1):
                for group in combinations(visits, count):
                    if len({v.job["id"] for v in group}) != count:
                        continue
                    q = sum(v.job["qty"] for v in group)
                    pad = int(not balanced(q))
                    if q + pad > capacity or not balanced(q + pad):
                        continue
                    batch = self.add_group(k, group, pad)
                    for v in group:
                        choices[v.op["id"]].append(batch.present)
            for options in choices.values():
                self.m.add_exactly_one(options)

    def add_group(self, k, group, pad):
        bid = self.fresh("B")
        active = self.m.new_bool_var(bid + "/selected")
        ps, pe = self.time(bid + "/process"), self.time(bid + "/complete")
        self.m.add(pe == ps + max(v.op["p"] for v in group)).only_enforce_if(active)
        arrivals = [v.arrival_start for v in group]
        departures = [v.release for v in group]
        for v in group:
            self.m.add(v.start == ps).only_enforce_if(active)
            self.m.add(v.end == pe).only_enforce_if(active)
        virtual = []
        if pad:
            vid = self.fresh("V")
            virtual.append(vid)
            a, z = self.time(vid + "/supply"), self.time(vid + "/arrive")
            self.add_move("SUPPLY", k, vid, 1, a, z, active, "balance_in", {"batch": bid})
            self.m.add(z <= ps).only_enforce_if(active)
            arrivals.append(a)
            if self.rules["batch"]["virtual"]["unload"] == "trip_to_supply":
                a, z = self.time(vid + "/unload"), self.time(vid + "/retire")
                self.add_move(k, "SUPPLY", vid, 1, a, z, active, "balance_out", {"batch": bid})
                self.m.add(a >= pe).only_enforce_if(active)
                departures.append(z)
        begin = self.time(bid + "/reserved")
        finish = self.m.new_int_var(0, self.infinity, bid + "/released")
        # Unselected groups' min/max only define private unused variables.
        self.m.add_min_equality(begin, arrivals)
        self.m.add_max_equality(finish, departures)
        self.reserve(k, begin, finish, bid + "/held", active)
        record = {"id": bid, "machine": k, "ops": [v.op["id"] for v in group], "virtual": virtual}
        batch = Batch(record, ps, pe, active)
        self.batches.append(batch)
        return batch

    def witness(self, solver):
        def timed(record, start, end):
            return dict(record, start=solver.value(start), end=solver.value(end))

        batches = [timed(b.record, b.start, b.end) for b in self.batches if solver.value(b.present)]
        member = {o: b["id"] for b in batches for o in b["ops"]}
        processes = []
        for v in self.visits:
            o = v.op["id"]
            record = {"op": o}
            if o in member:
                record["batch"] = member[o]
            processes.append(timed(record, v.start, v.end))
        return {
            "schema": "fsp-bpm-lb-t/schedule@3",
            "instance": digest(self.instance),
            "rules": digest(self.rules),
            "claimed_objective": solver.value(self.objective),
            "transports": sorted(
                [timed(t.event, t.start, t.end) for t in self.moves if solver.value(t.present)],
                key=lambda t: (t["start"], t["id"]),
            ),
            "processes": processes,
            "batches": batches,
            "virtual_units": [
                {"id": v, "qty": 1, "batch": b["id"]} for b in batches for v in b["virtual"]
            ],
        }

    def solve(self, seconds=15):
        if not (0 < seconds <= 60):
            raise ValueError("tiny oracle time limit must be in (0, 60] seconds")
        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.max_time_in_seconds = seconds
        solver.parameters.absolute_gap_limit = 0
        solver.parameters.relative_gap_limit = 0
        status = solver.solve(self.m)
        feasible = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
        witness = self.witness(solver) if feasible else None
        objective = solver.value(self.objective) if feasible else None
        bound = solver.best_objective_bound if feasible else None
        if status == cp_model.OPTIMAL and objective != bound:
            raise RuntimeError("CP-SAT optimal status without closed objective interval")
        return {
            "status": solver.status_name(status),
            "objective": objective,
            "best_bound": bound,
            "schedule": witness,
            "branches": solver.num_branches,
            "conflicts": solver.num_conflicts,
            "wall_seconds": solver.wall_time,
            "model_sha256": sha256(str(self.m.proto).encode()).hexdigest(),
            "response_stats": solver.response_stats(),
        }
