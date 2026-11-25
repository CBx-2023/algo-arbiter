"""Settlement boundaries that cannot be timed precisely with a live Docker worker."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from lab.daemon.development import Development
from lab.ledger import Ledger


class SettlementTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        tasks = Mock()
        tasks.reservations.open_segments.return_value = {}
        tasks.ledger = Ledger(Path(folder.name) / "l0")
        self.budget = {"dev_runs": 1, "wall_seconds": 1, "cpu_seconds": 1}
        self.card = dict(task_id="T", revision=1, attempt=1, seat_id="S", budget=self.budget)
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
        self.dev.tasks.plan.assert_called_once()
