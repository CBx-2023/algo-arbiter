"""R-WP9. Independent acceptance assertions; a red test is an unfixed finding.

Only frozen synthetic candidates, disposable L0 and the public service/Store APIs.
No live solver or external service is used. See docs/discussion/r12-codex-wp9.md.
"""
from copy import deepcopy
import hashlib
import hmac
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import unittest

from lab.ledger import Ledger
from lab.notes import load_sapper, note_key, publish_notes
from lab.referee import BindingError, Referee, RefereeError


ROOT = Path(__file__).resolve().parents[2]
CHAIN = ROOT / "spec/schema-v3/examples/runtime/chain"
SAPPER = Path(os.environ.get("WP9_REVIEW_SAPPER", ROOT / "deps/sapper/lib/sapper.py"))


def load(name):
    return json.loads((CHAIN / name).read_bytes())


def canon(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def digest(value):
    return "sha256:" + hashlib.sha256(canon(value)).hexdigest()


def project_worker(l0, graph, source, start, results):
    store = load_sapper(source)
    ledger = Ledger(l0 / "ledger")
    start.wait(10)
    results.put(publish_notes(ledger, l0, graph, store))


class Chain(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.l0 = Path(tmp.name)
        self.svc = Referee(self.l0)
        self.inst = load("instance.json")
        self.rules = load("rules.json")
        self.manifest = load("manifest.json")
        self.manifest["protocol"] = load("protocol.json")
        self.receipts = [load(f"receipt-{n}.json") for n in range(1, 6)]
        self.close = load("attempt-close.json")
        for candidate in (CHAIN / "candidates").glob("*.json"):
            self.svc.ledger.put(candidate.read_bytes())

    def register(self):
        m = self.manifest
        self.svc.ledger.append("manifests", m, f"{m['run_id']}/{m['attempt']}")
        self.svc.ledger.append("attempt-close", self.close, f"{m['run_id']}/{m['attempt']}")
        for receipt in self.receipts:
            self.svc.ledger.append(
                "receipts", receipt, f"{m['run_id']}/{m['attempt']}/{receipt['capture_id']}"
            )

    def judge(self, receipt, **kwargs):
        return self.svc.judge_receipt(self.inst, self.rules, receipt, self.manifest, **kwargs)

    def publish(self):
        self.register()
        for receipt in self.receipts:
            if receipt["status"] == "accepted":
                self.svc.publish_verdict(self.judge(receipt))

    def test_signature_covers_identity_metadata_payload_and_survives_restart(self):
        self.register()
        v = self.judge(self.receipts[2])
        unsigned = deepcopy(v)
        signature = unsigned["receipt"].pop("sig")
        # Use ONLY the private, random key just created inside this test's tmp.
        key = (self.l0 / "keys/referee.key").read_bytes()
        self.assertEqual(len(key), 32)
        self.assertTrue(hmac.compare_digest(signature, hmac.new(key, canon(unsigned), hashlib.sha256).hexdigest()))
        self.assertTrue(Referee(self.l0).verify_signature(v))
        mutations = [("run_id", "different-run"), ("objective", 25), ("manifest", digest({}))]
        for field, value in mutations:
            with self.subTest(field=field):
                changed = deepcopy(v)
                changed[field] = value
                self.assertFalse(self.svc.verify_signature(changed))
        for field in ("signer", "key_id", "alg", "covers"):
            with self.subTest(field=field):
                changed = deepcopy(v)
                changed["receipt"][field] += "-stale"
                self.assertFalse(self.svc.verify_signature(changed))

    def test_incomplete_key_is_rejected_on_reopen(self):
        # A crash may leave a truncated, private file. Do not export or use its bytes.
        (self.l0 / "keys/referee.key").write_bytes(b"")
        with self.assertRaises((RefereeError, OSError)):
            Referee(self.l0)

    def test_signed_publication_requires_runner_receipt(self):
        # Candidate exists in CAS, but this attempt has never been registered/receipted.
        self.assertEqual(self.svc.ledger.records("receipts"), [])
        with self.assertRaises(RefereeError):
            self.svc.publish_verdict(self.judge(self.receipts[2]))

    def test_sealed_checker_mismatch_is_rejected(self):
        self.manifest["checker"] = digest({"version": "different checker"})
        self.register()
        with self.assertRaises(RefereeError):
            self.judge(self.receipts[2])

    def test_accepted_raw_limit_and_canonical_come_from_distinct_bytes(self):
        # Referee unit boundary: trust the registered synthetic receipt, then apply the
        # immutable limit in this fixture's manifest. All three byte strings encode
        # the same solution. The fixture deliberately includes an oversize accepted
        # receipt to verify the referee independently enforces the cap.
        limit = 1024
        original = self.svc.ledger.get(self.receipts[2]["raw_sha256"])
        self.assertLess(len(original), limit)
        at_limit = original.ljust(limit, b" ")
        self.manifest["protocol"]["max_candidate_bytes"] = limit
        for ix, payload in [(4, at_limit), (0, at_limit + b"\n")]:
            self.receipts[ix].update(raw_sha256=self.svc.ledger.put(payload),
                                     bytes=len(payload), bytes_read=len(payload))
        self.register()
        v3, v5 = [self.judge(self.receipts[n]) for n in (2, 4)]
        self.assertNotEqual(v3["schedule_raw"], v5["schedule_raw"])
        self.assertIsNotNone(v3["schedule_canonical"])
        self.assertEqual(v3["schedule_canonical"], v5["schedule_canonical"])
        self.assertEqual([v3["objective"], v5["objective"]], [24, 24])
        exceeds = self.judge(self.receipts[0])
        self.assertEqual((exceeds["status"], exceeds["schedule_canonical"]), ("resource_limit", None))
        self.assertEqual([x["code"] for x in exceeds["violations"]], ["R.bytes"])
        self.assertEqual(exceeds["schedule_raw"], self.receipts[0]["raw_sha256"])
        self.assertEqual(exceeds["manifest"], digest(self.manifest))

    def test_atomic_outbox_conflict_publishes_no_other_half(self):
        self.register()
        v = self.judge(self.receipts[2])
        self.svc.ledger.append("note-outbox", {"state": "prior"}, "note/" + self.svc.verdict_key(v))
        self.assertEqual(self.svc.publish_verdict(v), ["conflict", "conflict"])
        self.assertEqual(self.svc.ledger.records("verdicts"), [])
        self.assertEqual(self.svc.ledger.records("note-outbox"), [{"state": "prior"}])

    def test_selection_obeys_sealed_rule(self):
        self.publish()
        # Both published candidates have a recomputed objective of 24.
        # A mistaken API selection argument must not silently change the predeclared winner.
        with self.assertRaises(RefereeError):
            self.svc.select_and_publish(self.receipts, self.close, self.manifest, "last_valid_before_deadline")

    def test_selection_rejects_close_from_different_snapshot(self):
        self.publish()
        other = dict(self.close, snapshot_id="different-snapshot")
        with self.assertRaises(RefereeError):
            self.svc.select_and_publish(self.receipts, other, self.manifest, "best_valid_before_deadline")

    def test_graph_projection_only_carries_receipt_information(self):
        self.publish()
        sap = load_sapper(SAPPER)
        root = self.l0 / "graph"
        sap.Store(root).init("review", "projection contract")
        publish_notes(self.svc.ledger, self.l0, root, sap)
        for fact in sap.Store(root).list_facts():
            if fact.get("kind") == "note":
                self.assertNotIn("lab.objective", fact["data"])
                self.assertNotIn("objective ", fact["description"])

    def test_binding_diagnostic_precedes_publication(self):
        self.publish()
        copy_receipts = deepcopy(self.receipts)
        copy_receipts[2]["raw_sha256"] = copy_receipts[4]["raw_sha256"]
        with self.assertRaises(BindingError):
            self.svc.select_and_publish(copy_receipts, self.close, self.manifest, "best_valid_before_deadline")
        self.assertEqual(self.svc.ledger.records("selections"), [])

    def test_note_workers_recover_one_graph_concurrently(self):
        self.assertTrue(SAPPER.is_file(), "set WP9_REVIEW_SAPPER to the pinned Store source")
        sap = load_sapper(SAPPER)
        graph = self.l0 / "graph"
        sap.Store(graph).init("review", "projection test")
        self.publish()
        outbox = self.svc.ledger.records("note-outbox")
        with self.assertRaises(RuntimeError):
            publish_notes(self.svc.ledger, self.l0, graph, sap, _crash_after_fact=note_key(outbox[0]))
        ctx = multiprocessing.get_context("spawn")
        start, results = ctx.Event(), ctx.Queue()
        try:
            ps = [ctx.Process(target=project_worker, args=(self.l0, graph, SAPPER, start, results))
                  for _ in range(2)]
            for worker in ps:
                worker.start()
            start.set()
            for worker in ps:
                worker.join(20)
                self.assertEqual(worker.exitcode, 0)
            summary = [results.get(timeout=2) for _ in ps]
            self.assertEqual(sum(written for written, _ in summary), 2)
        finally:
            results.close()
            results.join_thread()
        notes = [f for f in sap.Store(graph).list_facts() if f.get("kind") == "note"]
        self.assertEqual(len(notes), 3)
        self.assertEqual(len({f["data"]["lab.note_key"] for f in notes}), 3)
        self.assertEqual(len(self.svc.ledger.records("note-published")), 3)

    def test_rebuild_into_restored_empty_graph(self):
        self.assertTrue(SAPPER.is_file(), "set WP9_REVIEW_SAPPER to the pinned Store source")
        sap = load_sapper(SAPPER)
        self.publish()
        for name in ("graph-original", "graph-restored"):
            root = self.l0 / name
            sap.Store(root).init("review", "projection test")
            publish_notes(self.svc.ledger, self.l0, root, sap)
            self.assertEqual(len([n for n in sap.Store(root).list_facts() if n.get("kind")=="note"]), 3)
