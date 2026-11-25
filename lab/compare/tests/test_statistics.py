import itertools
import json
import math
from pathlib import Path
import unittest

import numpy as np

from lab.compare.power import allocation, fit_stratum, monte_carlo_interval, simulate_power
from lab.compare.stats import analyze, holm, paired_test, panel, sign_flip_p


CONFIG = Path(__file__).resolve().parents[1] / "pilot.json"


def config():
    c = json.loads(CONFIG.read_bytes())
    c["bootstrap"]["replicates"] = 80
    c["power"].update(replicates=4, instances=[10], seeds_per_instance=[2, 3])
    return c


def make_rows(c, fixtures):
    rows = []
    for h, instances in fixtures.items():
        for number, instance in enumerate(instances):
            for solver, rep in zip(c["solvers"], instance, strict=True):
                for seed, x in zip(c["seeds"], rep, strict=True):
                    rows.append({"instance": h + str(number), "stratum": h, "solver": solver, "seed": seed,
                                 "status": "infra_failure" if x == "infra" else "algorithm_failure" if x is None else "valid",
                                 "objective": x if type(x) is int else None})
    return rows


class StatisticsTest(unittest.TestCase):
    def test_seed_means_before_logs_and_fixed_stratum_weights(self):
        c = config()
        i = [[10, 100], [20, 100], [10, 100]]
        j = [[20, 20], [10, 10], [10, 10]]
        rows = make_rows(c, {"tiny": [i], "dev": [j, j]})
        res = analyze(rows, c)
        pair = res["pairs"][0]
        e = pair["estimates"]
        log = .4 * math.log(120 / 110) + .6 * math.log(.5)
        self.assertAlmostEqual(e["log_ratio"]["estimate"], log)
        self.assertAlmostEqual(e["minutes"]["estimate"], .4*.5 - .6)
        self.assertAlmostEqual(e["net_win"]["estimate"], .4*.5 - .6)
        self.assertEqual(pair["denominators"]["seed_win_tie_loss"], [1, 1, 4])
        self.assertEqual(pair["denominators"]["instance_net_win_tie_loss"], [1, 0, 2])
        self.assertEqual(e["minutes"]["ci"], [e["minutes"]["estimate"]]*2)
        self.assertEqual(res, analyze(list(reversed(rows)), c))

    def test_infrastructure_is_never_an_algorithm_loss(self):
        c = config()
        rows = make_rows(c, {"tiny": [[["infra", 5], [2, None], [10, 10]]],
                             "dev": [[[3, None], [3, None], [5, 5]]]})
        res = analyze(rows, c)
        p = res["pairs"][0]
        self.assertEqual(p["denominators"]["seed_pairs_no_infra"], 3)
        self.assertEqual(p["denominators"]["seed_win_tie_loss"], [1, 2, 0])
        self.assertEqual(p["denominators"]["instances_both_valid_pair"], 1)
        self.assertIsNone(p["estimates"]["log_ratio"]["estimate"])
        self.assertIsNone(p["tests"]["minutes"]["p_holm"])
        self.assertAlmostEqual(p["estimates"]["net_win"]["estimate"], .4)
        self.assertEqual(res["feasibility"][c["solvers"][0]]["infra_failure"], 1)

    def test_zero_objectives_and_rectangularity(self):
        c = config()
        z = [[0, 0], [0, 0], [0, 0]]
        rows = make_rows(c, {"tiny": [z], "dev": [z]})
        pair = analyze(rows, c)["pairs"][0]
        self.assertEqual(pair["estimates"]["minutes"]["estimate"], 0)
        self.assertEqual(pair["estimates"]["a12"]["estimate"], .5)
        self.assertIsNone(pair["estimates"]["log_ratio"]["estimate"])
        self.assertEqual(pair["tests"]["net_win"]["p_holm"], 1)
        with self.assertRaises(ValueError):
            panel(rows[:-1], c)
        with self.assertRaises(ValueError):
            panel(rows + rows[:1], c)

    def test_holm_and_exact_weighted_sign_flip(self):
        self.assertEqual(holm([.01, .04, .03, None]), [.04, .09, .09, None])
        weights = [.1, .1, .25, .25, .3]
        observed = sum(weights) - 2*weights[0]
        expected = sum(abs(sum(x*s for x, s in zip(weights, signs))) + 1e-12 >= observed
                       for signs in itertools.product((-1, 1), repeat=5)) / 32
        self.assertAlmostEqual(sign_flip_p(weights, observed, 20)[0], expected)
        c = config()
        test = paired_test(np.arange(1, 7), "minutes", {"h": np.arange(6)}, {"h": 1}, c["location_test"])
        self.assertEqual(test["method"], "stratified_signed_rank")
        self.assertAlmostEqual(test["p_raw"], 2/64)
        self.assertAlmostEqual(test["p_for_holm"], 4/64)

    def test_planning_variance_and_reproducibility(self):
        c = config()
        one = [[10, 12], [20, 18], [12, 14]]
        two = [[15, 15], [17, 20], [18, 18]]
        rows = make_rows(c, {"tiny": [one, two], "dev": [two, one]})
        out = simulate_power(rows, c)
        self.assertEqual(out, simulate_power(rows[::-1], c))
        self.assertEqual(out["status"], "ok")
        self.assertGreater(monte_carlo_interval(0, 400)[1], 0)
        self.assertLess(monte_carlo_interval(400, 400)[0], 1)
        self.assertEqual([r["R"] for r in out["scenarios"]], [2, 3])
        self.assertEqual(out["variance_components"]["tiny"]["within_df"], 2)
        self.assertGreater(out["variance_components"]["dev"]["within_log_variance"], 0)
        self.assertEqual(allocation(11, c["strata"]), {"tiny": 4, "dev": 7})
        self.assertGreaterEqual(out["scenarios"][0]["linearized_variance_of_log_contrast"],
                                out["scenarios"][1]["linearized_variance_of_log_contrast"])
        zero = make_rows(c, {"tiny": [one], "dev": [two]})
        self.assertEqual(simulate_power(zero, c)["status"], "insufficient_joint_replication")
        _, comp = fit_stratum(np.ones((2, 2, 3))*5, 0, 1)
        self.assertEqual(comp["between_log_variance"], 0)
        self.assertEqual(comp["within_log_variance"], 0)


if __name__ == "__main__":
    unittest.main()
