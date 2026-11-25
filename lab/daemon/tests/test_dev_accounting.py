"""Settlement boundaries that cannot be timed precisely with a live Docker worker."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from lab.daemon.development import Development
from lab.daemon.dev_result import LOG_LIMIT, projection
from lab.ledger import Ledger


class SettlementTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        tasks = Mock()
        tasks.reservations.open_segments.return_value = {}
        tasks.ledger = Ledger(Path(folder.name) / "l0")
        self.budget = {"dev_runs": 1, "wall_seconds": 1, "cpu_seconds": 1}
        self.card = dict(task_id="T", revision=1, attempt=1, seat_id="S", budget=self.budget, allowed_verbs=["dev.run"])
        self.seat = dict(seat_id="S", budget=self.budget)
        tasks.head.return_value = dict(self.card, to="in_progress", card="sha256:" + "a" * 64)
        tasks.current_card.return_value = self.card
        tasks.registry.seats = {"S": self.seat}
        self.dev = Development(tasks)
        self.job = dict(self.card, dev_run_id="job", deadline_utc_ms=0, cpu_seconds=1, wall_seconds=1)
        self.dev.jobs["job"] = self.job
        self.dev.reconciling.add("job")

    async def test_recovered_admission_without_runner_plan_releases_slot(self):
        before = self.dev.budget_view(self.card, self.seat)["budget_usage"]["dev_runs"]
        self.assertEqual((before["task_reserved"], before["remaining"]), (1, 0))
        await self.dev.run(self.job, recovering=True)
        result = self.dev.outcomes["job"]
        self.assertFalse(result["attempt_started"])
        self.assertEqual(result["charged"], {"cpu_seconds": 0, "wall_seconds": 0})
        for value in self.dev.budget_view(self.card, self.seat)["budget_usage"].values():
            self.assertEqual((value["task_used"], value["seat_used"], value["task_reserved"],
                              value["remaining"]), (0, 0, 0, 1))
        self.dev.tasks.plan.assert_not_called()

    async def test_timely_exit_may_deliver_despite_confirmation_tail(self):
        result = {"runner_state": "completed", "usage": {"wall_seconds": 1.01, "cpu_seconds": 0.1,
                                                        "wall_to_exit_seconds": 0.99}}
        with patch("lab.daemon.dev_engine.execute", return_value=result):
            await self.dev.run(self.job, recovering=True)
        self.dev.tasks.plan.assert_not_called()
        wall = self.dev.budget_view(self.card, self.seat)["budget_usage"]["wall_seconds"]
        self.assertEqual((wall["task_used"], wall["remaining"]), (1.01, 0))

    async def test_unknown_usage_retains_the_reservation(self):
        with patch("lab.daemon.dev_engine.execute", return_value={"status": "failed", "usage": None}):
            await self.dev.run(self.job, recovering=True)
        self.assertEqual(self.dev.outcomes["job"]["charged_dev_runs"], 1)
        self.assertEqual(self.dev.outcomes["job"]["charged"], {"cpu_seconds": 1, "wall_seconds": 1})
        self.dev.tasks.plan.assert_not_called()

    async def test_deadline_before_launch_sets_zero_and_the_same_failure_shape(self):
        await self.dev.run(self.job, recovering=False)
        result = self.dev.outcomes["job"]
        self.assertEqual((result["reason"], result["attempt_started"], result["charged_dev_runs"]),
                         ("deadline_before_launch", False, 0))
        self.assertEqual(result["usage"], dict.fromkeys(("cpu_seconds", "wall_seconds"), 0))
        self.assertEqual(result["logs"], {"progress": "", "truncated": False, "limit_bytes": LOG_LIMIT})

    def test_historical_failure_projection_and_charges_survive_restart(self):
        ledger = self.dev.ledger
        coords = {k: self.card[k] for k in ("task_id", "revision", "attempt")}
        key = [*coords.values(), "S", "request"]
        ledger.append("dev-admissions", dict(self.job, key=key), "job")
        ledger.append("dev-requests", {"key": key, "params": "digest", "receipt": {"dev_run_id":"job"}}, "request")
        old = {"dev_run_id":"job", "status":"failed", "detail":"card deadline before launch",
               "logs":{}, "usage":None, "charged":{"cpu_seconds":1,"wall_seconds":1}}
        ledger.append("dev-outcomes", old, "job")
        restored = Development(self.dev.tasks)
        args = dict(coords, dev_run_id="job")
        result = restored.call(self.seat, "dev.result", args, {}, self.card)
        logs = restored.call(self.seat, "dev.logs", args, {}, self.card)
        self.assertEqual((result["reason"], result["runner_state"], result["attempt_started"], result["usage"]),
                         ("deadline_before_launch", "infra_failure", None, None))
        self.assertNotIn("detail", result)
        self.assertEqual(logs["logs"], {"progress": "", "truncated": False, "limit_bytes": LOG_LIMIT})
        self.assertEqual((result["charged"], ledger.records("dev-outcomes")), (old["charged"], [old]))
        self.assertEqual(restored.requests[tuple(key)]["receipt"], {"dev_run_id":"job"})
        partially_logged = dict(old, logs={"progress":"earlier progress"})
        cp = deepcopy(partially_logged)
        self.assertEqual(projection(partially_logged)["logs"]["progress"], "earlier progress")
        self.assertEqual(partially_logged, cp)

    def test_cross_card_pledges_and_unresolved_meter_are_not_free(self):
        # A late close on an older segment of this seat can coexist with new
        # pledges. Count the same-seat room once, and ignore a different seat.
        card = dict(self.card, budget=dict.fromkeys(self.budget, 4))
        seat = dict(self.seat, budget=dict.fromkeys(self.budget, 10))
        self.dev.jobs.clear()
        self.dev.tasks.reservations.open_segments.return_value = {
            ("S", "T", 1, 1): card["budget"], ("S", "U", 1, 1): dict.fromkeys(self.budget, 6),
            ("other", "V", 1, 1): dict.fromkeys(self.budget, 100)}
        for rid, sid, tid, amount in (("uncertain", "S", "U", 2), ("late", "S", "old", 1),
                                     ("foreign", "other", "V", 100)):
            self.dev.jobs[rid] = dict(self.job, dev_run_id=rid, task_id=tid, seat_id=sid)
            self.dev.outcomes[rid] = {"usage": None if rid == "uncertain" else {"cpu_seconds": amount},
                                      "charged": {"cpu_seconds": amount}}
        view = self.dev.budget_usage(card, seat, "cpu_seconds")
        self.assertEqual((view["seat_used"], view["seat_reserved"], view["other_card_unspent_reservations"],
                          view["remaining"]), (1, 2, 4, 3))


    def test_legacy_dev_exhaustion_does_not_freeze_another_card_on_this_seat(self):
        for meter in ("dev_runs", "cpu_seconds", "wall_seconds", "deadline_utc_ms", "max_turns", "tokens", None):
            with self.subTest(reason=meter):
                old = {"to": "budget_exhausted", "reason": meter}
                self.dev.tasks.chains = {"old-task": [old]}
                self.assertEqual(self.dev.frozen("S"), meter not in ("dev_runs", "cpu_seconds", "wall_seconds"))
                self.assertEqual(old["to"], "budget_exhausted")
