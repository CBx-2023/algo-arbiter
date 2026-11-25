import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest

from lab.ledger import IntegrityError, Ledger

CHAIN = Path(__file__).resolve().parents[2] / "spec/schema-v3/examples/runtime/chain"
PUBLICATIONS = [("verdict", {"status": "valid"}, "r1"), ("note", {"verdict": "r1"}, "r1")]


class KilledWriter(Ledger):
    def _at(self, stage):
        if stage == self.fault:
            os.kill(os.getpid(), signal.SIGKILL)

    def _write_suffix(self, file, data):
        if self.fault == "partial_tail" and data:
            file.write(data[:len(data)//2])
            file.flush()
            os.fsync(file.fileno())
            os.kill(os.getpid(), signal.SIGKILL)
        super()._write_suffix(file, data)


def subprocess_writer(root, mode):
    return subprocess.Popen([sys.executable, "-m", "lab.ledger.test_ledger", str(root), mode],
                            cwd=Path(__file__).resolve().parents[2])


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "l0"
        self.db = Ledger(self.root)

    def test_raw_content_address_and_private_root(self):
        data = b'{  "x": 1 }\n'
        expected = "sha256:" + hashlib.sha256(data).hexdigest()
        self.assertEqual(self.db.put(data), expected)
        obj = self.root / "objects" / expected[7:]
        inode = obj.stat().st_ino
        self.assertEqual(self.db.put(data), expected)
        self.assertEqual(obj.stat().st_ino, inode)
        self.assertEqual(self.db.get(expected), data)
        self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)
        obj.write_bytes(data[:-1])
        with self.assertRaises(IntegrityError):
            self.db.get(expected)
        with self.assertRaises(IntegrityError):
            self.db.put(data)
        with self.assertRaises(ValueError):
            self.db.get("../bad")

    def test_batch_duplicate_and_conflict_do_not_publish_subset(self):
        self.assertEqual(self.db.append("s", {"k":1,"n":2}, "a"), "new")
        self.assertEqual(self.db.append("s", {"n":2,"k":1}, "a"), "existing")
        self.assertEqual(self.db.append_batch([("s", {"x":1}, "newkey"),("s", {}, "a")]),
                         ["conflict","conflict"])
        self.assertEqual(self.db.verify(), {"s":1})
        self.assertEqual(self.db.append_batch(PUBLICATIONS * 2), ["new","new","existing","existing"])
        with self.assertRaises(ValueError):
            self.db.append("../other", {}, "x")

    def test_real_chain_three_replays(self):
        batch = []
        for pattern,stream in [("receipt-*.json","receipts"),("verdict-*.json","verdicts"),
                               ("attempt-close.json","close"),("selection.json","selection")]:
            for f in sorted(CHAIN.glob(pattern)):
                batch.append((stream, json.loads(f.read_bytes()), f.stem))
        counts = {"receipts":5,"verdicts":3,"close":1,"selection":1}
        self.assertEqual(self.db.append_batch(batch), ["new"]*10)
        snapshot = {f.name:f.read_bytes() for f in self.db.streams.iterdir()}
        for _ in range(3):
            db = Ledger(self.root)
            self.assertEqual(db.append_batch(batch), ["existing"]*10)
            self.assertEqual(db.verify(), counts)
            self.assertEqual({f.name:f.read_bytes() for f in db.streams.iterdir()}, snapshot)
        self.assertEqual(db.records("selection"),[batch[-1][1]])

    def test_tamper_and_clean_tail_truncation_are_never_repaired(self):
        for fault in ("content","one_line","entire_stream","object","extra"):
            with self.subTest(fault=fault):
                db = Ledger(Path(self.tmp.name)/fault)
                db.append_batch([("s",{"v":1},"a"), ("s",{"v":2},"b")])
                f = db.streams/"s.jsonl"
                raw = f.read_bytes()
                if fault=="content":
                    f.write_bytes(raw.replace(b'"key":"a"',b'"key":"c"'))
                elif fault=="one_line":
                    f.write_bytes(raw.splitlines(keepends=True)[0])
                elif fault=="entire_stream":
                    f.unlink()
                elif fault=="object":
                    next(db.objects.iterdir()).unlink()
                else:
                    f.write_bytes(raw+b'{}\n')
                with self.assertRaises(IntegrityError):
                    Ledger(db.root)

    def test_multiprocess_idempotency(self):
        children = [subprocess_writer(self.root, f"race{i}") for i in range(6)]
        self.assertEqual([p.wait(timeout=60) for p in children], [0]*6)
        self.assertEqual(self.db.verify(), {"shared":1,"individual":6})

    def test_sigkill_twenty_times_per_boundary(self):
        # Use a new ledger per kill: do not accidentally test replay of an already completed append.
        for fault in ("object_durable","intent_committed","partial_tail","stream_durable:verdict","stream_durable:note"):
            for i in range(20):
                with self.subTest(fault=fault,trial=i):
                    db = Ledger(Path(self.tmp.name)/f"{fault}-{i}")
                    db.append("verdict", {"status":"prior"}, "prior")
                    child = subprocess_writer(db.root,fault)
                    self.assertEqual(child.wait(timeout=60),-signal.SIGKILL)
                    db = Ledger(db.root)
                    self.assertEqual(db.verify(), {"verdict":1} if fault=="object_durable"
                                     else {"verdict":2,"note":1})
                    want = "new" if fault=="object_durable" else "existing"
                    self.assertEqual(db.append_batch(PUBLICATIONS), [want,want])
                    self.assertEqual(db.append_batch(PUBLICATIONS), ["existing"]*2)
                    self.assertEqual(db.recover(), {"verdict":2,"note":1})
                    self.assertEqual(db.records("note"),[{"verdict":"r1"}])


if __name__ == "__main__":
    root,mode = sys.argv[1:]
    if mode.startswith("race"):
        db = Ledger(root)
        db.append_batch([("shared",{"x":1},"k"),("individual",{"id":mode},mode)])
    else:
        KilledWriter.fault = mode
        KilledWriter(root).append_batch(PUBLICATIONS)
