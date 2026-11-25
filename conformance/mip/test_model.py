"""Hand-derived cases, independent of other scheduling implementations."""

import json
from pathlib import Path
import unittest

from .model import solve

RULES = (Path(__file__).resolve().parents[2] /
         "spec/schema-v3/examples/runtime/chain/rules.json")


def problem(routes, *, cap=2, layout="cross", times=None):
    machines = [dict(id="Q", kind="buffer", capacity_lots=len(routes)),
                dict(id="A", kind="discrete"), dict(id="B", kind="batch", layout=layout, capacity=cap),
                dict(id="D", kind="discrete")]
    jobs = []
    for j, (qty, recipe) in enumerate(routes):
        ops = [dict(id=f"O{j}.{k}", machine=m, p=length) for k, (m, length) in enumerate(recipe)]
        jobs.append(dict(id=f"J{j}", qty=qty, route=ops))
    matrix = times or [[int(i != j) for i in range(4)] for j in range(4)]
    return dict(schema="fsp-bpm-lb-t/instance@3", time_unit="0.1min", machines=machines,
                jobs=jobs, robot=dict(id="Robot", home="Q"),
                transport=dict(order=["Q", "A", "B", "D"], matrix=matrix))


def run(inst, mode="per_trip", unload="none", upper=None):
    rules = json.loads(RULES.read_bytes())
    rules["transport_time"] = mode
    rules["batch"]["virtual"]["unload"] = unload
    return solve(inst, rules, 3, upper)


class ModelTest(unittest.TestCase):
    def test_terminal_virtual_cleanup_and_timing(self):
        inst = problem([(3, [("B", 4)])], cap=4)
        for mode, cost in [("per_trip", 6), ("per_unit_at_batch", 8)]:
            for unload in ("none", "trip_to_supply"):
                with self.subTest(mode=mode, unload=unload):
                    r = run(inst, mode, unload)
                    self.assertEqual((r["status"], r["lower_bound"], r["objective"]),
                                     ("optimal", cost, cost))
                    outs = [t for t in r["schedule"]["transports"] if t["purpose"] == "balance_out"]
                    self.assertEqual(len(outs), int(unload == "trip_to_supply"))
                    if outs:
                        self.assertGreater(outs[0]["end"], cost)

    def test_unblock_shortcut_and_same_discrete_handoff(self):
        # Transfer A->D takes 9, A->Q->D takes 2. Consecutive A ops stay in place.
        inst = problem([(1, [("A", 1), ("A", 1), ("D", 1)])],
                       times=[[0,1,1,1],[1,0,1,9],[1,1,0,1],[1,1,1,0]])
        r = run(inst)
        self.assertEqual((r["status"], r["objective"]), ("optimal", 6))
        self.assertEqual([t["after_op"] for t in r["schedule"]["transports"]
                          if t["purpose"] == "unblock" and t["after_op"] != "O0.2"], ["O0.1"])

    def test_no_in_place_batch_handoff(self):
        inst = problem([(2, [("B", 1), ("B", 1)])])
        r = run(inst)
        self.assertEqual((r["status"], r["objective"]), ("optimal", 5))
        self.assertEqual(len(r["schedule"]["batches"]), 2)

    def test_circle_requires_combining_jobs(self):
        # At capacity 3 a real singleton cannot be balanced; total 2 + 1 virtual
        # or a single group of 3 real members is feasible.
        inst = problem([(1, [("B", p)]) for p in (1,2,4)], cap=3, layout="circle")
        r = run(inst)
        self.assertEqual((r["status"], r["objective"], r["seed_source"]), ("optimal", 7, None))
        self.assertEqual(len(r["schedule"]["virtual_units"]), 0)
        self.assertEqual(r["schedule"]["batches"][0]["end"]-r["schedule"]["batches"][0]["start"], 4)

    def test_unbalanceable_instance(self):
        r = run(problem([(1, [("B", 2)])], cap=1))
        self.assertEqual((r["status"], r["schedule"]), ("infeasible", None))

    def test_zero_makespan_without_transport(self):
        r = run(problem([(1, [("Q", 0)]), (1, [("Q", 0), ("Q", 0)])]))
        self.assertEqual((r["status"], r["lower_bound"], r["objective"]), ("optimal", 0, 0))
        self.assertEqual(r["schedule"]["transports"], [])

    def test_mandatory_cleanup_must_fit_last_legal_tick(self):
        last_tick = 2**31 - 1
        inst = problem([(1, [("B", last_tick - 2)])], cap=2)
        # Loading the real lot and the virtual unit needs exactly two ticks.
        without_return = run(inst, unload="none")
        self.assertEqual((without_return["status"], without_return["objective"]),
                         ("optimal", last_tick))
        with_return = run(inst, unload="trip_to_supply")
        self.assertEqual((with_return["status"], with_return["schedule"]), ("infeasible", None))

    def test_recompute_invalid_seed_and_id_collisions(self):
        inst = problem([(1, [("Q", 0), ("A", 1)]), (1, [("A", 1)])])
        inst["jobs"][0]["id"] = "Mip1"
        witness = run(inst)["schedule"]
        witness["claimed_objective"] = 0
        for row in witness["processes"]:
            row["end"] = 0
        r = run(inst, upper=witness)
        self.assertEqual((r["status"], r["objective"]), ("optimal", 5))
        self.assertEqual(r["seed_source"], "serial")
        self.assertTrue(all(t["id"] != "Mip1" for t in r["schedule"]["transports"]))


if __name__ == "__main__":
    unittest.main()
