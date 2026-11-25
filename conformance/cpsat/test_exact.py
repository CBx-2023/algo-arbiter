from copy import deepcopy
import unittest

from conformance.cpsat.accept import CASES, HERE, blackbox, read, valid_witness
from conformance.cpsat.model import TinyModel, digest
from packages.scheduling.bounds import evaluate


def inputs(name):
    return tuple(read(CASES / name / (key + ".json")) for key in ("instance", "rules"))


class ExactModelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.referee, cls.validators = blackbox()

    def test_replay_frozen_small_batch(self):
        evidence = read(HERE / "evidence.json")
        self.assertEqual(len(evidence["cases"]), 13)
        for row in evidence["cases"]:
            with self.subTest(case=row["name"]):
                if row["name"].startswith("tiny/"):
                    instance, rules = row["instance"], row["rules"]
                else:
                    instance, rules = inputs(row["name"])
                self.assertEqual(
                    (digest(instance), digest(rules)), (row["instance_digest"], row["rules_digest"])
                )
                saved = row["solution"]
                result = TinyModel(instance, rules).solve()
                self.assertEqual(result["status"], "OPTIMAL")
                opt = result["objective"]
                self.assertEqual(result["best_bound"], opt)
                self.assertEqual(saved["objective"], opt)
                for witness in (result["schedule"], saved["schedule"]):
                    self.assertEqual(
                        opt, valid_witness(self.referee, self.validators, instance, rules, witness)
                    )
                for bound in evaluate(instance, rules).values():
                    if bound["status"] == "ok":
                        self.assertLessEqual(bound["ticks"], opt)
                    else:
                        self.assertIsNone(bound["ticks"])

    def test_nonmetric_unblock_shortens_trip_and_final_move_is_optional(self):
        inst, rules = inputs("zero-buffer-blocked")
        inst["jobs"] = inst["jobs"][:1]
        job = inst["jobs"][0]
        job["route"][0]["p"] = 1
        job["route"][1].update(machine="M2", p=1)
        inst["machines"][-1] = {"id": "M2", "kind": "discrete"}
        inst["transport"]["matrix"] = [[0, 3, 3], [3, 0, 7], [3, 7, 0]]
        result = TinyModel(inst, rules).solve()
        self.assertEqual(result["objective"], 11)
        self.assertEqual(evaluate(inst, rules)["robot"]["ticks"], 9)
        self.assertEqual(evaluate(inst, rules)["job_chain"]["ticks"], 11)
        self.assertEqual(
            11, valid_witness(self.referee, self.validators, inst, rules, result["schedule"])
        )

    def test_odd_real_load_can_form_an_optimal_batch_with_a_virtual_unit(self):
        inst, rules = inputs("unequal-p")
        inst["jobs"][1]["qty"] = 2
        for job in inst["jobs"]:
            job["route"][0]["p"] = 150
        result = TinyModel(inst, rules).solve()
        self.assertEqual(result["status"], "OPTIMAL")
        self.assertEqual(result["objective"], 153)
        self.assertEqual(len(result["schedule"]["virtual_units"]), 1)
        self.assertEqual(evaluate(inst, rules)["batch_load_15min"]["ticks"], 150)
        self.assertEqual(
            153, valid_witness(self.referee, self.validators, inst, rules, result["schedule"])
        )

    def test_unbalanceable_single_job_proven_infeasible(self):
        inst, rules = inputs("unbalanceable")
        result = TinyModel(inst, rules).solve()
        self.assertEqual(result["status"], "INFEASIBLE")
        self.assertIsNone(result["schedule"])

    def test_bound_predicates_fail_closed(self):
        inst, rules = inputs("g11-trip")
        for bound in evaluate(inst, dict(rules, profile="unrecognized")).values():
            self.assertEqual(bound, {"status": "not_applicable", "ticks": None})
        shared = evaluate(inst, dict(rules, co_loading=True))
        self.assertEqual(shared["robot"]["status"], "not_applicable")
        self.assertEqual(shared["job_chain"]["status"], "not_applicable")
        discrete = deepcopy(rules)
        discrete["discrete"]["reservation"] = "parallel_servers"
        self.assertEqual(evaluate(inst, discrete)["discrete_load"]["status"], "not_applicable")
        self.assertEqual(evaluate(inst, rules)["batch_load_15min"]["status"], "not_applicable")

    def test_both_appendix_upper_bounds(self):
        for name, ub in (("appendix-a-trip", 732), ("appendix-a-units", 760)):
            instance, rules = inputs(name)
            witness = read(CASES / name / "schedule.json")
            self.assertEqual(ub, valid_witness(self.referee, self.validators, instance, rules, witness))
            for bound in evaluate(instance, rules).values():
                self.assertEqual(bound["status"], "ok")
                self.assertLessEqual(bound["ticks"], ub)


if __name__ == "__main__":
    unittest.main()
