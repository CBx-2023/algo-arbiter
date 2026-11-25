import copy
import json
import unittest

from conformance.enumerator import SearchLimit, solve
from conformance.enumerator.batch import SPEC, black_box


def fixture(name):
    folder = SPEC / "examples/cases" / name
    return tuple(json.loads((folder / (kind + ".json")).read_bytes()) for kind in ("instance", "rules"))


class EnumeratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.referee = staticmethod(black_box())

    def confirmed(self, instance, rules, expected):
        result = solve(instance, rules)
        self.assertEqual(result["status"], "optimal")
        self.assertEqual(result["objective"], expected)
        self.assertEqual(self.referee(instance, rules, result["schedule"]), expected)
        return result

    def test_frozen_cases_under_their_actual_rules(self):
        for name, value in (("g11-none",24), ("g11-trip",25), ("circle-boundary",12),
                            ("unequal-p",17), ("terminal-unblock-needed",7),
                            ("no-transport-needed",6), ("zero-buffer-blocked",9)):
            with self.subTest(name=name):
                self.confirmed(*fixture(name), value)

    def test_no_solution_vs_incomplete_search(self):
        instance, rules = fixture("unbalanceable")
        exhausted = solve(instance, rules)
        self.assertEqual((exhausted["status"], exhausted["schedule"]), ("infeasible", None))
        with self.assertRaises(SearchLimit):
            solve(*fixture("g11-none"), max_states=1)

    def test_nonmetric_detour_can_beat_direct_travel(self):
        instance, rules = fixture("g11-none")
        instance["machines"][-1] = {"kind": "discrete", "id": "M2"}
        instance["transport"]["matrix"] = [[0,1,1],[1,0,9],[1,9,0]]
        job, = instance["jobs"][:1]
        job["route"] = [{"id":"O1", "machine":"M1", "p":1}, {"id":"O2", "machine":"M2", "p":1}]
        instance["jobs"] = [job]
        res = self.confirmed(instance, rules, 5)
        self.assertLess(res["objective"], res["first_feasible_upper"])

    def test_mandatory_cleanup_extends_past_true_objective(self):
        instance, rules = fixture("circle-boundary")
        rules = copy.deepcopy(rules)
        rules["transport_time"] = "per_unit_at_batch"
        rules["batch"]["virtual"]["unload"] = "trip_to_supply"
        res = self.confirmed(instance, rules, 14)
        end = max(t["end"] for t in res["schedule"]["transports"])
        self.assertEqual(end, 15)

    def test_two_consecutive_visits_of_one_job_to_same_batch_machine(self):
        instance, rules = fixture("circle-boundary")
        job = instance["jobs"][0]
        job["qty"] = 2
        job["route"] = [{"id":"O1", "p":2, "machine":"M1"}, {"id":"O2", "p":3, "machine":"M1"}]
        res = self.confirmed(instance, rules, 8)
        self.assertEqual(len(res["schedule"]["batches"]), 2)
        self.assertIn("unblock", [t["purpose"] for t in res["schedule"]["transports"]])

    def test_unsupported_rule_is_not_assigned_an_optimum(self):
        instance, rules = fixture("g11-none")
        rules["transport_time"] = "not-registered"
        with self.assertRaises(ValueError):
            solve(instance, rules)
