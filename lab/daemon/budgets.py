"""Seat capacity pledged to immutable card segments; amounts are in D3 budget units."""
from collections import defaultdict
import math

from lab.ledger import IntegrityError
from .policy import ServiceError, digest

METERS = ("dev_runs", "cpu_seconds", "wall_seconds", "max_turns", "tokens")
TERMINAL = {"abandoned", "accepted", "rejected"}
STREAM = "card-budget-reservations"


def segment(record):
    return record["task_id"], record["revision"], record["attempt"]


def valid_amount(value):
    return (type(value) is int or (type(value) is float and math.isfinite(value))) and value >= 0


def limits(budget):
    return {**{key: budget[key] for key in METERS if key != "tokens"}, "tokens": budget["tokens"]["limit"]}


def reservation(card):
    """D3 v0.5.1 §6: reserve runnable resources and both planned model dimensions."""
    amount = limits(card["budget"])
    if "dev.run" not in card["allowed_verbs"]:
        for meter in ("dev_runs", "cpu_seconds", "wall_seconds"):
            amount[meter] = 0
    return amount


def held_limits(card, old_policy):
    if not old_policy:
        return reservation(card)
    # Preserve existing unversioned F10 journal entries through their release.
    amount = limits(card["budget"])
    if card["budget"]["tokens"]["enforcement"] == "advisory":
        amount["tokens"] = 0
    return amount


def transition(event, previous, card_for, legacy):
    """Return the releases and reservations that belong to this exact task event."""
    new_segment = event["to"] == "issued" and (previous is None or event["attempt"] != previous["attempt"])
    records = []
    if new_segment and previous is not None:
        records.append(("release", previous))
    if new_segment:
        records.append(("reserve", event))
    elif event["to"] in TERMINAL or (event["to"] == "delivered" and
                                      card_for(event["card"])["deliverable"] == "acceptance_decision"):
        records.append(("release", event))
    result = []
    for action, owner in records:
        card = card_for(owner["card"])
        old_policy = segment(owner) in legacy
        result.append({**({} if old_policy else {"policy": "d3-v0.5.1"}),
                       "action": action, "seat_id": card["seat_id"], "task_id": owner["task_id"],
                       "revision": owner["revision"], "attempt": owner["attempt"], "card": owner["card"],
                       "limit": held_limits(card, old_policy), "seq": event["seq"], "event": digest(event)})
    return result


