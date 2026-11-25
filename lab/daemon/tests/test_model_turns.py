"""Crash/replay at the trusted adapter boundary, with a real D3 socket and a fake meter."""
import getpass

from lab.daemon.tests.test_socket import SocketFixture
from lab.daemon.turns import ModelUsage
from lab.gateway.meter import Authority, Meter
from lab.ledger import Ledger


def budget(turns, *, tokens=100, mode="advisory"):
    return dict(dev_runs=0, cpu_seconds=0, wall_seconds=0, max_turns=turns,
                tokens={"limit": tokens, "enforcement": mode})


class LocalAdapterTest(SocketFixture):
    def test_host_never_forwards_a_retry_and_restarts_with_the_same_count(self):
        self.register("seat-pi-1")
        self.register("seat-algorithm-host-restricted", os_user=getpass.getuser(), budget=budget(4))
        card = self.work(seat_id="seat-alg-2", budget=budget(2))
        self.issue(card)
        params = dict(self.address(card), seat=card["seat_id"], seat_generation=1, request_key="first")
        original = self.success(self.admin("adapter.turn.admit", **params))
        self.assertTrue(original["forward"])
        self.stop_service()
        self.start_service()
        replay = self.success(self.admin("adapter.turn.admit", **params))
        self.assertEqual(replay, dict(original, forward=False))
        self.success(self.admin("adapter.turn.admit", **dict(params, request_key="next")))
        self.assertEqual(self.admin("adapter.turn.admit", **dict(params, request_key="extra"))["error"], "budget_exhausted")
        self.assertEqual(self.show(card)["state"], "budget_exhausted")
        self.assertEqual(len(self.records("adapter-turns")), 2)
        self.assertEqual(self.records("task-events")[-1]["reason"], "max_turns")


class LinkedModelTest(SocketFixture):
    def start_service(self):
        # Bind a real, local meter before card issue. No external model is called.
        self.gw_state = self.base / "gateway"
        Meter(self.gw_state, None)  # No grant yet; first issue must also work before the admission lock exists.
        from unittest.mock import patch
        with patch.dict("os.environ", {"LAB_GATEWAY_STATE": str(self.gw_state)}):
            super().start_service()

    def test_gateway_admissions_survive_restart_and_release_only_unused_capacity(self):
        self.register("seat-pi-1")
        seat = "seat-alg-1"
        self.register("seat-algorithm-container", model="deepseek-flash", budget=budget(4, tokens=1000, mode="hard"))
        card = self.work(budget=budget(2, tokens=600, mode="hard"))
        self.issue(card)
        meter = Meter(self.gw_state, Authority(self.state / "l0"))
        token = meter.issue(seat, 1, card["task_id"])
        first = meter.reserve(token, "one", 250, "deepseek-flash", "00000000")
        meter.settle(first, {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}, "fixture")
        meter.reserve(token, "lost-response", 250, "deepseek-flash", "00000000")
        self.stop_service()
        self.start_service()
        view = self.success(self.invoke(seat, "task.show", task_id=card["task_id"], view="turn_boundary"))
        self.assertEqual(view["state"], "budget_exhausted")
        self.assertEqual(view["events"][-1]["reason"], "max_turns")
        self.assertEqual(len(meter.report()["requests"]), 2)
        renewed = dict(card, revision=2, attempt=2, budget=budget(2,tokens=735, mode="hard"))
        self.issue(renewed)
        held = self.records("card-budget-reservations")
        release = next(r for r in held if r["action"] == "release")
        self.assertEqual(release["settlement"]["charged"]["tokens"], 15)
        self.assertEqual(release["settlement"]["retained_pending"]["tokens"], 250)
        self.assertEqual(release["settlement"]["released_unused"]["max_turns"], 0)
        with ModelUsage(Ledger(self.state / "l0"), self.gw_state).locked_usage() as usage:
            self.assertEqual(usage[(seat,card["task_id"],1,1)], {"max_turns":2,"tokens":265,"tokens_pending":250})
