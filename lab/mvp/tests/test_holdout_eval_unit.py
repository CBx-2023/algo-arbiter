"""Fast checks of the MVP-B decision rule and input refusals (no Docker)."""
import json
import math
from pathlib import Path
import tempfile
import time
import unittest

from lab.holdout.derivation import pilot_plan
from lab.holdout.service import Holdout
from lab.ledger import Ledger
from lab.mvp.holdout_eval import (BUDGET_FAKE, RULE, EvalError, bga_baseline, decide,
                                  run_holdout_comparison, signflip_test)
from lab.runner.intake import frozen

INF = math.inf


def side(status, objective=None):
    return {"status": status, "objective": objective, "verdict": None}


def synthetic(deltas, *, infra_resolved=None):
    """deltas: {instance: [delta per seed]} using ints, '+inf', '-inf', 0 or None (infra)."""
    pairs, infra = [], []
    for instance, row in deltas.items():
        for seed, d in zip(RULE["pairing"]["seeds"], row):
            if d is None:
                c, b = side("infra_failure"), side("valid", 100)
                infra.append({"arm": "candidate", "instance": instance, "seed": seed, "resolved": False})
            elif d == "+inf":
                c, b = side("algorithm_failure"), side("valid", 100)
            elif d == "-inf":
                c, b = side("valid", 100), side("algorithm_failure")
            elif d == "both":
                c, b, d = side("algorithm_failure"), side("algorithm_failure"), 0
            else:
                c, b = side("valid", 100 + d), side("valid", 100)
            pairs.append({"instance": instance, "seed": seed, "candidate": c, "baseline": b, "delta": d})
    if infra_resolved is not None:
        infra.append({"arm": "baseline", "instance": "i0", "seed": 1001, "resolved": infra_resolved})
    return {"pairs": pairs, "infra_failures": infra}


def nine(row):
    return {f"i{k}": list(row) for k in range(9)}


class RuleTest(unittest.TestCase):
    def test_rule_is_strict_integer_json(self):
        text = json.dumps(RULE, allow_nan=False)
        self.assertEqual(json.loads(text), RULE)
        self.assertEqual(frozen.strict_loads(frozen.jcs(RULE)), RULE)   # embeddable in an M0-domain digest
        self.assertEqual(RULE["id"], "mvp-paired-signflip@1")
        self.assertEqual(RULE["pairing"]["seeds"], [1001, 1002, 1003])

    def test_rule_fields_are_checked(self):
        result = synthetic(nine([0, 0, 0]))
        with self.assertRaises(EvalError):
            decide(result, {**RULE, "id": "other@1"})
        with self.assertRaises(EvalError):
            decide(result, {**RULE, "test": {**RULE["test"], "alternative": "two-sided"}})
        with self.assertRaises(EvalError):
            decide(result, {**RULE, "alpha": 0.05})
        with self.assertRaises(EvalError):   # the result must be the rule's complete design
            decide(result, {**RULE, "pairing": {**RULE["pairing"], "seeds": [1001]}})
        truncated = {"pairs": result["pairs"][:-1], "infra_failures": []}
        with self.assertRaises(EvalError):
            decide(truncated, RULE)


