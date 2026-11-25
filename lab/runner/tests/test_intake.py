import json
from pathlib import Path
import unittest

from lab.runner.intake import intake


EXAMPLES = Path(__file__).resolve().parents[3] / "spec" / "schema-v3" / "examples"


def read(path):
    return json.loads(path.read_bytes())


class FrozenIntakeTests(unittest.TestCase):
    def test_all_published_protocol_vectors(self):
        vectors = read(EXAMPLES / "protocol-vectors.json")
        self.assertEqual(len({v["name"] for v in vectors}), 14)
        for vector in vectors:
            with self.subTest(vector=vector["name"]):
                receipts, close, problems = intake(
                    "r-wp8-vector", 1, vector["events"], vector["protocol"], vector["close"]
                )
                expected = vector["expect"]
                self.assertEqual(
                    [[r["seq"], r["file"], r["status"], r["duplicate_of_seq"]] for r in receipts],
                    expected["receipts"],
                )
                self.assertEqual(close["within_tolerance"], expected["within_tolerance"])
                self.assertEqual([code for code, _ in problems], expected["problems"])
                self.assertEqual(close["tolerance_ms"], vector["protocol"]["close_tolerance_ms"])

    def test_full_attempt_chain_and_replay(self):
        base = EXAMPLES / "runtime" / "chain"
        manifest = read(base / "manifest.json")
        events = read(base / "events.json")
        protocol = read(base / "protocol.json")
        trigger = read(base / "close-input.json")
        expected = [read(f) for f in sorted(base.glob("receipt-*.json"))]
        self.assertEqual(len(expected), 5)
        for persisted in (events, events + events):
            with self.subTest(captures=len(persisted)):
                receipts, close, problems = intake(
                    manifest["run_id"], manifest["attempt"], persisted, protocol, trigger
                )
                self.assertEqual(receipts, expected)
                self.assertEqual(close, read(base / "attempt-close.json"))
                self.assertEqual(problems, [])
