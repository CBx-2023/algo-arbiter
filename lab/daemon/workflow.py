"""D3 task service. The daemon serializes authenticated calls to this projection."""
from collections import defaultdict
from contextlib import nullcontext
import json
import time
from uuid import uuid4

from lab.ledger import IntegrityError
from .artifacts import read_artifact, verify_artifact
from .budgets import BudgetReservations, STREAM as BUDGET_STREAM
from .checks import CHECKSET, evaluate
from .policy import ServiceError, authorize, card_errors, digest, events_errors, validate


SERVICE = {"kind": "service", "id": "lab-daemon", "generation": 0}
DEV_VERBS = {"dev.run", "dev.result", "dev.logs", "freeze", "report.submit"}
REVIEW = {"deliverable.read", "task.accept", "task.reject"}
WRITES = {"task.ack", "task.start", "task.block", "task.unblock", "task.done",
          "task.accept", "task.reject", "task.abandon"}
COORDS = ("task_id", "revision", "attempt")


def coords(obj):
    return tuple(obj[k] for k in COORDS)


def fields(params, required):
    if set(params) != set(required):
        missing = sorted(set(required) - params.keys())
        extra = sorted(params.keys() - set(required))
        raise ServiceError("invalid_request", f"missing fields: {missing}; extra fields: {extra}")