class DecideTest(unittest.TestCase):
    def check(self, result, conclusion):
        out = decide(result, RULE)
        json.dumps(out, allow_nan=False)
        self.assertEqual(out["conclusion"], conclusion, out)
        return out

    def test_all_ties_not_supported(self):
        out = self.check(synthetic(nine([0, 0, 0])), "not_supported")
        self.assertEqual((out["p_exact"], out["median_delta"], out["ties"], out["n_pairs"]), ("1/1", 0, 27, 27))

    def test_both_failed_is_a_tie(self):
        out = self.check(synthetic(nine(["both", "both", "both"])), "not_supported")
        self.assertEqual((out["ties"], out["candidate_failures"], out["baseline_failures"]), (27, 27, 27))

    def test_candidate_failures_count_against_candidate(self):
        out = self.check(synthetic(nine(["+inf", "+inf", "+inf"])), "not_supported")
        self.assertEqual((out["losses"], out["median_delta"], out["p_value"]), (27, "+inf", 1.0))
        # Large wins elsewhere cannot outweigh failures: a failure ranks above any finite gain.
        mixed = synthetic({**{f"i{k}": [-1000, -1000, -1000] for k in range(4)},
                           **{f"i{k}": ["+inf", "+inf", "+inf"] for k in range(4, 9)}})
        self.assertEqual(self.check(mixed, "not_supported")["median_delta"], "+inf")

    def test_baseline_failures_count_against_baseline(self):
        out = self.check(synthetic(nine(["-inf", "-inf", "-inf"])), "supported")
        self.assertEqual((out["wins"], out["median_delta"], out["p_exact"]), (27, "-inf", f"1/{2**27}"))

    def test_consistent_improvement_supported(self):
        out = self.check(synthetic(nine([-3, -1, -2])), "supported")
        self.assertLess(out["p_value"], 0.05)
        self.assertEqual(out["median_delta"], -2)

    def test_p_below_alpha_needs_negative_median(self):
        # Mostly ties with a few large wins: p can be small, but the median is 0.
        rows = {f"i{k}": [0, 0, 0] for k in range(9)}
        rows.update({f"i{k}": [-5, -5, 0] for k in range(3)})
        out = self.check(synthetic(rows), "not_supported")
        self.assertLess(out["p_value"], 0.05)
        self.assertEqual(out["median_delta"], 0)

    def test_infra_failure_is_inconclusive(self):
        rows = nine([-3, -1, -2])
        rows["i4"] = [-3, None, -2]
        out = self.check(synthetic(rows), "inconclusive")
        self.assertEqual((out["n_infra_pairs"], out["n_scored"]), (1, 26))
        self.check(synthetic(nine([-3, -1, -2]), infra_resolved=False), "inconclusive")
        self.check(synthetic(nine([-3, -1, -2]), infra_resolved=True), "supported")

    def test_exact_signed_rank_within_blocks(self):
        # |d| ranks 3,1,2 -> T = -3 - 1 + 2 = -2; of the 8 sign patterns, -6, -4, -2 are <= -2.
        t, p = signflip_test({"a": [-5, -1, 3]})
        self.assertEqual((t, str(p)), (-2, "3/8"))
        # Ranks are per instance: the scale of another block does not matter.
        t2, p2 = signflip_test({"a": [-5, -1, 3], "b": [0, 0, 0]})
        self.assertEqual((t2, p2), (t, p))
        # Midranks for ties, infinities rank highest.
        t3, p3 = signflip_test({"a": [INF, INF, -1]})
        self.assertEqual((t3, str(p3)), (4, "7/8"))
        self.assertEqual(signflip_test({}), (0, 1))


class InputTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp", prefix="mvpb-u-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()

    def test_refusals_before_touching_authority(self):
        authority = self.base / "never"
        good = bga_baseline()
        cases = [dict(budget={**BUDGET_FAKE, "threads": 2}), dict(budget={"wall_seconds": 5}),
                 dict(budget=BUDGET_FAKE, concurrency=5), dict(budget=BUDGET_FAKE, seeds=(1, 1))]
        for kwargs in cases:
            with self.subTest(kwargs=kwargs), self.assertRaises(EvalError):
                run_holdout_comparison(authority, "S", good, good, **kwargs)
        for bad in ({**good, "params": {"mode": "anytime"}}, {**good, "entry": []},
                    {**good, "files": {"a.py": "text"}}, {"files": good["files"]}):
            with self.assertRaises(EvalError):
                run_holdout_comparison(authority, "S", bad, good, budget=BUDGET_FAKE)
        self.assertFalse(authority.exists())

    def test_requires_derived_batch(self):
        authority = self.base / "holdout"
        service = Holdout(authority)
        reg = service.preregister("Pending", "claim", pilot_plan())
        good = bga_baseline()
        with self.assertRaises(EvalError):
            run_holdout_comparison(authority, "Pending", good, good, budget=BUDGET_FAKE)
        # Approved but not derived is still refused, and nothing is derived as a side effect.
        service.approve("Pending", "derive", reg["preregistration"], "Approval-Pending",
                        time.time_ns() // 1_000_000 + 600_000)
        with self.assertRaises(EvalError):
            run_holdout_comparison(authority, "Pending", good, good, budget=BUDGET_FAKE)
        self.assertEqual([r for r in service.ledger.records("holdout-batches")], [])
        runner = service.runner_path("Pending")
        self.assertFalse((runner / "ledger").exists() and Ledger(runner / "ledger").records("jobs"))


if __name__ == "__main__":
    unittest.main()
