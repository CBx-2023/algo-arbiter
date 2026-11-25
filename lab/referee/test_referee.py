import json, os, shutil, stat, tempfile, unittest
from pathlib import Path

from lab.referee import BindingError, Referee, RefereeError

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "spec" / "schema-v3"
CH = SPEC / "examples" / "runtime" / "chain"
CASES = SPEC / "examples" / "cases"


def rd(p):
    return json.loads(Path(p).read_text())


class RefereeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.ref = Referee(self.tmp)
        self.R = self.ref.ref                      # the frozen reference module, used only to drive intake in tests

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # chain: same inputs as the published fixture -> same judgements, same winner
    def _chain(self):
        inst, rules, manifest = rd(CH / "instance.json"), rd(CH / "rules.json"), rd(CH / "manifest.json")
        receipts, close_rec, problems = self.R.intake(manifest["run_id"], manifest["attempt"], rd(CH / "events.json"),
                                                      rd(CH / "protocol.json"), rd(CH / "close-input.json"))
        self.assertEqual(problems, [])
        for f in (CH / "candidates").glob("*.json"):
            self.ref.ledger.put(f.read_bytes())
        return inst, rules, manifest, receipts, close_rec

    def test_chain_judgements_match_published_fixture(self):
        inst, rules, manifest, receipts, close_rec = self._chain()
        for r in receipts:
            if r["status"] != "accepted":
                continue
            v = self.ref.judge_receipt(inst, rules, r, manifest)
            pub = rd(CH / f"verdict-{r['seq']}.json")
            for k in ("run_id", "attempt", "candidate_seq", "manifest", "instance", "rules", "checker", "schedule_raw",
                      "schedule_canonical", "status", "objective", "claimed_objective", "objective_matches_claim", "violations"):
                self.assertEqual(v[k], pub[k], (r["seq"], k))
            self.assertEqual(self.ref.publish_verdict(v), ["new", "new"])
        sel, st = self.ref.select_and_publish(receipts, close_rec, manifest, "best_valid_before_deadline")
        pub = rd(CH / "selection.json")
        self.assertEqual((sel["outcome"], sel["selected_seq"], sel["close"]), (pub["outcome"], pub["selected_seq"], pub["close"]))
        self.assertEqual([c["status"] for c in sel["candidates"]], [c["status"] for c in pub["candidates"]])
        self.assertEqual(st, "new")
        self.assertEqual(len(self.ref.ledger.records("note-outbox")), 3)

    def test_publication_is_idempotent_across_restart(self):
        inst, rules, manifest, receipts, _ = self._chain()
        r = next(x for x in receipts if x["status"] == "accepted")
        v1 = self.ref.judge_receipt(inst, rules, r, manifest)
        self.assertEqual(self.ref.publish_verdict(v1), ["new", "new"])
        self.assertEqual(self.ref.publish_verdict(v1), ["existing", "existing"])
        again = Referee(self.tmp)                                # restart: same L0, same key
        v2 = again.judge_receipt(inst, rules, r, manifest)
        self.assertEqual(v1, v2)                                 # deterministic, including the signature
        self.assertEqual(again.publish_verdict(v2), ["existing", "existing"])

    def test_misbound_receipts_publish_no_selection(self):
        inst, rules, manifest, receipts, close_rec = self._chain()
        for r in receipts:
            if r["status"] == "accepted":
                self.ref.publish_verdict(self.ref.judge_receipt(inst, rules, r, manifest))
        acc = [r for r in receipts if r["status"] == "accepted"]
        bad = [dict(r) for r in receipts]
        i, j = receipts.index(acc[0]), receipts.index(acc[1])
        bad[i]["raw_sha256"], bad[j]["raw_sha256"] = acc[1]["raw_sha256"], acc[0]["raw_sha256"]   # wire seq 1 and seq 3 crosswise
        with self.assertRaises(BindingError):
            self.ref.select_and_publish(bad, close_rec, manifest, "best_valid_before_deadline")
        self.assertEqual(self.ref.ledger.records("selections"), [])

    def test_signature_key_and_tamper(self):
        inst, rules, manifest, receipts, _ = self._chain()
        v = self.ref.judge_receipt(inst, rules, next(x for x in receipts if x["status"] == "accepted"), manifest)
        self.assertTrue(self.ref.verify_signature(v))
        t = json.loads(json.dumps(v)); t["violations"] = []; t["status"] = "valid"
        self.assertFalse(self.ref.verify_signature(t))
        with self.assertRaises(RefereeError):
            self.ref.publish_verdict(t)
        key = Path(self.tmp) / "keys" / "referee.key"
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(key.parent.stat().st_mode), 0o700)

    def test_refuses_unaccepted_or_mismatched_inputs(self):
        inst, rules, manifest, receipts, _ = self._chain()
        dup = next(x for x in receipts if x["status"] == "duplicate")
        with self.assertRaises(RefereeError):
            self.ref.judge_receipt(inst, rules, dup, manifest)
        acc = next(x for x in receipts if x["status"] == "accepted")
        with self.assertRaises(RefereeError):
            self.ref.judge_receipt(inst, rules, acc, dict(manifest, rules="sha256:" + "0" * 64))
        with self.assertRaises(RefereeError):
            self.ref.judge_receipt(inst, rules, dict(acc, attempt=2), manifest)

    def test_oversize_candidate_is_resource_limit(self):
        inst, rules, manifest, receipts, _ = self._chain()
        acc = next(x for x in receipts if x["status"] == "accepted")
        v = self.ref.judge_receipt(inst, rules, acc, manifest, max_candidate_bytes=64)
        self.assertEqual((v["status"], v["schedule_canonical"], v["violations"][0]["code"]), ("resource_limit", None, "R.bytes"))

    def test_all_golden_cases_through_the_service(self):
        """Small batch: every published judge-stage golden goes through ledger CAS -> referee -> signed verdict."""
        n = 0
        for d in sorted(CASES.iterdir()):
            exp = rd(d / "expect.json")
            if exp["stage"] != "judge":
                continue
            inst, rules, raw = rd(d / "instance.json"), rd(d / "rules.json"), (d / "schedule.json").read_bytes()
            n += 1
            digest = self.ref.ledger.put(raw)
            manifest = {"run_id": "r-golden", "attempt": 1, "instance": self.R.digest(inst), "rules": self.R.digest(rules)}
            receipt = {"run_id": "r-golden", "attempt": 1, "seq": n, "status": "accepted", "raw_sha256": digest, "bytes": len(raw)}
            v = self.ref.judge_receipt(inst, rules, receipt, manifest)
            got = sorted(json.dumps({"code": x["code"], "refs": x["refs"], "resource": x.get("resource"), "window": x.get("window")}, sort_keys=True) for x in v["violations"])
            want = sorted(json.dumps({"code": x["code"], "refs": x["refs"], "resource": x.get("resource"), "window": x.get("window")}, sort_keys=True) for x in exp["violations_exact"])
            self.assertEqual((v["status"], v["objective"], v["objective_matches_claim"], got),
                             (exp["status"], exp["objective"], exp["objective_matches_claim"], want), d.name)
            self.assertEqual(self.ref.publish_verdict(v), ["new", "new"])
        self.assertEqual(n, 32)
        self.assertEqual(len(self.ref.ledger.records("verdicts")), 32)


if __name__ == "__main__":
    unittest.main()
