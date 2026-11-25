import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from lab.runner import Runner
from lab.runner.intake import SPEC_DIR, frozen


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.runner = Runner(Path(tmp.name))
        case = SPEC_DIR / "examples/cases/g11-none"
        instance, rules = [
            json.loads((case / (n + ".json")).read_bytes())
            for n in ("instance", "rules")
        ]
        i, r = self.runner.register(instance, rules)
        self.spec = json.loads(
            (SPEC_DIR / "examples/runtime/runspec.json").read_bytes()
        )
        self.spec.update(instances=[i], rules=r)

    def test_replay_reuse_and_budget_conflict(self):
        original = self.runner.submit(self.spec)
        self.assertEqual(len(original["new"]), 3)
        self.assertEqual(original["errors"], [])
        self.assertEqual(self.runner.submit(self.spec)["reused"], original["new"])
        renamed = dict(self.spec, idempotency_key="another-job-key")
        self.assertEqual(self.runner.submit(renamed)["reused"], original["new"])
        changed = copy.deepcopy(self.spec)
        changed["budget"]["cpu_seconds"] += 1
        self.assertEqual(
            self.runner.submit(changed)["errors"][0][0], "P.idempotency_conflict"
        )
        self.assertEqual(len(self.runner.ledger.records("runs")), 3)
        self.assertEqual(len(self.runner.ledger.records("jobs")), 2)

    def test_last_child_collision_has_no_partial_effect(self):
        i = self.spec["instances"][0]
        rid = frozen.child_run_id(self.spec, i, self.spec["seeds"][-1])
        self.runner.ledger.append(
            "runs", {"run_id": rid, "derivation": "sha256:" + "f" * 64}, rid
        )
        self.assertEqual(
            self.runner.submit(self.spec)["errors"], [("P.run_id_collision", rid)]
        )
        self.assertEqual(self.runner.ledger.verify(), {"registered": 1, "runs": 1})

    def test_parent_scope_and_byte_limit(self):
        small = copy.deepcopy(self.spec)
        small["protocol"]["max_candidate_bytes"] = 1024
        self.assertEqual(self.runner.submit(small)["errors"][0][0], "P.protocol_bytes")
        other = dict(self.spec, rules="sha256:" + "e" * 64)
        self.assertEqual(
            self.runner.submit(other)["errors"][0][0], "P.instance_unregistered"
        )
        self.assertEqual(self.runner.ledger.verify(), {"registered": 1})
