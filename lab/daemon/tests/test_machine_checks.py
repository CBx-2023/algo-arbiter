"""The auditor receives a result for every declared check, including missing evidence."""
import json
import unittest

from lab.daemon import checks
from lab.daemon.catalogs import PACKAGE


def criterion(predicate, threshold=None, *, checker=checks.DING, obj="final_freeze"):
    return {"checker_id": checker[0], "version": checker[1], "object": obj,
            "predicate": predicate, "threshold": threshold}


class MachineChecksTest(unittest.TestCase):
    def test_all_valid_and_threshold_use_every_run_and_expose_coverage(self):
        defs = [criterion("all_required_verdicts_valid", True), criterion("objective_at_most", 10)]
        key = {"catalog": "C", "instance": "I", "rules": "R"}
        row = dict(key, dev_run_id="one", verdict_digest="v1", verdict="valid", objective=10)
        cover = {"required": [key], "missing": [], "unknown_catalogs": [], "covered": [key]}
        def assessment(runs, scope=cover):
            return checks.evaluate(defs, "final_freeze", coverage=scope, runs=runs)
        self.assertEqual(assessment([row])["summary"], "passed")
        high = dict(row, dev_run_id="two", objective=11)
        result = assessment([row, high])
        self.assertEqual([r["status"] for r in result["results"]], ["passed", "failed"])
        self.assertEqual(result["results"][1]["violating_dev_run_ids"], ["two"])
        invalid = dict(row, verdict="infeasible", objective=None)
        self.assertEqual([r["status"] for r in assessment([invalid])["results"]], ["failed", "failed"])
        self.assertEqual(assessment([row], dict(cover, missing=[{"instance":"another"}]))["summary"], "missing")
        self.assertEqual(assessment([], dict(cover, required=[], covered=[]))["summary"], "missing")
        self.assertEqual(assessment([row, dict(high, verdict_digest=None)])["summary"], "missing")

    def test_partial_catalog_and_unknown_input_stay_visible(self):
        tiny = json.loads((PACKAGE / "releases.lock.json").read_bytes())["releases"]["tiny-v1.1"]["catalog"]
        case = json.loads((PACKAGE / tiny["path"]).read_bytes())["entries"][0]
        inputs = [{"kind": "dataset", "digest": tiny["sha256"]}, {"kind": "dataset", "digest": "unregistered"}]
        one = {"catalog": tiny["sha256"], "instance": case["instance"]["sha256"], "rules": case["rules"]["sha256"],
               "verdict_digest": "fixture"}
        scope = checks.coverage(inputs, [one])
        self.assertEqual([len(scope[k]) for k in ("required", "covered", "missing")], [6, 1, 5])
        self.assertEqual(scope["unknown_catalogs"], ["unregistered"])

    def test_registered_receipts_objects_versions_and_review_principal(self):
        receipt = criterion("receipt_exists", checker=checks.RECEIPT, obj="report")
        unknown = criterion("objective_at_most", 7, checker=("ding-m0-ref", "unregistered"))
        result = checks.evaluate([receipt, unknown], "final_freeze")
        self.assertEqual([r["status"] for r in result["results"]], ["missing", "unsupported"])
        self.assertEqual(checks.evaluate([receipt], "report")["summary"], "passed")
        review = criterion("review_signed_by_other_principal", checker=checks.RECEIPT, obj="review")
        def status(a, b):
            return checks.evaluate([review], "review", reviewer=a, deliverer=b)["summary"]
        self.assertEqual(status("auditor", "worker"), "passed")
        self.assertEqual(status("same", "same"), "failed")
        self.assertEqual(status(None, "worker"), "missing")
        self.assertEqual(checks.evaluate([], "review")["summary"], "none_requested")
