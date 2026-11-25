"""Issuer cancellation and separate, backwards-compatible event/caller key domains."""
from concurrent.futures import ThreadPoolExecutor
import time

from lab.daemon.policy import digest
from lab.daemon.tests.test_socket import SocketFixture, example
from lab.daemon.workflow import COORDS, SERVICE, encoding, projection, receipt
from lab.ledger import Ledger


class LifecycleTest(SocketFixture):
    def setUp(self):
        super().setUp()
        self.bootstrap()

    def abandon(self, card, **updates):
        args = dict(self.address(card), expected_seq=1, request_key="cancel", reason="target was superseded")
        args.update(updates)
        return self.invoke("seat-pi-1", "task.abandon", **args)

    def test_issuer_can_close_a_superseded_review_and_replay_after_restart(self):
        self.register("seat-pi-1", seat_id="other-pi", approval="OtherPI")
        work = self.work()
        self.issue(work)
        delivered = self.deliver(work)
        review = self.review(work, delivered["receipt"])
        self.issue(dict(work, revision=2, attempt=2, goal="Revised target"))
        args = dict(self.address(review), expected_seq=1, request_key="cancel", reason="obsolete review")
        self.denied(self.invoke("seat-aud-1", "task.abandon", **args))
        self.denied(self.invoke("other-pi", "task.abandon", **args))
        self.denied(self.invoke("other-pi", "task.show", task_id=review["task_id"], view="issuer"))
        self.denied(self.invoke("seat-pi-1", "task.show", task_id=review["task_id"]))
        preview = self.success(self.invoke("seat-pi-1", "task.show", task_id=review["task_id"], view="issuer"))
        self.assertEqual(set(preview), {"task_id", "revision", "attempt", "seq", "state", "closed", "event"})
        self.denied(self.abandon(review, reason=" "))
        self.denied(self.abandon(review, expected_seq=preview["seq"] + 1))
        self.denied(self.abandon(review, attempt=2))
        received = self.success(self.abandon(review, expected_seq=preview["seq"]))
        self.assertEqual(received["state"], "abandoned")
        shown = self.show(review)
        self.assertTrue(shown["closed"])
        self.assertEqual(shown["events"][-1]["reason"], "target was superseded")
        self.assertEqual(shown["events"][-1]["actor"]["id"], "seat-pi-1")
        listed = self.success(self.invoke("seat-aud-1", "task.list"))["tasks"]
        self.assertTrue(next(row["closed"] for row in listed if row["task_id"] == review["task_id"]))
        self.stop_service()
        self.start_service()
        self.assertEqual(self.success(self.abandon(review)), received)
        self.assertEqual(self.abandon(review, reason="changed")["error"], "conflict")
        self.denied(self.abandon(review, expected_seq=2, request_key="new"))
        self.assertEqual(self.show(review)["seq"], 2)

    def test_expired_work_can_be_abandoned_only_by_a_currently_granted_issuer(self):
        work = self.work(deadline_utc_ms=time.time_ns() // 1_000_000 + 300)
        self.issue(work)
        while time.time_ns() // 1_000_000 < work["deadline_utc_ms"]:
            time.sleep(.02)
        self.assertEqual(self.do(work, "task.ack", expected_seq=1, request_key="late")["error"], "expired")
        self.assertEqual(self.abandon(work, expected_seq=1)["error"], "stale")
        issuer_view = self.success(self.invoke("seat-pi-1", "task.show", task_id=work["task_id"], view="issuer"))
        self.assertEqual((issuer_view["state"], issuer_view["closed"]), ("budget_exhausted", False))
        def cancel(k):
            return self.abandon(work, expected_seq=issuer_view["seq"], request_key=k)
        with ThreadPoolExecutor(max_workers=2) as pool:
            keys = ("cancel-a", "cancel-b")
            responses = list(pool.map(cancel, keys))
        self.assertEqual(sum(r["ok"] for r in responses), 1)
        winner = next(i for i, response in enumerate(responses) if response["ok"])
        self.assertEqual(self.success(cancel(keys[winner])), responses[winner]["result"])
        self.assertEqual(responses[1-winner]["error"], "stale")
        self.assertTrue(self.show(work)["closed"])
        self.assertEqual([e["to"] for e in self.show(work)["events"]], ["issued", "budget_exhausted", "abandoned"])

    def test_reference_052_abandon_authorizations_and_chain(self):
        chain = example("task-events-abandon-after-exhaustion")
        self.assertEqual(self.success(self.admin("events.validate", events=chain)), {"valid": True, "count": 7})
        work = self.work()
        self.issue(work)
        args = dict(self.address(work), reason="withdrawn", request_key="withdraw", expected_seq=1)
        for sid in ("seat-aud-1", work["seat_id"]):
            self.assertEqual(self.invoke(sid, "task.abandon", **args)["error"], "denied")
        self.assertEqual(self.success(self.invoke("seat-pi-1", "task.abandon", **args))["state"], "abandoned")

    def test_simultaneous_decision_and_cancellation_commit_only_one(self):
        work = self.work()
        self.issue(work)
        delivery = self.deliver(work)
        review = self.review(work, delivery["receipt"])
        self.advance(review)
        review_seq = self.show(review)["seq"]
        target_seq = self.show(work)["seq"]
        def decide():
            return self.do(review, "task.accept", expected_seq=target_seq, request_key="decide", checks=delivery["checks"])
        def cancel():
            return self.abandon(review, expected_seq=review_seq)
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(f) for f in (decide, cancel)]
            answers = [f.result() for f in calls]
        self.assertEqual(sum(r["ok"] for r in answers), 1)
        accepted = answers[0]["ok"]
        self.assertEqual(self.show(review)["state"], "delivered" if accepted else "abandoned")
        self.assertEqual(self.show(work)["state"], "accepted" if accepted else "delivered")
        self.assertTrue(self.show(review)["closed"])
        self.assertEqual(self.success((decide if accepted else cancel)()), answers[0 if accepted else 1]["result"])

    def test_issuer_closes_losing_review_after_target_decision(self):
        work = self.work()
        self.issue(work)
        delivery = self.deliver(work)
        winner = self.review(work, delivery["receipt"])
        loser = self.review(work, delivery["receipt"], task_id="ReviewB", seat_id="seat-aud-2")
        self.advance(winner)
        self.success(self.do(winner, "task.accept", expected_seq=self.show(work)["seq"],
                             request_key="accept", checks=delivery["checks"]))
        self.assertFalse(self.show(loser)["closed"])
        closed = self.success(self.abandon(loser, reason="another assigned review completed"))
        self.assertEqual(closed["state"], "abandoned")
        for c in (work, winner, loser):
            self.assertTrue(self.show(c)["closed"])
        self.assertEqual(self.show(work)["state"], "accepted")
        self.assertEqual(len(self.records("task-decisions")), 1)

    def seed_legacy_segment(self, card, *, delivered=False):
        """Build actual pre-S4 index shapes, including service delivery on behalf of a seat."""
        self.stop_service()
        ledger = Ledger(self.state / "l0")
        card_hash = digest(card)
        address = self.address(card)
        items = [("cards", card, card_hash)]
        seat = {"kind": "seat", "id": card["seat_id"], "generation": 1}
        states = [("issued", SERVICE, "issue/1/1", digest(card), None)]
        calls = [("task.ack", "acknowledged", seat, None)]
        if delivered:
            record = {**address, "deliverer_seat": card["seat_id"], "kind": card["deliverable"],
                      "card": card_hash, "artifact": ledger.put(encoding({"fixture": 1})),
                      "checks": ledger.put(encoding({"ok": True}))}
            items.append(("task-deliveries", record, digest(list(address.values()))))
            calls.extend([("task.start", "in_progress", seat, None),
                          ("task.done", "delivered", SERVICE, digest(record))])
        for verb, state, actor, evidence in calls:
            args = dict(address, expected_seq=len(states), request_key="old-" + verb)
            states.append((state, actor, args["request_key"], digest({"verb": verb, "params": args}), evidence))
        previous = None
        for seq, (state, actor, key, params_hash, evidence) in enumerate(states, start=1):
            event = {"schema": "lab/task-event@1", **address, "seq": seq, "from": previous,
                     "to": state, "actor": actor, "request_key": key, "params": params_hash,
                     "service_ms": time.time_ns() // 1_000_000, "card": card_hash, "evidence": evidence}
            idx = {"key": [*(event[k] for k in COORDS), actor["id"], key],
                   "caller": SERVICE["id"] if seq == 1 else seat["id"],
                   "params": params_hash, "receipt": receipt(event)}
            seq_key = f"{card['task_id']}/{seq}"
            items.extend([("task-events", event, seq_key), ("task-requests", idx, digest(idx["key"])),
                          ("task-outbox", projection(event), seq_key)])
            previous = state
        self.assertEqual(ledger.append_batch(items), ["new"] * len(items))
        self.start_service()
        return args, receipt(event)

    def test_legacy_done_with_service_actor_still_replays_for_the_original_seat(self):
        work = self.work()
        args, original = self.seed_legacy_segment(work, delivered=True)
        self.assertEqual(self.success(self.invoke(work["seat_id"], "task.done", **args)), original)
        self.assertEqual(self.show(work)["caller_keys"]["4"], "old-task.done")
        self.assertEqual(self.show(work)["seq"], 4)

    def test_old_receipt_and_new_caller_keys_survive_mixed_format_restart(self):
        work = self.work()
        ack, old_receipt = self.seed_legacy_segment(work)
        self.assertEqual(self.success(self.invoke(work["seat_id"], "task.ack", **ack)), old_receipt)
        start = dict(expected_seq=2, request_key="@service/3")
        started = self.success(self.do(work, "task.start", **start))
        self.success(self.admin("delivery.record", **self.address(work), artifact={"x": 1}, checks={"ok": True}))
        done = dict(expected_seq=3, request_key="issue/1/1")
        first = self.success(self.do(work, "task.done", **done))
        history = self.show(work)
        self.assertEqual(history["caller_keys"]["3"], start["request_key"])
        self.assertEqual(history["caller_keys"]["4"], done["request_key"])
        self.assertNotEqual(history["events"][-1]["request_key"], done["request_key"])
        self.stop_service()
        self.start_service()
        for verb, args, original in [("task.start", start, started), ("task.done", done, first)]:
            self.assertEqual(self.success(self.do(work, verb, **args)), original)
        self.assertEqual(self.success(self.invoke(work["seat_id"], "task.ack", **ack)), old_receipt)
        self.assertEqual(self.records("task-events"), history["events"])
