"""D-019: an infra retry waits for the Docker API to answer again (bounded), and real studies preregister a lower
evaluation concurrency and a total wall that leaves room for the retry."""
import unittest

from lab.mvp import holdout_eval, study
from lab.sandbox.docker_api import DockerError


class Ping:
    def __init__(self, failures):
        self.failures, self.calls = failures, 0

    def _request(self, method, path, **kw):
        self.calls += 1
        assert (method, path) == ("GET", "/_ping")
        if self.calls <= self.failures:
            raise DockerError("down", status=500)
        return b"OK"


class Clock:
    def __init__(self):
        self.t = 0.0

    def sleep(self, s):
        self.t += s

    def now(self):
        return self.t


class AwaitDocker(unittest.TestCase):
    def test_waits_until_ping_answers(self):
        c, ping = Clock(), Ping(failures=3)
        self.assertTrue(holdout_eval.await_docker(ping, sleep=c.sleep, clock=c.now))
        self.assertEqual(ping.calls, 4)
        self.assertGreaterEqual(c.t, holdout_eval.RETRY_PAUSE_S)

    def test_gives_up_after_the_bound(self):
        c, ping = Clock(), Ping(failures=10**6)
        self.assertFalse(holdout_eval.await_docker(ping, sleep=c.sleep, clock=c.now))
        self.assertLessEqual(c.t, holdout_eval.RETRY_PAUSE_S + holdout_eval.RETRY_WAIT_S + 1)


class RealStudyBudget(unittest.TestCase):
    def test_real_mode_preregisters_concurrency_2_and_room_for_a_retry(self):
        doc = study.build_study("mvp-x", "real", {"id": "r"})
        self.assertEqual(doc["eval_concurrency"], 2)
        b = doc["eval_budget"]
        self.assertGreaterEqual(b["total_wall_seconds"] - b["wall_seconds"], 180 + holdout_eval.RETRY_PAUSE_S)
        self.assertEqual(study.build_study("mvp-y", "fake", {"id": "r"})["eval_concurrency"], 4)


if __name__ == "__main__":
    unittest.main()
