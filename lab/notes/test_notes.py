import json, shutil, tempfile, unittest
from pathlib import Path

from lab.notes import load_sapper, note_key, publish_notes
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

    def test_note_content_mirrors_the_signed_verdicts(self):
        publish_notes(self.ref.ledger, self.l0, self.store_root, self.sap)
        by_seq = {int(f["data"]["lab.seq"]): f["data"] for f in self.notes()}
        for seq, v in self.ref.published_verdicts("r-demo-chain", 1).items():
            d = by_seq[seq]
            self.assertEqual((d["lab.status"], d["lab.verdict"]), (v["status"], self.ref.ref.digest(v)))
            self.assertEqual(str(d["lab.objective"]), "" if v["objective"] is None else str(v["objective"]))


if __name__ == "__main__":
    unittest.main()
