import json, shutil, tempfile, unittest
from pathlib import Path

from lab.notes import ProjectionError, load_sapper, note_key, publish_notes
from lab.referee import Referee

SPEC = Path(__file__).resolve().parents[2] / "spec" / "schema-v3"
CH = SPEC / "examples" / "runtime" / "chain"
rd = lambda p: json.loads(Path(p).read_text())


class NotesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.l0 = self.tmp / "l0"; self.l0.mkdir()
        self.ref = Referee(self.l0)
        R = self.ref.ref
        inst, rules, man = rd(CH / "instance.json"), rd(CH / "rules.json"), rd(CH / "manifest.json")
        receipts, close_rec, _ = R.intake(man["run_id"], man["attempt"], rd(CH / "events.json"), rd(CH / "protocol.json"), rd(CH / "close-input.json"))
        for f in (CH / "candidates").glob("*.json"):
            self.ref.ledger.put(f.read_bytes())
        L, k = self.ref.ledger, f"{man['run_id']}/{man['attempt']}"
        L.put(R.jcs(rd(CH / "protocol.json"))); L.append("manifests", man, k); L.append("attempt-close", close_rec, k)
        for r in receipts:
            L.append("receipts", r, f"{k}/{r['capture_id']}")
        for r in receipts:
            if r["status"] == "accepted":
                self.ref.publish_verdict(self.ref.judge_receipt(inst, rules, r, man))
        self.sap = load_sapper()
        self.store_root = self.tmp / "graph"; self.store_root.mkdir()
        self.sap.Store(self.store_root).init("lab-test", "notes adapter test")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def notes(self):
        return [f for f in self.sap.Store(self.store_root).list_facts() if f.get("kind") == "note"]

    def test_idempotent(self):
        self.assertEqual(publish_notes(self.ref.ledger, self.l0, self.store_root, self.sap), (3, 0))
        self.assertEqual(publish_notes(self.ref.ledger, self.l0, self.store_root, self.sap), (0, 3))
        self.assertEqual(len(self.notes()), 3)
        self.assertEqual(len(self.ref.ledger.records("note-published")), 3)

    def test_crash_between_fact_and_ledger_heals_without_duplicates(self):
        second = note_key(self.ref.ledger.records("note-outbox")[1])
        with self.assertRaises(RuntimeError):
            publish_notes(self.ref.ledger, self.l0, self.store_root, self.sap, _crash_after_fact=second)
        self.assertEqual((len(self.notes()), len(self.ref.ledger.records("note-published"))), (2, 1))
        written, present = publish_notes(self.ref.ledger, self.l0, self.store_root, self.sap)
        self.assertEqual((written, present), (1, 2))
        self.assertEqual(len(self.notes()), 3)
        self.assertEqual(len({(f["data"] or {})["lab.note_key"] for f in self.notes()}), 3)

    def test_note_carries_identity_and_receipt_digest_only(self):
        publish_notes(self.ref.ledger, self.l0, self.store_root, self.sap)
        by_seq = {int(f["data"]["lab.seq"]): f for f in self.notes()}
        for seq, v in self.ref.published_verdicts("r-demo-chain", 1).items():
            f = by_seq[seq]
            self.assertEqual(f["data"]["lab.verdict"], self.ref.ref.digest(v))
            self.assertEqual(set(f["data"]), {"lab.note_key", "lab.run_id", "lab.attempt", "lab.seq", "lab.verdict"})
            self.assertNotIn("objective", f["description"]); self.assertNotIn(str(v["status"]), f["description"])

    def test_rebuild_into_a_new_or_restored_empty_graph(self):
        publish_notes(self.ref.ledger, self.l0, self.store_root, self.sap)
        for name in ("restored-a", "restored-b"):
            root = self.tmp / name; root.mkdir()
            self.sap.Store(root).init("lab-test", "restored graph")
            self.assertEqual(publish_notes(self.ref.ledger, self.l0, root, self.sap), (3, 0))
            self.assertEqual(len([f for f in self.sap.Store(root).list_facts() if f.get("kind") == "note"]), 3)
        self.assertEqual(len(self.ref.ledger.records("note-published")), 9)       # 3 notes x 3 graphs

    def test_mismatched_note_in_graph_is_reported(self):
        publish_notes(self.ref.ledger, self.l0, self.store_root, self.sap)
        fact = self.notes()[0]
        path = self.sap.Store(self.store_root).facts_dir / f"{fact['id']}.json"
        d = json.loads(path.read_text()); d["data"]["lab.verdict"] = "sha256:" + "0" * 64
        path.write_text(json.dumps(d))
        with self.assertRaises(ProjectionError):
            publish_notes(self.ref.ledger, self.l0, self.store_root, self.sap)

    def test_restored_legacy_note_with_a_score_is_refused(self):
        root = self.tmp / "legacy"; root.mkdir(); self.sap.Store(root).init("lab-test", "legacy graph")
        note = self.ref.ledger.records("note-outbox")[0]
        data = {"lab.note_key": note_key(note), "lab.run_id": note["run_id"], "lab.attempt": note["attempt"],
                "lab.seq": note["candidate_seq"], "lab.verdict": note["verdict"], "lab.status": "valid", "lab.objective": "24"}
        self.sap.Store(root).add_fact(description="verdict valid objective 24", creator="lab-referee", kind="note", data=data)
        with self.assertRaises(ProjectionError):
            publish_notes(self.ref.ledger, self.l0, root, self.sap)
        self.assertNotIn(note_key(note), [r["note"] for r in self.ref.ledger.records("note-published")])

    def test_same_path_recreated_within_the_same_second_is_a_new_graph(self):
        import shutil
        from lab.notes import graph_identity
        root = self.tmp / "same-path"
        identities = []
        for _ in range(2):                                    # delete + re-init at the same path, back to back
            if root.exists():
                shutil.rmtree(root)
            root.mkdir(); self.sap.Store(root).init("lab-test", "same path")
            self.assertEqual(publish_notes(self.ref.ledger, self.l0, root, self.sap), (3, 0))
            identities.append(graph_identity(self.sap.Store(root)))
        self.assertNotEqual(identities[0], identities[1])
        logged = [r for r in self.ref.ledger.records("note-published") if r["graph"] in identities]
        self.assertEqual(len(logged), 6)                       # both instances fully logged

if __name__ == "__main__":
    unittest.main()
