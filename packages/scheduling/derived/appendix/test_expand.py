import importlib.util, unittest
from pathlib import Path

from packages.scheduling.derived.appendix.expand import instance, route_ops

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location("ding_m0_ref_t", ROOT / "spec/schema-v3/ding_m0_ref.py")
R = importlib.util.module_from_spec(spec); spec.loader.exec_module(R)
BASE = R.strict_loads((ROOT / "spec/schema-v3/examples/cases/appendix-a-units/instance.json").read_bytes())


class ER1(unittest.TestCase):
    def test_q3_reproduces_the_published_instance_byte_for_byte(self):
        self.assertEqual(R.jcs(instance(BASE, [3])), R.jcs(BASE))
        self.assertEqual(R.digest(instance(BASE, [3])), R.digest(BASE))

    def test_lengths(self):
        self.assertEqual([len(route_ops(q)) for q in range(1, 7)], [29, 35, 41, 47, 53, 59])

    def test_lot_level_operations_do_not_depend_on_q(self):
        for q in (1, 4):
            self.assertEqual(sum(1 for m, p in route_ops(q) if m == "M8"), 1)
            self.assertEqual(sum(1 for m, p in route_ops(q) if m in ("M6", "M7")), 2)

    def test_every_expansion_registers_under_the_appendix_rules(self):
        V = R.load_validators(ROOT / "spec/schema-v3/schemas")
        rules = R.strict_loads((ROOT / "spec/schema-v3/examples/cases/appendix-a-units/rules.json").read_bytes())
        for qs in ([1], [2], [4], [6], [1, 2, 3]):
            self.assertEqual(R.register(instance(BASE, qs), rules, V), [], qs)


if __name__ == "__main__":
    unittest.main()