def encoding(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def receipt(event):
    return {**{k: event[k] for k in COORDS}, "seq": event["seq"], "state": event["to"],
            "event": digest(event)}


def projection(event):
    return {"task_id": event["task_id"], "seq": event["seq"], "event": digest(event)}


def chain_valid(events):
    if not isinstance(events, list) or not events:
        raise ServiceError("invalid_chain", "expected a nonempty event history")
    try:
        for event in events:
            validate("event", event)
    except ServiceError as exc:
        raise ServiceError("invalid_chain", str(exc)) from exc
    errors = events_errors(events)
    if errors:
        raise ServiceError("invalid_chain", errors[0])


class TaskService:
    def __init__(self, ledger, registry, gateway_state=None):
        from .turns import ModelUsage
        self.model_usage = ModelUsage(ledger, gateway_state)
        self.ledger, self.registry = ledger, registry
        self.cards = {}
        for card in ledger.records("cards"):
            validate("card", card)
            self.cards[digest(card)] = card
        self.chains = defaultdict(list)
        for event in ledger.records("task-events"):
            self.chains[event["task_id"]].append(event)
        self.requests = {}
        self.call_keys = {}
        indexes = ledger.records("task-requests")
        outbox = ledger.records("task-outbox")
        by_hash = {}
        for chain in self.chains.values():
            chain_valid(chain)
            for e in chain:
                c = self.cards.get(e["card"])
                if (not c or (c["task_id"], c["revision"]) != (e["task_id"], e["revision"])
                        or c["attempt"] > e["attempt"]):
                    raise IntegrityError("task event does not reference its issued card")
                by_hash[digest(e)] = e
        if (len(outbox) != len(by_hash) or len(indexes) != len(by_hash)
                or {r["event"] for r in outbox} != set(by_hash)
                or {r["receipt"]["event"] for r in indexes} != set(by_hash)):
            raise IntegrityError("task events, request index and outbox disagree")
        for row in outbox:
            if row != projection(by_hash[row["event"]]):
                raise IntegrityError("task outbox differs from its event")
        for idx in indexes:
            e = by_hash[idx["receipt"]["event"]]
            if (idx["receipt"] != receipt(e) or idx["params"] != e["params"]
                    or idx["key"] != [*coords(e), e["actor"]["id"], e["request_key"]]):
                raise IntegrityError("task request index differs from its event")
            self.index_request(idx)
        # The stream is append-only: older receipts remain replayable while
        # task.done selects the last draft in this task segment.
        self.deliveries = {}
        for record in ledger.records("task-deliveries"):
            self.verify_delivery(record)
            self.deliveries[coords(record)] = record
        self.decisions = {coords(r["review"]): r for r in ledger.records("task-decisions")}
        for e in by_hash.values():
            if e["to"] == "delivered":
                segment = coords(e)
                record = self.deliveries.get(segment) or self.decisions.get(segment)
                if not record or digest(record) != e["evidence"]:
                    raise IntegrityError("delivered event lacks its segment's receipt")
        for decision in self.decisions.values():
            target = decision["target"]
            delivery = self.deliveries.get(coords(target))
            review = self.cards.get(decision["review_card"])
            if (not delivery or digest(delivery) != target["receipt"]
                    or delivery["checks"] != decision["checks"] or not review
                    or review.get("target") != target or review["seat_id"] != decision["actor"]["id"]):
                raise IntegrityError("decision disagrees with its review or delivery")
            if not any(e["to"] == decision["state"] and e["evidence"] == digest(decision)
                       and e["actor"] == decision["actor"] and coords(e) == coords(target)
                       for e in self.chains[target["task_id"]]):
                raise IntegrityError("decision lacks its target event")

        from .development import Development
        self.development = Development(self)
        self.reservations = BudgetReservations(self)

    def verify_delivery(self, record):
        card = self.cards.get(record["card"])
        if (not card or card["task_id"] != record["task_id"] or card["revision"] != record["revision"]
                or card["seat_id"] != record["deliverer_seat"] or card["deliverable"] != record["kind"]):
            raise IntegrityError("delivery disagrees with its issued card")
        verify_artifact(self.ledger, record, json.loads(self.ledger.get(record["artifact"])))
        checks = json.loads(self.ledger.get(record["checks"]))
        if "machine_checks" in record:
            if (checks.get("schema") != CHECKSET or checks["summary"] != record["machine_checks"]
                    or (record["kind"] == "freeze_receipt" and checks["bundle"] != record["artifact"])):
                raise IntegrityError("delivery and machine-check assessment disagree")

    def index_request(self, idx):
        key = tuple(idx["key"])
        if key in self.requests:
            raise IntegrityError("duplicate event key in task ledger")
        self.requests[key] = idx
        # Old rows used the event key for caller retries as well. New rows carry
        # a separate caller key, or null for daemon-generated housekeeping.
        caller_key = idx.get("caller_request_key", key[-1])
        if idx["caller"] in (None, SERVICE["id"]):
            if idx.get("caller_request_key") is not None:
                raise IntegrityError("internal event claims a caller request")
            return
        if not isinstance(caller_key, str) or not 1 <= len(caller_key) <= 128:
            raise IntegrityError("invalid caller request key")
        scoped = (*key[:3], idx["caller"], caller_key)
        if scoped in self.call_keys:
            raise IntegrityError("duplicate caller request in task ledger")
        self.call_keys[scoped] = idx

    def head(self, task_id):
        if not isinstance(task_id, str) or not self.chains.get(task_id):
            raise ServiceError("denied", "task unavailable")
        return self.chains[task_id][-1]

    def current_card(self, head):
        # A same-content reissue preserves the immutable revision digest. Its
        # effective attempt comes from the current segment of the event chain.
        return dict(self.cards[head["card"]], attempt=head["attempt"])

    def closed(self, head):
        return coords(head) in self.decisions or head["to"] in ("accepted", "rejected", "abandoned")

    def check_issuer(self, seat, card):
        # The recipient's grant controls work on its own card. Cancellation is
        # an issuer action on the PI's own issuance, including a stale review.
        if not authorize(seat, "task.abandon", card).startswith("allow"):
            raise ServiceError("denied", "task unavailable to this issuer")

    def show(self, head, seat):
        card = self.current_card(head)
        decision = self.decisions.get(coords(head))
        chain = self.chains[card["task_id"]]
        # A reassignment does not disclose the previous owner's reasons or card.
        offset = len(chain)
        while offset and self.cards[chain[offset - 1]["card"]]["seat_id"] == card["seat_id"]:
            offset -= 1
        own_keys = {}
        for event in chain[offset:]:
            index = self.requests[(*coords(event), event["actor"]["id"], event["request_key"])]
            if index["caller"] == seat["seat_id"]:
                own_keys[str(event["seq"])] = index.get("caller_request_key", event["request_key"])
        return {**receipt(head), "card": card, "events": chain[offset:],
                **self.development.budget_view(card, seat),
                "previous_event": digest(chain[offset - 1]) if offset else None,
                "caller_keys": own_keys, "closed": self.closed(head),
                "decision": digest(decision) if decision else None}

    def progress_context(self, seat, task_id):
        """A fresh projection beside a receipt, under the same dispatch lock."""
        if (not isinstance(task_id, str) or not self.chains.get(task_id)
                or not authorize(seat, "task.show").startswith("allow")):
            return None
        head = self.head(task_id)
        card = self.current_card(head)
        if card["seat_id"] != seat["seat_id"] or card["role"] != seat["role"]:
            return None
        segment = coords(card)
        state = head["to"]
        jobs = [rid for rid, job in self.development.jobs.items() if coords(job) == segment]
        actions = ["dev.result", "dev.logs"] if jobs else []
        target = None
        if (card["deadline_utc_ms"] > time.time_ns() // 1_000_000
                and not self.development.frozen(seat["seat_id"]) and segment not in self.decisions):
            if state == "issued":
                actions.append("task.ack")
            elif state == "blocked":
                actions.append("task.unblock")
            elif state in ("acknowledged", "in_progress"):
                if state == "acknowledged":
                    actions.append("task.start")
                actions.extend(["input.list", "input.path"])
                if card["deliverable"] == "acceptance_decision":
                    target_head = self.head(card["target"]["task_id"]) if self.chains.get(card["target"]["task_id"]) else None
                    if target_head and target_head["to"] == "delivered":
                        record = self.deliveries[coords(target_head)]
                        target = {**{k: target_head[k] for k in COORDS}, "receipt": digest(record),
                                  "deliverer_seat": record["deliverer_seat"]}
                        actions.extend(["deliverable.read", "task.accept", "task.reject"])
                else:
                    if all(self.development.available(card, seat, m) >= 1 for m in ("dev_runs", "cpu_seconds", "wall_seconds")):
                        actions.append("dev.run")
                    if card["deliverable"] == "freeze_receipt" and all(rid in self.development.outcomes for rid in jobs):
                        actions.append("freeze")
                    if card["deliverable"] == "report":
                        actions.append("report.submit")
                    if segment in self.deliveries and state == "in_progress":
                        actions.append("task.done")
        return {"current": {**{k: head[k] for k in COORDS}, "state": state, "seq": head["seq"]},
                "available_actions": [v for v in actions if authorize(seat, v, card, target).startswith("allow")]}

    def admin(self, verb, params):
        if verb == "adapter.turn.admit":
            return self.model_usage.admit_local(self, params)
        if verb == "card.issue":
            fields(params, ("card",))
            return self.issue(params["card"])
        if verb == "delivery.record":
            fields(params, (*COORDS, "artifact", "checks"))
            return self.record_delivery(params)
        if verb == "events.validate":
            fields(params, ("events",))
            chain_valid(params["events"])
            return {"valid": True, "count": len(params["events"])}
        raise ServiceError("not_implemented", "unknown administration operation")

    def plan(self, card, card_hash, state, actor, caller, key, params_hash,
             evidence=None, reason=None, after=None):
        chain = self.chains.get(card["task_id"], [])
        if after is not None:
            # Validate an additional event of the same yet-to-commit batch.
            chain = [*chain, after]
        last = chain[-1] if chain else None
        # task-event@1 has one string key. Reserve @service for generated events
        # and @caller for encoded keys. Preserve ordinary seat event keys for
        # existing readers. A pre-upgrade event could contain any string.
        seq = len(chain) + 1
        if caller == SERVICE["id"]:
            caller = None
        if caller is None or actor["kind"] == "service":
            event_key = f"@service/{seq}"
        elif key.startswith("@"):
            event_key = "@caller/" + digest([caller, key])[7:]
        else:
            event_key = key
        suffix = 0
        while (*coords(card), actor["id"], event_key) in self.requests:
            suffix += 1
            event_key = f"@service/{seq}/{suffix}"
        event = {"schema": "lab/task-event@1", **dict(zip(COORDS, coords(card))),
                 "seq": seq, "from": last["to"] if last else None, "to": state,
                 "actor": actor, "card": card_hash, "request_key": event_key, "params": params_hash,
                 "service_ms": time.time_ns() // 1_000_000, "evidence": evidence}
        if state == "blocked":
            event["resume_to"] = event["from"]
        if reason is not None:
            event["reason"] = reason
        validate("event", event)
        errors = events_errors([*chain, event])
        if errors:
            raise ServiceError("invalid_transition", errors[0])
        index = {"key": [*coords(event), actor["id"], event_key], "caller": caller,
                 "caller_request_key": key if caller is not None else None,
                 "params": params_hash, "receipt": receipt(event)}
        return event, index

    def publish(self, changes, extra=()):
        items = list(extra)
        allocations = self.reservations.transitions(changes, items)
        for event, index in changes:
            seq_key = f"{event['task_id']}/{event['seq']}"
            items.extend((("task-events", event, seq_key),
                          ("task-requests", index, digest(index["key"])),
                          ("task-outbox", projection(event), seq_key)))
        for row in allocations:
            items.append((BUDGET_STREAM, row, digest([row["event"], row["action"]])))
        with self.model_usage.locked_usage() if allocations else nullcontext({}) as usage:
            self.reservations.check(allocations, usage)
            if "conflict" in self.ledger.append_batch(items):
                raise ServiceError("conflict", "a concurrent or conflicting task record exists")
        for event, index in changes:
            self.chains[event["task_id"]].append(event)
            self.index_request(index)

    def issue(self, card):
        validate("card", card)
        errors = card_errors(card, self.registry.seats)
        if errors:
            raise ServiceError("invalid_card", errors[0])
        issuer = self.registry.seats.get(card["issued_by"])
        if not issuer or issuer["role"] != "pi":
            raise ServiceError("denied", "issuance requires a registered PI attribution")
        task_id = card["task_id"]
        chain = self.chains.get(task_id, [])
        card_hash = digest(card)
        if chain:
            old = self.current_card(chain[-1])
            if old == card:
                return receipt(next(e for e in reversed(chain) if e["to"] == "issued"
                                    and e["actor"]["kind"] == "service"))
            if coords(old) in self.decisions:
                raise ServiceError("closed", "review already decided")
            if card["attempt"] != old["attempt"] + 1:
                raise ServiceError("stale", "reissue must increment attempt")
            if card["revision"] == old["revision"]:
                if dict(card, attempt=old["attempt"]) != old:
                    raise ServiceError("invalid_card", "changed content needs a new revision")
                card_hash = chain[-1]["card"]
            elif card["revision"] != old["revision"] + 1:
                raise ServiceError("invalid_card", "revised card must increment revision")
        elif card["attempt"] != 1 or card["revision"] != 1:
            raise ServiceError("invalid_card", "a new task begins at revision and attempt one")
        key = f"issue/{card['revision']}/{card['attempt']}"
        change = self.plan(card, card_hash, "issued", SERVICE, SERVICE["id"], key, digest(card))
        extras = [] if card_hash in self.cards else [("cards", card, card_hash)]
        self.publish([change], extras)
        if extras:
            self.cards[card_hash] = card
        return receipt(change[0])

    def record_delivery(self, params):
        head = self.head(params["task_id"])
        self.match_segment(head, params)
        card = self.current_card(head)
        if card["deliverable"] == "acceptance_decision":
            raise ServiceError("denied", "acceptance evidence is generated by the decision")
        if head["to"] != "in_progress":
            raise ServiceError("invalid_transition", "delivery requires work in progress")
        record = self.prepare_delivery(card, head, params)
        if self.deliveries.get(coords(head)) != record:
            # The trusted fixture endpoint has no caller-supplied request key.
            # A retry of the current draft returns the existing receipt.
            self.publish([], [self.delivery_item(record, ("operator", uuid4().hex))])
            self.deliveries[coords(head)] = record
        return dict(record, receipt=digest(record))

    @staticmethod
    def delivery_item(record, key):
        return "task-deliveries", record, digest(["delivery", *key])

    def prepare_delivery(self, card, head, params):
        record = {**dict(zip(COORDS, coords(head))), "deliverer_seat": card["seat_id"],
                  "kind": card["deliverable"], "card": head["card"],
                  "artifact": digest(params["artifact"]), "checks": digest(params["checks"])}
        self.ledger.put(encoding(params["artifact"]))
        self.ledger.put(encoding(params["checks"]))
        return record

    @staticmethod
    def match_segment(head, params):
        if (type(params.get("revision")) is not int or type(params.get("attempt")) is not int
                or (params["revision"], params["attempt"]) != (head["revision"], head["attempt"])):
            raise ServiceError("stale", "current card revision and attempt required")

    def hard_exhaustion(self, head, meter):
        if head["to"] not in ("issued", "acknowledged", "in_progress", "blocked"):
            return
        card = self.current_card(head)
        change = self.plan(card, head["card"], "budget_exhausted", SERVICE, None, None,
                           digest([*coords(head), meter]), reason=meter)
        self.publish([change])

    def ensure_unexpired(self, card):
        if card["deadline_utc_ms"] <= time.time_ns() // 1_000_000:
            self.hard_exhaustion(self.head(card["task_id"]), "deadline_utc_ms")
            raise ServiceError("expired", "card has expired")

    def model_boundary(self, head, seat):
        card = self.current_card(head)
        if head["to"] not in ("issued", "acknowledged", "in_progress", "blocked"):
            return
        self.ensure_unexpired(card)
        with self.model_usage.locked_usage() as usage:
            reason = self.model_usage.exhausted(usage, card, seat)
            if reason:
                self.hard_exhaustion(head, reason)


    def review_start(self, card, head, actor, params_hash):
        return self.plan(card, head["card"], "in_progress", actor, None, None, params_hash)

    def call(self, seat, verb, params):
        # Check the role and seat first, including for verbs deferred to M1-9b.
        first = authorize(seat, verb)
        if first.startswith("deny: verb outside role/seat"):
            raise ServiceError("denied", first)
        if verb == "task.list":
            fields(params, ())
            tasks = [dict(receipt(chain[-1]), closed=self.closed(chain[-1])) for chain in self.chains.values()
                     if self.current_card(chain[-1])["seat_id"] == seat["seat_id"]]
            return {"tasks": tasks}
        if verb == "task.show":
            if params.get("view") == "issuer":
                fields(params, ("task_id", "view"))
                head = self.head(params["task_id"])
                self.check_issuer(seat, self.current_card(head))
                return dict(receipt(head), closed=self.closed(head))
            boundary = params.get("view") == "turn_boundary"
            fields(params, ("task_id", "view") if boundary else ("task_id",))
            head = self.head(params["task_id"])
            if self.current_card(head)["seat_id"] != seat["seat_id"]:
                raise ServiceError("denied", "task unavailable")
            if boundary:
                self.model_boundary(head, seat)
                head = self.head(head["task_id"])
            return self.show(head, seat)
        if verb == "task.abandon":
            head = self.head(params.get("task_id"))
            self.check_issuer(seat, self.current_card(head))
            self.match_segment(head, params)
            return self.write(seat, verb, params, head, None, None)
        if first.startswith("allow"):  # other seat-scoped verbs
            raise ServiceError("not_implemented", "seat operation not implemented in M1-9a")
        head = self.head(params.get("task_id"))
        card = self.current_card(head)
        target_head, delivery, target = None, None, None
        if verb in REVIEW and "target" in card:
            target_head = self.head(card["target"]["task_id"])
            delivery = self.deliveries.get(coords(target_head))
            if delivery and target_head["to"] in ("delivered", "accepted", "rejected"):
                target = {**dict(zip(COORDS, coords(target_head))),
                          "receipt": digest(delivery), "deliverer_seat": delivery["deliverer_seat"]}
        answer = authorize(seat, verb, card, target)
        if not answer.startswith("allow"):
            raise ServiceError("denied", answer)
        self.match_segment(head, params)
        if verb in DEV_VERBS:
            return self.development.call(seat, verb, params, head, card)
        if verb in WRITES:
            return self.write(seat, verb, params, head, target_head, delivery)
        self.ensure_unexpired(card)
        self.development.ensure_thawed(seat["seat_id"])
        if coords(head) in self.decisions or head["to"] in ("accepted", "rejected", "abandoned", "budget_exhausted"):
            raise ServiceError("closed", "task segment is closed")
        if verb == "input.list":
            fields(params, COORDS)
            from .catalogs import visible_catalogs
            return {"inputs": card["inputs"], "catalogs": visible_catalogs(card["inputs"])}
        if verb == "input.path":
            fields(params, (*COORDS, "kind", "digest"))
            entry = {"kind": params["kind"], "digest": params["digest"]}
            if entry not in card["inputs"]:
                raise ServiceError("denied", "input not bound to this card")
            return {"path": "/inputs/{kind}/{digest}".format(**entry)}
        if verb == "deliverable.read":
            fields(params, COORDS)
            if target_head["to"] != "delivered" or head["to"] not in ("acknowledged", "in_progress"):
                raise ServiceError("invalid_transition", "acknowledge the open review before reading a delivery")
            artifact = json.loads(self.ledger.get(delivery["artifact"]))
            result = {**delivery, "receipt": digest(delivery), "target_seq": target_head["seq"],
                      "artifact_content": artifact, **read_artifact(self.ledger, delivery, artifact),
                      "checks_content": json.loads(self.ledger.get(delivery["checks"]))}
            if head["to"] == "acknowledged":
                actor = {"kind": "seat", "id": seat["seat_id"], "generation": seat["generation"]}
                self.publish([self.review_start(card, head, actor, digest({"verb": verb, "params": params}))])
            return result
        raise ServiceError("not_implemented", "authorized operation is deferred to a later batch")

    def write(self, seat, verb, params, card_head, target_head, delivery):
        required = [*COORDS, "request_key", "expected_seq"]
        if verb in ("task.block", "task.reject", "task.abandon"):
            required.append("reason")
        if verb in ("task.accept", "task.reject"):
            required.append("checks")
        fields(params, required)
        key, seq = params["request_key"], params["expected_seq"]
        if not isinstance(key, str) or not 1 <= len(key) <= 128 or type(seq) is not int:
            raise ServiceError("invalid_request", "request_key and integer expected_seq required")
        reason = params.get("reason")
        if "reason" in params and (not isinstance(reason, str) or not reason.strip() or len(reason) > 300):
            raise ServiceError("invalid_request", "nonempty reason of at most 300 characters required")
        head = target_head if target_head is not None else card_head
        caller = seat["seat_id"]
        params_hash = digest({"verb": verb, "params": params})
        scoped_key = (*coords(head), caller, key)
        if scoped_key in self.development.requests:
            raise ServiceError("conflict", "request key already used by a development operation")
        previous = self.call_keys.get(scoped_key)
        if previous:
            if previous["params"] != params_hash:
                raise ServiceError("conflict", "request key already bound to other parameters")
            return previous["receipt"]
        if verb != "task.abandon":
            self.ensure_unexpired(self.current_card(card_head))
        self.development.ensure_thawed(caller)
        if seq != head["seq"]:
            raise ServiceError("stale", "expected sequence no longer current")
        if coords(card_head) in self.decisions or card_head["to"] in ("accepted", "rejected", "abandoned", "budget_exhausted"):
            raise ServiceError("closed", "task segment is closed")
        before = head["to"]
        actor = {"kind": "seat", "id": caller, "generation": seat["generation"]}
        extras, changes = [], []
        evidence, decision = None, None
        if verb == "task.abandon":
            state = "abandoned"
        elif verb == "task.done":
            record = self.deliveries.get(coords(head))
            if record is None:
                raise ServiceError("missing_delivery", "no trusted receipt for this task segment")
            self.verify_delivery(record)
            state, actor, evidence = "delivered", SERVICE, digest(record)
        elif verb in ("task.accept", "task.reject"):
            if before != "delivered" or card_head["to"] not in ("acknowledged", "in_progress"):
                raise ServiceError("invalid_transition", "decision requires an acknowledged review and delivered target")
            if params["checks"] != delivery["checks"]:
                raise ServiceError("denied", "decision must reference the frozen check results")
            self.verify_delivery(delivery)
            state = "accepted" if verb == "task.accept" else "rejected"
            decision = {"review": {k: card_head[k] for k in COORDS},
                        "review_card": card_head["card"], "target": self.current_card(card_head)["target"],
                        "actor": actor, "state": state, "checks": delivery["checks"], "reason": reason}
            review = self.current_card(card_head)
            decision["target_check_status"] = delivery.get("machine_checks", "legacy_or_operator_supplied")
            decision["decision_checks"] = evaluate(review["acceptance"]["machine_checks"], "review",
                                                   reviewer=actor["id"], deliverer=delivery["deliverer_seat"])
            evidence = digest(decision)
            extras.append(("task-decisions", decision, digest(list(coords(card_head)))))
            start_event = None
            if card_head["to"] == "acknowledged":
                start = self.review_start(review, card_head, actor, params_hash)
                changes.append(start)
                start_event = start[0]
            changes.append(self.plan(review, card_head["card"], "delivered", SERVICE, SERVICE["id"],
                                     "decision/" + evidence[7:], params_hash, evidence, after=start_event))
        elif verb == "task.unblock":
            if before != "blocked":
                raise ServiceError("invalid_transition", "only a blocked task can resume")
            state = head["resume_to"]
        else:
            state = {"task.ack": "acknowledged", "task.start": "in_progress", "task.block": "blocked"}[verb]
            expected = {"task.ack": ("issued",), "task.start": ("acknowledged",),
                        "task.block": ("issued", "acknowledged", "in_progress")}
            if before not in expected[verb]:
                raise ServiceError("invalid_transition", "verb does not apply to current state")
        change = self.plan(self.current_card(head), head["card"], state, actor, caller, key,
                           params_hash, evidence, reason)
        changes.append(change)
        self.publish(changes, extras)
        if decision:
            self.decisions[coords(card_head)] = decision
        return receipt(change[0])
