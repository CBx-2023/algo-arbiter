import json
from pathlib import Path
import tempfile
import unittest

from lab.runner import bench_bga_deadline as bench
from lab.runner.bench_bga_solver import run


class TestedWorkload(unittest.TestCase):
    def test_unmodified_faithful_solver_returns_a_valid_real_solution(self):
        instance, rules = bench.dataset()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / "input"
            source.mkdir()
            out = folder / "output"
            out.mkdir()
            for key, value in {
                "instance": instance,
                "rules": rules,
                "params": {
                    "params": {"pop_size": 4, "max_iter": 1, "decoder": "faithful"},
                    "seed": 7,
                },
            }.items():
                (source / (key + ".json")).write_bytes(bench.frozen.jcs(value))
            run(source, out)
            candidate = sorted((out / "candidates").iterdir())[-1].read_bytes()
            verdict = bench.frozen.judge(
                instance,
                rules,
                candidate,
                bench.frozen.load_validators(bench.SPEC_DIR / "schemas"),
            )
            self.assertEqual(verdict["status"], "valid")
            telemetry = [
                json.loads(x)
                for x in (out / "progress.jsonl").read_bytes().splitlines()
            ]
            self.assertEqual(telemetry[-1]["stop_reason"], "max_iter")
            self.assertGreater(telemetry[-1]["fe"], 0)

    def test_keep_every_deadline_and_charge_tolerance_failures(self):
        rows = []
        for k in range(4):
            deadline = 10_000 + 75 * k
            rows.append(
                dict(
                    wave=1,
                    deadline_ms=deadline,
                    first_live_ms=500 + k,
                    outcome={"state": "timeout", "reason": "timeout"},
                    close={
                        "kind": "deadline",
                        "deadline_ms": deadline,
                        "confirmed_ms": deadline + (151 if k == 0 else 10),
                    },
                    solver_tail={"fe": 10},
                    solver_returned=False,
                    witness={"status": "valid", "matches": True},
                    cpu_seconds=9.9,
                )
            )
        rows[0]["outcome"]["state"] = "infra_failure"
        good = bench.analyze(rows)
        self.assertEqual(
            (good["deadline_closes"], good["measured"], good["qualifying_over_150"]),
            (4, 4, 1),
        )
        # Two deadlines coinciding invalidates the load/stagger experiment, but cannot erase its outlier.
        rows[1]["deadline_ms"] = rows[0]["deadline_ms"]
        bad = bench.analyze(rows)
        self.assertEqual(
            (bad["deadline_closes"], bad["measured"], bad["all_deadlines_over_150"]),
            (4, 0, 1),
        )
        rows[1]["deadline_ms"] += 75
        rows[2]["solver_returned"] = True
        self.assertEqual(bench.analyze(rows)["measured"], 0)