class BudgetReservations:
    def __init__(self, tasks):
        self.tasks = tasks
        actual = []
        for persisted in tasks.ledger.records(STREAM):
            row = persisted.copy()
            if row["action"] == "release":
                snapshot = row.pop("settlement")
                for meter, cap in row["limit"].items():
                    used = snapshot["charged"][meter]
                    pending = snapshot["retained_pending"][meter]
                    released = snapshot["released_unused"][meter]
                    if (not all(valid_amount(v) for v in (used, pending, released))
                            or released != max(0, cap - used - pending)):
                        raise IntegrityError("inconsistent released card budget")
            actual.append(row)
        # Pre-reservation ledgers need no rewrite. Their outstanding promises are
        # reconstructed from the same issued cards and current task-chain heads.
        first_seq = {}
        for row in actual:
            tid = row["task_id"]
            first_seq[tid] = min(first_seq.get(tid, row["seq"]), row["seq"])
        self.legacy = {segment(row) for row in actual if "policy" not in row}
        expected = []
        for tid, seq in first_seq.items():
            previous = None
            for event in tasks.chains.get(tid, []):
                if event["seq"] >= seq:
                    expected.extend(transition(event, previous, tasks.cards.__getitem__, self.legacy))
                previous = event
        if sorted(map(digest, expected)) != sorted(map(digest, actual)):
            raise IntegrityError("card budget reservations disagree with task events")

    def transitions(self, changes, additions):
        cards = {key: value for stream, value, key in additions if stream == "cards"}
        previous = {}
        def card_for(key):
            return cards[key] if key in cards else self.tasks.cards[key]
        rows = []
        for event, _ in changes:
            tid = event["task_id"]
            prior = previous.get(tid)
            if prior is None:
                history = self.tasks.chains.get(tid)
                prior = history[-1] if history else None
            rows.extend(transition(event, prior, card_for, self.legacy))
            previous[tid] = event
        return rows

    def open_segments(self):
        active = {}
        for chain in self.tasks.chains.values():
            head = chain[-1]
            if head["to"] in TERMINAL or segment(head) in self.tasks.decisions:
                continue
            card = self.tasks.cards[head["card"]]
            active[(card["seat_id"], *segment(head))] = held_limits(card, segment(head) in self.legacy)
        return active

    def usage(self, model_usage):
        """Separate actual charges from the bounds held for outstanding/uncertain execution."""
        charged = defaultdict(lambda: defaultdict(int))
        pending = defaultdict(lambda: defaultdict(int))
        for key, used in model_usage.items():
            charged[key]["max_turns"] = used["max_turns"]
            pending[key]["tokens"] = used.get("tokens_pending", 0)
            charged[key]["tokens"] = used["tokens"] - pending[key]["tokens"]
        external = set()
        if not self.tasks.model_usage.gateway_bound:
            # A missing D-010 meter cannot establish that a model-capable seat
            # spent nothing. Keep the unknown portion until reconciliation.
            external = {seat["seat_id"] for seat in self.tasks.ledger.records("seats")
                        if seat["side"] == "container" and seat["model"] == "deepseek-flash"
                        and seat["budget"]["tokens"]["enforcement"] == "hard"}
        for chain in self.tasks.chains.values():
            for event in chain:
                if event["to"] != "issued" or event["actor"]["kind"] != "service":
                    continue
                card = self.tasks.cards[event["card"]]
                key = (card["seat_id"], *segment(event))
                token_mode = card["budget"]["tokens"]["enforcement"]
                allowance = held_limits(card, segment(event) in self.legacy)
                uncertain = ()
                if card["seat_id"] in external and token_mode == "hard":
                    uncertain = ("tokens", "max_turns")
                elif token_mode == "advisory" and charged.get(key, {}).get("max_turns", 0):
                    # Host-admitted turns do not attest to their actual provider
                    # token counts. This retains the advisory allocation only.
                    uncertain = ("tokens",)
                for meter in uncertain:
                    pending[key][meter] = max(pending[key][meter], allowance[meter] - charged[key][meter])
        dev = self.tasks.development
        for rid, job in dev.jobs.items():
            key = (job["seat_id"], *segment(job))
            result = dev.outcomes.get(rid)
            if result is None:
                pending[key]["dev_runs"] += 1
                for meter in ("cpu_seconds", "wall_seconds"):
                    pending[key][meter] += job[meter]
            else:
                charged[key]["dev_runs"] += result.get("charged_dev_runs", 1)
                for meter in ("cpu_seconds", "wall_seconds"):
                    measured = (result.get("usage") or {}).get(meter)
                    target = charged if valid_amount(measured) else pending
                    target[key][meter] += result["charged"][meter]
        return charged, pending

    @staticmethod
    def _check_capacity(seat, held, charged, pending):
        capacity = limits(seat["budget"])
        keys = sorted(key for key in held.keys() | charged.keys() | pending.keys() if key[0] == seat["seat_id"])
        for meter in METERS:
            # A known overrun of a held card still counts. A returned allocation
            # frees only its unused room; a previous segment may still have a job.
            pledged = sum(max(held.get(k, {}).get(meter, 0),
                              charged[k][meter] + pending[k][meter]) for k in keys)
            if pledged > capacity[meter]:
                raise ServiceError("insufficient_budget", f"seat {seat['seat_id']} lacks unreserved {meter}")

    def check_capacity(self, seat, model_usage):
        self._check_capacity(seat, self.open_segments(), *self.usage(model_usage))

    def check(self, rows, model_usage):
        if not rows:
            return
        held = self.open_segments()
        charged, pending = self.usage(model_usage)
        seats = set()
        for row in rows:
            key = (row["seat_id"], *segment(row))
            if row["action"] == "release":
                row["settlement"] = {
                    "charged": {m: charged[key][m] for m in METERS},
                    "retained_pending": {m: pending[key][m] for m in METERS},
                    "released_unused": {m: max(0, row["limit"][m] - charged[key][m] - pending[key][m]) for m in METERS},
                }
                held.pop(key, None)
            else:
                held[key] = row["limit"]
                seats.add(row["seat_id"])
        for sid in seats:
            self._check_capacity(self.tasks.registry.seats[sid], held, charged, pending)
