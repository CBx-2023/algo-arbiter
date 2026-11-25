"""Admission, release and restart through the operator and seat Unix sockets."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from lab.daemon.policy import digest
from lab.daemon.tests.test_socket import SocketFixture, now_ms
from lab.daemon.workflow import SERVICE, projection, receipt
from lab.ledger import Ledger


class ReservationTest(SocketFixture):
    def register_test_seats(self, **limits):
        budget = dict(dev_runs=8, cpu_seconds=120, wall_seconds=180, max_turns=8,
                      tokens={"enforcement": "hard", "limit": 800})
        budget.update(limits)
        self.register("seat-pi-1")
        self.register("seat-algorithm-container", budget=budget)
        self.register("seat-auditor-1")
        return budget

    def work_with(self, tid, **changes):
        budget = dict(dev_runs=1, cpu_seconds=2, wall_seconds=3, max_turns=1,
                      tokens={"enforcement": "hard", "limit": 20})
        budget.update(changes)
        return self.work(task_id=tid, budget=budget)

    def reservations(self):
        return Ledger(self.state / "l0").records("card-budget-reservations")

    def test_verb_scoped_development_and_advisory_model_allocation(self):
        self.register("seat-pi-1")
        capacity = dict(dev_runs=0, cpu_seconds=0, wall_seconds=0, max_turns=10,
                        tokens={"enforcement":"advisory", "limit":100})
        self.register("seat-algorithm-container", budget=capacity)
        def report(tid, tokens):
            return self.work(task_id=tid, deliverable="report", allowed_verbs=["task.ack","report.submit"],
                             budget=dict(capacity, dev_runs=50, cpu_seconds=500, wall_seconds=900, max_turns=2,
                                         tokens={"enforcement":"advisory", "limit":tokens}))
        a = report("Report-A", 65)
        self.issue(a)
        self.assertEqual(self.show(a)["budget_usage"]["cpu_seconds"]["task_limit"], 0)
        self.assertEqual(self.reservations()[0]["limit"],
                         {"dev_runs":0,"cpu_seconds":0,"wall_seconds":0,"max_turns":2,"tokens":65})
        self.assertEqual(self.admin("card.issue", card=report("Report-B", 36))["error"], "insufficient_budget")
        self.issue(report("Report-B", 35))

    def test_concurrent_card_issue_one_slot_and_restart(self):
        self.register_test_seats(cpu_seconds=10)
        cards = [self.work_with(tid, cpu_seconds=8) for tid in ("A", "B")]
        start = Barrier(2)

        def issue(card):
            start.wait(timeout=5)
            return self.admin("card.issue", card=card)

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(issue, cards))
        self.assertEqual(sorted(r["ok"] for r in results), [False, True])
        i = next(i for i, row in enumerate(results) if row["ok"])
        self.assertEqual(results[1-i]["error"], "insufficient_budget")
        self.stop_service()
        self.start_service()
        self.assertEqual(self.issue(cards[i]), results[i]["result"])
        self.assertEqual(self.admin("card.issue", card=cards[1-i])["error"], "insufficient_budget")
        self.assertEqual([r["action"] for r in self.reservations()], ["reserve"])
        self.assertEqual(len(self.records("task-events")), 1)

    def test_rotation_cannot_shrink_below_live_card_guarantees(self):
        cap = self.register_test_seats(cpu_seconds=10)
        old = self.work_with("A", cpu_seconds=8)
        issued = self.issue(old)
        registered = self.rows["seat-alg-1"]
        reduced = dict(registered, generation=2, approval="Rotated", budget=dict(cap,cpu_seconds=7))
        before = {stream:self.records(stream) for stream in ("approvals","seats","seat-credentials")}
        self.assertEqual(self.admin("seat.register", seat=reduced, expires_utc_ms=now_ms()+300_000)["error"],
                         "insufficient_budget")
        self.assertEqual({stream:self.records(stream) for stream in before}, before)
        self.assertEqual(self.show(old)["state"], "issued")
        self.register("seat-algorithm-container", generation=2, approval="Rotated", budget=cap)
        self.assertEqual(self.issue(old), issued)
        self.stop_service()
        self.start_service()
        self.assertEqual(self.issue(old), issued)
        self.assertEqual(len(self.reservations()), 1)

    def test_reissue_exchanges_reservations_atomically(self):
        self.register_test_seats(dev_runs=10)
        a, b = self.work_with("A", dev_runs=6), self.work_with("B", dev_runs=4)
        self.issue(a)
        self.issue(b)
        larger = dict(a, revision=2, attempt=2, budget=dict(a["budget"], dev_runs=7))
        self.assertEqual(self.admin("card.issue", card=larger)["error"], "insufficient_budget")
        self.assertEqual(self.show(a)["attempt"], 1)
        self.assertEqual(len(self.reservations()), 2)
        smaller = dict(larger, budget=dict(a["budget"], dev_runs=2))
        self.issue(smaller)
        self.issue(self.work_with("C", dev_runs=4))
        rows = self.reservations()
        self.assertEqual([(r["action"], r["task_id"], r["attempt"]) for r in rows], [
            ("reserve","A",1), ("reserve","B",1), ("release","A",1), ("reserve","A",2), ("reserve","C",1)])
        self.assertEqual(rows[2]["event"], rows[3]["event"])
        self.stop_service()
        self.start_service()
        self.assertEqual(self.admin("card.issue", card=self.work_with("D"))["error"], "insufficient_budget")

    def test_accepted_work_and_completed_review_release_separate_seats(self):
        self.register_test_seats(dev_runs=1)
        work = self.work_with("A", dev_runs=1)
        self.issue(work)
        delivery = self.deliver(work)
        self.assertEqual(self.admin("card.issue", card=self.work_with("B"))["error"], "insufficient_budget")
        review = self.review(work, delivery["receipt"])
        self.advance(review)
        opened = self.success(self.do(review, "deliverable.read"))
        self.success(self.do(review,"task.accept", expected_seq=opened["target_seq"],
                             request_key="accept", checks=delivery["checks"]))
        self.assertEqual({r["task_id"] for r in self.reservations() if r["action"]=="release"},
                         {work["task_id"], review["task_id"]})
        self.stop_service()
        self.start_service()
        self.issue(self.work_with("B"))

    def test_pre_upgrade_unjournaled_card_still_owns_its_budget(self):
        self.register_test_seats(dev_runs=1)
        old = self.work_with("Legacy")
        self.stop_service()
        ledger = Ledger(self.state / "l0")
        # This is the actual pre-F10 publication layout: no reservation stream.
        key = "issue/1/1"
        event = {"schema": "lab/task-event@1", **self.address(old), "seq": 1, "from": None,
                 "to": "issued", "actor": SERVICE, "card": digest(old), "request_key": key,
                 "params": digest(old), "service_ms": now_ms(), "evidence": None}
        idx = {"key": ["Legacy", 1, 1, SERVICE["id"], key], "caller": SERVICE["id"],
               "params": event["params"], "receipt": receipt(event)}
        ledger.append_batch([("cards", old, digest(old)), ("task-events", event, "Legacy/1"),
                             ("task-requests", idx, digest(idx["key"])),
                             ("task-outbox", projection(event), "Legacy/1")])
        self.start_service()
        self.assertEqual(self.issue(old), receipt(event))
        self.assertFalse(self.reservations())
        self.assertEqual(self.admin("card.issue", card=self.work_with("New"))["error"], "insufficient_budget")
        self.success(self.invoke("seat-pi-1", "task.abandon", **self.address(old),
                                 expected_seq=1,request_key="withdraw",reason="release unused work"))
        self.issue(self.work_with("New"))
        release, reserve = self.reservations()
        self.assertEqual(release["settlement"]["released_unused"]["dev_runs"], 1)
        self.assertEqual(release["settlement"]["retained_pending"]["dev_runs"], 0)
        self.assertEqual(reserve["task_id"], "New")
        self.stop_service()
        self.start_service()
        self.assertTrue(self.show(old)["closed"])

    def test_pre_v051_reservation_keeps_its_recorded_pledge(self):
        from types import SimpleNamespace
        from lab.daemon.budgets import BudgetReservations, limits
        old = self.work_with("Legacy-report", cpu_seconds=12, tokens={"limit": 64, "enforcement":"advisory"})
        old.update(allowed_verbs=["task.ack","report.submit"], deliverable="report")
        event = {"task_id": old["task_id"], "revision": 1, "attempt": 1, "seq": 1,
                 "to": "issued", "card": digest(old)}
        # The pre-v0.5.1 journal reserved all three development dimensions and
        # reserved zero tokens for advisory cards. That existing pledge is immutable.
        legacy_limit = dict(limits(old["budget"]), tokens=0)
        row = dict(action="reserve",seat_id=old["seat_id"],task_id=old["task_id"],revision=1,
                   attempt=1,seq=1,card=digest(old),event=digest(event),limit=legacy_limit)
        pool = BudgetReservations(SimpleNamespace(ledger=SimpleNamespace(records=lambda _: [row]),
                                  chains={old["task_id"]:[event]},cards={digest(old):old},decisions={}))
        self.assertEqual(pool.open_segments()[(old["seat_id"],old["task_id"],1,1)], legacy_limit)
        reissue = dict(event, seq=2, attempt=2)
        release, reserve = pool.transitions([(reissue,{})], [])
        self.assertEqual(release["limit"], legacy_limit)
        self.assertEqual(reserve["limit"]["cpu_seconds"], 0)
        self.assertEqual(reserve["limit"]["tokens"], 64)

    def test_unknown_external_model_usage_retains_previous_hard_allocation(self):
        self.register("seat-pi-1")
        budget = dict(dev_runs=1, cpu_seconds=10, wall_seconds=10, max_turns=4,
                      tokens={"limit": 100, "enforcement": "hard"})
        self.register("seat-algorithm-container", model="deepseek-flash", budget=budget)
        old = self.work_with("First", max_turns=3, tokens={"limit": 95, "enforcement":"hard"})
        self.issue(old)
        self.success(self.invoke("seat-pi-1","task.abandon",**self.address(old),
                                 expected_seq=1,request_key="withdraw",reason="return task"))
        settlement = self.reservations()[-1]["settlement"]
        self.assertEqual((settlement["charged"]["tokens"],settlement["retained_pending"]["tokens"],
                          settlement["released_unused"]["tokens"]), (0,95,0))
        self.assertEqual(self.admin("card.issue",card=self.work_with("Second"))["error"], "insufficient_budget")

    def test_closed_segment_charges_and_inflight_cap_survive_restart(self):
        # The registered operator simulates three persisted admissions on a prior
        # segment here; actual recovery/settlement is tested by the Docker suite.
        from lab.daemon.budgets import BudgetReservations, limits
        from types import SimpleNamespace
        from unittest.mock import Mock
        from lab.daemon.policy import ServiceError
        seat = {"seat_id": "S", "budget": dict(dev_runs=3, cpu_seconds=10, wall_seconds=20, max_turns=10,
                               tokens={"limit": 100, "enforcement": "hard"})}
        tasks = Mock()
        tasks.chains = {}
        tasks.ledger.records.return_value = []
        tasks.registry.seats = {"S": seat}
        tasks.model_usage.gateway_bound = True
        job = dict(task_id="A",revision=1,attempt=1,seat_id="S",cpu_seconds=4,wall_seconds=5)
        tasks.development = SimpleNamespace(jobs={"completed":job, "inflight":job,"no-start":job}, outcomes={
            "completed":{"charged_dev_runs":1,"charged":{"cpu_seconds":2,"wall_seconds":2.5}},
            "no-start":{"charged_dev_runs":0,"charged":{"cpu_seconds":0,"wall_seconds":0}}})
        pool = BudgetReservations(tasks)
        amounts = limits(dict(seat["budget"], dev_runs=1, cpu_seconds=4, wall_seconds=12))
        row = dict(action="reserve",task_id="B", revision=1,attempt=1,seat_id="S",limit=amounts)
        pool.check([row], {})
        with self.assertRaisesRegex(ServiceError, "cpu_seconds"):
            pool.check([dict(row, limit=dict(amounts,cpu_seconds=5))], {})
        with self.assertRaisesRegex(ServiceError, "max_turns"):
            pool.check([row], {("S","A",1,1): {"max_turns":1, "tokens":5}})
