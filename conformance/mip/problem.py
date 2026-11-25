"""Physical input data, serial starting point, and indexing of candidate starts."""

from collections import defaultdict
from itertools import chain

MAX_TICK = 2**31 - 1


def balance(machine, real):
    capacity = machine["capacity"]

    def fits(n):
        allowed = n % 2 == 0 if machine["layout"] == "cross" else n not in (1, capacity - 1)
        return allowed and n <= capacity

    if fits(real):
        return 0
    if fits(real + 1):
        return 1
    return None


class Problem:
    def __init__(self, instance, rules):
        self.instance = instance
        self.rules = rules
        self.jobs = instance["jobs"]
        self.machines = {m["id"]: m for m in instance["machines"]}
        self.buffer = next(m for m, data in self.machines.items() if data["kind"] == "buffer")
        self.by_machine = defaultdict(list)
        self.owner = {}
        self.ops = {}
        self.qty = {}
        for job in self.jobs:
            self.qty[job["id"]] = job["qty"]
            for op in job["route"]:
                i = op["id"]
                self.ops[i] = op
                self.by_machine[op["machine"]].append(i)
                self.owner[i] = job["id"]
        self.batch = {m for m, data in self.machines.items() if data["kind"] == "batch"}
        self.unload = rules["batch"]["virtual"]["unload"] == "trip_to_supply"
        self.positions = {m: i for i, m in enumerate(instance["transport"]["order"])}
        self.matrix = instance["transport"]["matrix"]
        self.names = set(chain(self.machines, self.qty, self.ops, ["SUPPLY", instance["robot"]["id"]]))

    def travel(self, source, dest, qty):
        batch_leg = source in self.batch or dest in self.batch
        factor = qty if batch_leg and self.rules["transport_time"] == "per_unit_at_batch" else 1
        return factor * self.matrix[self.positions[source]][self.positions[dest]]

    def horizons(self):
        # Compress any feasible schedule by deleting intervals with neither a trip
        # nor a process. Sum of busy times bounds the compressed final event.
        total = tail = 0
        for j in self.jobs:
            prev = self.buffer
            for op in j["route"]:
                m = op["machine"]
                total += op["p"] + max(self.travel(prev, m, j["qty"]),
                                        self.travel(self.buffer, m, j["qty"]))
                total += self.travel(m, self.buffer, j["qty"])
                if m in self.batch:
                    total += self.travel(self.buffer, m, 1)
                    if self.unload:
                        total += self.travel(m, self.buffer, 1)
                        tail += self.travel(m, self.buffer, 1)
                prev = m
            tail += self.travel(prev, self.buffer, j["qty"])
        return min(total, MAX_TICK), tail

    def serial(self):
        """Process jobs singly, evacuating machines before starting another job."""
        p, t, b = [], [], []
        tick = 0
        for j in self.jobs:
            prev = self.buffer
            for k, op in enumerate(j["route"]):
                m, i = op["machine"], op["id"]
                if m == prev and m in self.batch:
                    d = self.travel(m, self.buffer, j["qty"])
                    t.append(dict(purpose="unblock", after_op=j["route"][k-1]["id"],
                                  start=tick, end=tick+d))
                    tick += d
                    prev = self.buffer
                if m != prev:
                    d = self.travel(prev, m, j["qty"])
                    t.append(dict(purpose="route", op=i, start=tick, end=tick+d))
                    tick += d
                if m in self.batch:
                    need = balance(self.machines[m], j["qty"])
                    if need is None:
                        return None
                    bid = f"seed{len(b)}"
                    if need:
                        d = self.travel(self.buffer, m, 1)
                        t.append(dict(purpose="balance_in", batch=bid, start=tick, end=tick+d))
                        tick += d
                    b.append(dict(id=bid, machine=m, ops=[i], start=tick, end=tick+op["p"]))
                p.append(dict(op=i, start=tick, end=tick+op["p"]))
                tick += op["p"]
                if m in self.batch and need and self.unload:
                    d = self.travel(m, self.buffer, 1)
                    t.append(dict(purpose="balance_out", batch=bid, start=tick, end=tick+d))
                    tick += d
                prev = m
            if prev != self.buffer and j is not self.jobs[-1]:
                d = self.travel(prev, self.buffer, j["qty"])
                t.append(dict(purpose="unblock", after_op=i, start=tick, end=tick+d))
                tick += d
        return dict(processes=p, transports=t, batches=b)


class Start:
    """Index physical times only. A supplied candidate is never trusted as a bound."""
    def __init__(self, schedule):
        self.process = {p["op"]: p for p in schedule["processes"]}
        self.trips = {}
        for t in schedule["transports"]:
            key = {"route": "op", "unblock": "after_op",
                   "balance_in": "batch", "balance_out": "batch"}[t["purpose"]]
            self.trips[t["purpose"], t[key]] = t
        self.slots = defaultdict(list)
        for b in sorted(schedule["batches"], key=lambda b: b["start"]):
            self.slots[b["machine"]].append(b)
        self.last = max((x["end"] for x in chain(self.process.values(), self.trips.values())), default=0)
