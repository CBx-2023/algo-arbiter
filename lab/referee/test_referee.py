import json, multiprocessing, os, shutil, stat, tempfile, unittest
from pathlib import Path

from lab.referee import BindingError, Referee, RefereeError, load_or_create_key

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
        self.register(manifest, receipts, close_rec, rd(CH / "protocol.json"), inst, rules)
        return inst, rules, manifest, receipts, close_rec

    def register(self, manifest, receipts, close_rec, protocol, inst, rules):
        """What the Runner (WP8) writes before the referee is asked anything."""
        L, k = self.ref.ledger, f"{manifest['run_id']}/{manifest['attempt']}"
        for obj in (protocol, inst, rules):
            L.put(self.R.jcs(obj))
        L.append("manifests", manifest, k)
        if close_rec is not None:
            L.append("attempt-close", close_rec, k)
        for r in receipts:
            L.append("receipts", r, f"{k}/{r['capture_id']}")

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

    def test_oversize_candidate_is_resource_limit_only_via_the_sealed_protocol(self):
        inst, rules, manifest, receipts, _ = self._chain()
        acc = next(x for x in receipts if x["status"] == "accepted")
        with self.assertRaises(TypeError):                                     # a caller cannot pick the limit
            self.ref.judge_receipt(inst, rules, acc, manifest, max_candidate_bytes=64)
        with self.assertRaises(TypeError):
            self.ref.judge_capture(manifest["run_id"], manifest["attempt"], acc["capture_id"], max_candidate_bytes=64)
        small = dict(rd(CH / "protocol.json"), max_candidate_bytes=64)          # an attempt SEALED with a small limit
        m2 = dict(manifest, run_id="r-small", protocol=self.R.digest(small))
        r2 = dict(acc, run_id="r-small")
        self.register(m2, [r2], None, small, inst, rules)
        v = self.ref.judge_capture("r-small", 1, r2["capture_id"])
        self.assertEqual((v["status"], v["schedule_canonical"], v["violations"][0]["code"]), ("resource_limit", None, "R.bytes"))

    def test_lost_identity_with_signing_history_is_never_recreated(self):
        inst, rules, manifest, receipts, _ = self._chain()
        acc = next(x for x in receipts if x["status"] == "accepted")
        self.ref.publish_verdict(self.ref.judge_receipt(inst, rules, acc, manifest))
        keys = Path(self.tmp) / "keys"; kid = (keys / "referee.key_id").read_bytes()
        (keys / "referee.key").unlink()
        with self.assertRaises(RefereeError):
            Referee(self.tmp)
        self.assertFalse((keys / "referee.key").exists()); self.assertEqual((keys / "referee.key_id").read_bytes(), kid)
        (keys / "referee.initialized").unlink(); (keys / "referee.key_id").unlink()   # backup lost everything but the ledger
        with self.assertRaises(RefereeError):
            Referee(self.tmp)
        self.assertFalse((keys / "referee.key").exists())

    def test_all_golden_cases_through_the_service(self):
        """Small batch: every published judge-stage golden goes through ledger CAS -> referee -> signed verdict."""
        n, protocol = 0, rd(CH / "protocol.json")
        for d in sorted(CASES.iterdir()):
            exp = rd(d / "expect.json")
            if exp["stage"] != "judge":
                continue
            inst, rules, raw = rd(d / "instance.json"), rd(d / "rules.json"), (d / "schedule.json").read_bytes()
            n += 1
            digest = self.ref.ledger.put(raw)
            run_id = f"r-golden-{n}"
            manifest = {"run_id": run_id, "attempt": 1, "instance": self.R.digest(inst), "rules": self.R.digest(rules),
                        "checker": self.ref.checker, "protocol": self.R.digest(protocol)}
            receipt = {"schema": "lab/candidate-receipt@3", "run_id": run_id, "attempt": 1, "seq": 1, "capture_id": "c1",
                       "file": "a.json", "basis": "live_capture", "captured_at_ms": 1795600001000, "status": "accepted",
                       "raw_sha256": digest, "bytes": len(raw), "bytes_read": len(raw), "duplicate_of_seq": None}
            self.register(manifest, [receipt], None, protocol, inst, rules)
            v = self.ref.judge_capture(run_id, 1, "c1")
            got = sorted(json.dumps({"code": x["code"], "refs": x["refs"], "resource": x.get("resource"), "window": x.get("window")}, sort_keys=True) for x in v["violations"])
            want = sorted(json.dumps({"code": x["code"], "refs": x["refs"], "resource": x.get("resource"), "window": x.get("window")}, sort_keys=True) for x in exp["violations_exact"])
            self.assertEqual((v["status"], v["objective"], v["objective_matches_claim"], got),
                             (exp["status"], exp["objective"], exp["objective_matches_claim"], want), d.name)
            self.assertEqual(self.ref.publish_verdict(v), ["new", "new"])
        self.assertEqual(n, 32)
        self.assertEqual(len(self.ref.ledger.records("verdicts")), 32)


    # ---------------------------------------------------------------- WP9b: authority, identity (R-WP9 findings)
    def test_production_entry_points_reproduce_the_fixture(self):
        inst, rules, manifest, receipts, close_rec = self._chain()
        for r in receipts:
            if r["status"] == "accepted":
                v = self.ref.judge_capture(manifest["run_id"], manifest["attempt"], r["capture_id"])
                self.assertEqual(v["objective"], rd(CH / f"verdict-{r['seq']}.json")["objective"])
                self.ref.publish_verdict(v)
        sel, st = self.ref.select_attempt(manifest["run_id"], manifest["attempt"])
        self.assertEqual((sel["outcome"], sel["selected_seq"], st), (rd(CH / "selection.json")["outcome"], rd(CH / "selection.json")["selected_seq"], "new"))
        self.assertEqual(self.ref.select_attempt(manifest["run_id"], manifest["attempt"])[1], "existing")

    def test_unregistered_or_foreign_inputs_are_refused(self):
        inst, rules, manifest, receipts, close_rec = self._chain()
        acc = next(x for x in receipts if x["status"] == "accepted")
        with self.assertRaises(RefereeError):                                   # receipt not as the Runner stored it
            self.ref.judge_receipt(inst, rules, dict(acc, bytes_read=acc["bytes_read"] - 1), manifest)
        fresh = Referee(tempfile.mkdtemp(dir=self.tmp))                          # empty L0: nothing sealed, nothing receipted
        fresh.ledger.put((CH / "candidates" / "a.json").read_bytes()) if (CH / "candidates" / "a.json").exists() else None
        with self.assertRaises(RefereeError):
            fresh.judge_receipt(inst, rules, acc, manifest)
        with self.assertRaises(RefereeError):
            self.ref.select_and_publish(receipts, close_rec, manifest, "last_valid_before_deadline")   # not the sealed rule
        with self.assertRaises(RefereeError):
            self.ref.select_and_publish(receipts, dict(close_rec, snapshot_id="other"), manifest, "best_valid_before_deadline")
        self.assertEqual(self.ref.ledger.records("selections"), [])

    def test_sealed_checker_must_be_this_referee(self):
        inst, rules, manifest, receipts, close_rec = self._chain()
        L = self.ref.ledger
        other = dict(manifest, run_id="r-other", checker="sha256:" + "1" * 64)
        r = dict(next(x for x in receipts if x["status"] == "accepted"), run_id="r-other")
        L.append("manifests", other, "r-other/1"); L.append("receipts", r, "r-other/1/" + r["capture_id"])
        with self.assertRaises(RefereeError):
            self.ref.judge_capture("r-other", 1, r["capture_id"])

    def test_signing_identity_is_complete_or_refused(self):
        keys = Path(self.tmp) / "keys"
        kid = (keys / "referee.key_id").read_text().strip()
        self.assertEqual(Referee(self.tmp).key_id, kid)                          # reopen: same identity
        for damage in ("empty", "short", "no_id", "world_readable"):
            with self.subTest(damage=damage):
                d = Path(tempfile.mkdtemp(dir=self.tmp)); load_or_create_key(d); k = d / "keys" / "referee.key"
                if damage == "empty": k.write_bytes(b"")
                if damage == "short": k.write_bytes(b"x" * 31)
                if damage == "no_id": (d / "keys" / "referee.key_id").unlink()
                if damage == "world_readable": os.chmod(k, 0o644)
                with self.assertRaises(RefereeError):
                    load_or_create_key(d)
        d = Path(tempfile.mkdtemp(dir=self.tmp)); load_or_create_key(d)        # crash before the key was published:
        (d / "keys" / "referee.key").unlink(); (d / "keys" / "referee.initialized").unlink()   # nothing signed yet,
        kid2, key2 = load_or_create_key(d)                                       # so initialization completes
        self.assertEqual(len(key2), 32)

    def test_concurrent_first_start_yields_one_identity(self):
        d = Path(tempfile.mkdtemp(dir=self.tmp))
        ctx = multiprocessing.get_context("spawn")
        with ctx.Pool(4) as pool:
            ids = pool.map(_first_start, [str(d)] * 4)
        self.assertEqual(len(set(ids)), 1)

    def test_conflicting_selection_is_not_returned_as_published(self):
        inst, rules, manifest, receipts, close_rec = self._chain()
        for r in receipts:
            if r["status"] == "accepted":
                self.ref.publish_verdict(self.ref.judge_receipt(inst, rules, r, manifest))
        key = f"{manifest['run_id']}/{manifest['attempt']}/{self.ref.checker}"
        self.ref.ledger.append("selections", {"stale": True}, key)
        with self.assertRaises(RefereeError):
            self.ref.select_attempt(manifest["run_id"], manifest["attempt"])


def _first_start(d):
    return load_or_create_key(Path(d))[0]


if __name__ == "__main__":
    unittest.main()
