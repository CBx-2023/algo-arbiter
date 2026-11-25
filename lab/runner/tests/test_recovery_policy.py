"""Backend routing and D-007 retry admission. Real producers run only temporary toy jobs."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lab.cli.__main__ import judge_run
from lab.m0.acceptance import SOLVER, _odd_pair, _runspec
from lab.runner import Runner, RunnerError
from lab.runner.backend import BackendError, LocalProcessBackend
from lab.runner.docker_backend import DockerBackend

ROOT = Path(__file__).resolve().parents[3]


def admit(runner, docker=False):
    inst, rules, good, _, _ = _odd_pair()
    files = {
        "solve.py": SOLVER,
        "g": good,
        "plan.json": b'{"files":["g"],"gap":0.05,"tail":0.2}',
    }
    spec = _runspec(
        runner, inst, rules, files, docker, 8, "wp8f:docker" if docker else "wp8f:local"
    )
    spec["budget"]["total_wall_seconds"] = 16
    (rid,) = runner.submit(spec)["new"]
    return rid


class EarlyFailure(LocalProcessBackend):
    """No process was launched for the first lease; emulate a confirmed or outstanding cleanup."""

    def __init__(self, release=True):
        self.release = release

    def launch(self, folder, argv, env):
        if folder.name == "1":
            raise BackendError("injected early infrastructure failure")
        super().launch(folder, argv, env)

    def kill(self, folder):
        if folder.name == "1":
            if not self.release:
                raise BackendError("cleanup is pending")
            return
        super().kill(folder)


class RecoveryPolicyTests(unittest.TestCase):
    def test_mixed_backends_report_foreign_then_complete_both(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = Runner(root)
            b = Runner(root, DockerBackend())
            docker_id, local_id = admit(b, True), admit(a)
            try:
                for rid, backend in ((docker_id, "docker"), (local_id, "local")):
                    proc = subprocess.run(
                        [
                            sys.executable,
                            "-B",
                            "-m",
                            "lab.runner.tests.test_recovery_policy",
                            tmp,
                            rid,
                            backend,
                        ],
                        cwd=ROOT,
                        capture_output=True,
                        timeout=20,
                    )
                    self.assertEqual(
                        proc.returncode, -signal.SIGKILL, proc.stderr.decode()
                    )
                original = a.ledger.records("manifests")
                self.assertEqual(len(original), 2)
                res = a.recover()  # foreign first in the ledger
                self.assertIn(
                    dict(
                        run_id=docker_id,
                        attempt=1,
                        backend="DockerBackend",
                        state="pending_other_backend",
                    ),
                    res,
                )
                self.assertEqual(
                    [x["run_id"] for x in a.ledger.records("run-outcomes")], [local_id]
                )
                (recovered,) = b.recover()
                self.assertEqual(recovered["run_id"], docker_id)
                closes = a.ledger.records("attempt-close")
                self.assertEqual(
                    {(x["run_id"], x["attempt"], x["deadline_ms"]) for x in closes},
                    {(x["run_id"], x["attempt"], x["deadline_ms"]) for x in original},
                )
                self.assertEqual(len(closes), 2)
                self.assertEqual(a.ledger.records("manifests"), original)
                self.assertEqual(a.recover(), [])
                self.assertEqual(b.recover(), [])
            finally:
                for backend, rid in ((a.backend, local_id), (b.backend, docker_id)):
                    folder = root / "attempts" / rid / "1"
                    if folder.is_dir():
                        backend.kill(folder)

    def test_legacy_ownership_before_and_after_seal_and_pending_cleanup(self):
        with TemporaryDirectory() as tmp:
            r = Runner(tmp)
            # Oldest unsealed plans cannot be safely assigned. A later legacy manifest can route them.
            for n in (1, 2, 3):
                rid = f"r-{n:032x}"
                ident = dict(run_id=rid, attempt=1)
                key = rid + "/1"
                plan = dict(ident)
                if n == 3:
                    plan["backend"] = "LocalProcessBackend"
                r.ledger.append("attempt-plans", plan, key)
                if n != 1:
                    r.ledger.append(
                        "manifests", dict(**ident, backend="DockerBackend"), key
                    )
                if n == 2:
                    r.ledger.append(
                        "run-outcomes", dict(**ident, state="infra_failure"), key
                    )
            before = r.ledger.verify()
            statuses = r.recover()
            self.assertEqual(
                [x["state"] for x in statuses],
                [
                    "pending_unknown_backend",
                    "pending_other_backend",
                    "pending_unknown_backend",
                ],
            )
            self.assertEqual(statuses[1]["backend"], "DockerBackend")
            with self.assertRaises(RunnerError):
                r.run(
                    statuses[1]["run_id"]
                )  # a direct call must not use the local cleanup implementation on a Docker lease
            self.assertEqual(r.ledger.verify(), before)

    def test_success_only_one_selection(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            r = Runner(root)
            rid = admit(r)
            first = r.run(rid)
            self.assertEqual(first["state"], "completed")
            judge_run(root, rid, 1)
            before = r.ledger.verify()
            with self.assertRaisesRegex(RunnerError, "requires infra_failure"):
                r.run(rid, 2)
            self.assertEqual(r.run(rid), first)
            self.assertEqual(r.ledger.verify(), before)
            self.assertEqual(
                [(x["attempt"], x["outcome"]) for x in r.ledger.records("selections")],
                [(1, "selected")],
            )
            self.assertFalse((root / "attempts" / rid / "2").exists())

    def test_all_other_algorithm_outcomes_refused_before_writes(self):
        for state in ("timeout", "crashed", "oom", "killed_budget", "cancelled", None):
            with self.subTest(state=state), TemporaryDirectory() as tmp:
                r = Runner(tmp)
                rid = admit(r)
                ident = dict(run_id=rid, attempt=1)
                key = rid + "/1"
                r.ledger.append(
                    "attempt-plans", dict(**ident, backend="LocalProcessBackend"), key
                )
                if state is not None:
                    r.ledger.append("run-outcomes", dict(**ident, state=state), key)
                r.ledger.append("runner-finished", ident, key)
                before = r.ledger.verify()
                with self.assertRaisesRegex(RunnerError, "requires infra_failure"):
                    r.run(rid, 2)
                self.assertEqual(r.ledger.verify(), before)

    def test_infrastructure_retry_needs_cleanup_and_original_time(self):
        with TemporaryDirectory() as tmp:
            backend = EarlyFailure(release=False)
            r = Runner(tmp, backend)
            rid = admit(r)
            self.assertEqual(r.run(rid)["state"], "infra_failure")
            before = r.ledger.verify()
            with self.assertRaisesRegex(RunnerError, "cleanup"):
                r.run(rid, 2)
            self.assertEqual(r.ledger.verify(), before)
            backend.release = True
            (old,) = r.recover()
            self.assertEqual(old["state"], "infra_failure")
            (first,) = r.ledger.records("manifests")
            before = r.ledger.verify()
            with patch("lab.runner.core._now", return_value=first["deadline_ms"]):
                with self.assertRaisesRegex(RunnerError, "expired"):
                    r.run(rid, 2)
            self.assertEqual(r.ledger.verify(), before)
            self.assertEqual(r.run(rid, 2)["state"], "completed")
            _, second = r.ledger.records("manifests")
            self.assertLessEqual(second["deadline_ms"], first["deadline_ms"])
            plans = r.ledger.records("attempt-plans")
            self.assertEqual(
                plans[0]["total_deadline_ms"], plans[1]["total_deadline_ms"]
            )
            self.assertEqual(
                plans[0]["monotonic_ns"] - plans[0]["start_ms"] * 1_000_000,
                plans[1]["monotonic_ns"] - plans[1]["start_ms"] * 1_000_000,
            )
            self.assertEqual(r.recover(), [])  # recovery never chooses another attempt


if __name__ == "__main__":
    _, path, run_id, backend_name = sys.argv

    class Interrupted(Runner):
        def _at(self, stage):
            if stage == "launch_durable":
                os.kill(os.getpid(), signal.SIGKILL)

    Interrupted(
        path, DockerBackend() if backend_name == "docker" else LocalProcessBackend()
    ).run(run_id)
