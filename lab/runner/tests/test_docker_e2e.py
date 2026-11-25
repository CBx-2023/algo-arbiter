"""One real 3-second Docker run, followed by judging and selecting from the same L0."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from lab.referee.service import Referee
from lab.runner import Runner
from lab.runner.docker_backend import DockerBackend
from lab.runner.intake import frozen
from lab.sandbox import DEFAULT_SOLVER_IMAGE, DockerClient, ensure_solver_image


ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = ROOT / "spec/schema-v3/examples"
G11 = EXAMPLES / "cases/g11-none"
INTERVAL = 0.2


def candidate_names(attempt_dir):
    """Read the actual bind source, independent of DockerBackend's cached snapshot."""
    fd = os.open(
        attempt_dir / "output/candidates", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    )
    try:
        return tuple(
            sorted(
                n
                for n in os.listdir(fd)
                if n.startswith("cand_") and n.endswith(".json")
            )
        )
    finally:
        os.close(fd)


class ObservedRunner(Runner):
    def _at(self, stage):
        if stage != "freeze_durable":
            return
        (frozen_event,) = self.ledger.records("freeze-confirmations")
        folder = (
            self.root
            / "attempts"
            / frozen_event["run_id"]
            / str(frozen_event["attempt"])
        )
        cid = json.loads((folder / ".docker/state.json").read_bytes())["container_id"]
        client = DockerClient()

        def sample():
            return (
                client.inspect_container(cid)["State"]["Paused"],
                candidate_names(folder),
                self.ledger.records("receipts"),
            )

        before = sample()
        time.sleep(2 * INTERVAL + 0.05)
        self.freeze_observations = (before, sample())


class DockerEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ensure_solver_image(DEFAULT_SOLVER_IMAGE)

    def test_deadline_freeze_to_signed_verdict_and_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = ObservedRunner(tmp, backend=DockerBackend())
            ledger = runner.ledger
            schedule = (G11 / "schedule.json").read_bytes()
            instance, rules = [
                json.loads((G11 / name).read_bytes())
                for name in ("instance.json", "rules.json")
            ]
            iid, rid = runner.register(instance, rules)
            self.assertEqual(
                (iid, rid), (frozen.digest(instance), frozen.digest(rules))
            )
            self.assertEqual(
                (ledger.get(iid), ledger.get(rid)),
                (frozen.jcs(instance), frozen.jcs(rules)),
            )
            spec = json.loads((EXAMPLES / "runtime/runspec.json").read_bytes())
            spec.update(
                package=ledger.put(b'{"name":"wp8b-docker-smoke"}'),
                instances=[iid],
                rules=rid,
                seeds=[7],
                params={"interval_s": str(INTERVAL), "max_emit": 100},
                artifact={
                    "entry": ["python3", "/solver/toy_solver.py"],
                    "bundle": runner.bundle(
                        {"toy_solver.py": (ROOT / "sandbox/toy_solver.py").read_bytes()}
                    ),
                    "resources": [
                        {
                            "path": "template_schedule.json",
                            "digest": ledger.put(schedule),
                        }
                    ],
                },
            )
            spec["protocol"].update(min_interval_ms=0, close_tolerance_ms=50)
            spec["budget"].update(
                total_wall_seconds=3, wall_seconds=3, cpu_seconds=10, mem_mib=256
            )
            admission = runner.submit(spec)
            self.assertEqual(admission["errors"], [])
            (run_id,) = admission["new"]
            try:
                outcome = runner.run(run_id)
            except BaseException:
                # Clean up only this test's container if an observation itself failed.
                runner.backend.kill(runner.root / "attempts" / run_id / "1")
                raise
            self.assertEqual(outcome["state"], "timeout", outcome)
            (manifest,) = ledger.records("manifests")
            (close,) = ledger.records("attempt-close")
            self.assertEqual(
                (close["kind"], close["within_tolerance"]), ("deadline", True), close
            )
            self.assertEqual(manifest["deadline_ms"], close["deadline_ms"])
            self.assertLessEqual(
                close["confirmed_ms"] - close["deadline_ms"],
                spec["protocol"]["close_tolerance_ms"],
            )
            self.assertEqual((close["run_id"], close["attempt"]), (run_id, 1))
            self.assertEqual(manifest["backend"], "DockerBackend")
            before, after = runner.freeze_observations
            self.assertTrue(
                before[0] and after[0],
                "real Docker process tree must stay paused during observation",
            )
            self.assertEqual(
                before,
                after,
                "writer and live receipt stream changed after freeze confirmation",
            )
            names = after[1]
            self.assertGreaterEqual(len(names), 2)
            receipts = ledger.records("receipts")
            self.assertEqual(sorted(r["file"] for r in receipts), list(names))
            self.assertTrue(any(r["basis"] == "live_capture" for r in receipts))
            self.assertTrue(
                all(r["captured_at_ms"] <= close["confirmed_ms"] for r in receipts)
            )
            self.assertEqual(receipts[0]["status"], "accepted")
            self.assertEqual(receipts[0]["seq"], 1)
            self.assertEqual(ledger.get(receipts[0]["raw_sha256"]), schedule)
            self.assertTrue(
                all(
                    r["status"] == "duplicate" and r["duplicate_of_seq"] == 1
                    for r in receipts[1:]
                )
            )
            self.assertFalse(ledger.records("verdicts"))
            self.assertEqual(runner.run(run_id), outcome)
            self.assertEqual(ledger.records("receipts"), receipts)

            referee = Referee(tmp)
            verdict = referee.judge_receipt(
                json.loads(ledger.get(manifest["instance"])),
                json.loads(ledger.get(manifest["rules"])),
                receipts[0],
                manifest,
                manifest["protocol"]["max_candidate_bytes"],
            )
            self.assertTrue(referee.verify_signature(verdict))
            self.assertEqual((verdict["status"], verdict["objective"]), ("valid", 24))
            self.assertEqual(verdict["manifest"], frozen.digest(manifest))
            self.assertEqual(referee.publish_verdict(verdict), ["new", "new"])
            selection, status = referee.select_and_publish(
                receipts, close, manifest, manifest["protocol"]["selection"]
            )
            self.assertEqual(
                (status, selection["outcome"], selection["selected_seq"]),
                ("new", "selected", 1),
            )
            self.assertEqual(selection["close"], frozen.digest(close))
            self.assertEqual(ledger.records("verdicts"), [verdict])
            self.assertEqual(ledger.records("selections"), [selection])
            print(
                f"WP8b Docker: deadline=3s, F-D={close['confirmed_ms']-close['deadline_ms']}ms, "
                f"paused for 450ms: {len(names)} files unchanged; "
                f"{len(receipts)} receipts, valid=24 ticks, selected=1"
            )
