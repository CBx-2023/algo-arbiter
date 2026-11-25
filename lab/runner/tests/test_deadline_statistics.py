import unittest

from lab.runner.bench_deadline import distribution, measures, summarize


class DeadlineStatisticsTests(unittest.TestCase):
    def test_small_batch_nearest_rank_includes_max_in_p99(self):
        self.assertEqual(
            distribution(range(1, 31)), dict(n=30, p50=15, p95=29, p99=30, max=30)
        )
        self.assertIsNone(distribution([])["p99"])

    def test_native_latency_partition_and_ledger_rounding_are_distinct(self):
        ns = 1_000_000
        sample = {
            "outcome": {
                "runner_freeze_trace": {
                    "deadline_ns": ns * 10,
                    "detected_ns": ns * 14,
                    "pause_rpc_start_ns": ns * 15,
                    "pause_rpc_end_ns": ns * 22,
                },
                "usage": {
                    "freeze_trace": {
                        "trigger_ns": ns * 11,
                        "docker_request_ns": ns * 12,
                        "pause_return_ns": ns * 17,
                        "docker_confirm_ns": ns * 20,
                        "barrier_start_ns": ns * 25,
                        "barrier_end_ns": ns * 70,
                    }
                },
            },
            "close": {"deadline_ms": 10, "requested_ms": 12, "confirmed_ms": 21},
        }
        d = measures(sample)
        critical = sum(
            d[key]
            for key in (
                "trigger_minus_D_ms",
                "broker_before_docker_request_ms",
                "docker_pause_call_ms",
                "docker_confirm_observation_ms",
            )
        )
        self.assertEqual(critical, d["broker_F_minus_D_ms"])
        self.assertEqual(
            (d["F_minus_D_ms"], d["recorded_minus_native_delay_ms"]), (11, 1)
        )
        self.assertEqual(
            (d["runner_pause_rpc_rtt_ms"], d["barrier_after_freeze_ms"]), (7, 45)
        )

    def test_keep_failures_and_check_real_deadline_stagger(self):
        rows = [
            {
                "wave": 2,
                "manifest": {"deadline_ms": 850},
                "close": {
                    "deadline_ms": 850,
                    "confirmed_ms": 919,
                    "requested_ms": 853,
                    "within_tolerance": False,
                },
                "outcome": {"state": "infra_failure"},
            },
            {
                "wave": 2,
                "manifest": {"deadline_ms": 830},
                "error": "unconfirmed freeze",
            },
        ]
        s = summarize(rows)
        self.assertEqual(
            (s["attempted"], s["with_close"], s["exception_count"]), (2, 1, 1)
        )
        self.assertEqual(s["distributions_ms"]["F_minus_D_ms"]["max"], 69)
        self.assertEqual(s["states"], {"infra_failure": 1, "missing": 1})
        self.assertEqual(s["observed_deadline_gaps_ms"], [20])
