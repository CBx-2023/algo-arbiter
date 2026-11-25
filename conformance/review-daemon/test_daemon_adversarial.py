"""R-DAEMON independent adversarial suite (see docs/discussion/r20-agy-daemon.md).

Convention (matching conformance/review-wp9/ and conformance/review-m0/):
  - Exercises only public daemon interfaces (lab.daemon.server subprocess,
    lab.daemon.client call()/CLI, real AF_UNIX sockets, and real DockerBackend).
  - Does not duplicate conformance/claude-probes/daemon/ or lab/daemon/tests/.
  - GREEN tests verify properties that hold on current lab/daemon/.
  - RED tests are minimal reproducible counterexamples for unfixed Must-Fix
    findings blocking M1-10 (F2a, F2b, F3, F4a, F4b, F5a, F5b, F7).
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lab.daemon.client import MAX_FRAME, call  # noqa: E402
from lab.ledger import Ledger  # noqa: E402
from lab.sandbox import DEFAULT_SOLVER_IMAGE, ensure_solver_image  # noqa: E402

DESIGN = ROOT / "docs/design/d3"
PACKAGE = ROOT / "packages/scheduling"
BGA = ROOT / "solvers/bga"
BGA_ONESHOT = ["python3", "-B", "-m", "solvers.bga", "--mode", "oneshot"]
BGA_DEFAULT = ["python3", "-B", "-m", "solvers.bga"]


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def example(name: str) -> dict:
    return json.loads((DESIGN / "examples" / f"{name}.json").read_bytes())


def sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class DaemonHarness(unittest.TestCase):
    """Isolated daemon harness using only public CLI and socket interfaces."""

    @classmethod
    def setUpClass(cls):
        ensure_solver_image(DEFAULT_SOLVER_IMAGE)
        lock = json.loads((PACKAGE / "releases.lock.json").read_bytes())
        cls.tiny_catalog = lock["releases"]["tiny-v1.1"]["catalog"]
        cls.tiny_cases = {
            row["name"]: row["instance"]["sha256"]
            for row in json.loads((PACKAGE / cls.tiny_catalog["path"]).read_bytes())["entries"]
        }
        gen_cat_path = PACKAGE / "generator/v1/dev/catalog.json"
        gen_raw = gen_cat_path.read_bytes()
        cls.gen_catalog_sha = sha256_bytes(gen_raw)
        cls.gen_first_instance = json.loads(gen_raw)["entries"][0]["instance_digest"]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp", prefix="r20-daemon-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.state = self.base / "state"
        self.sockets = self.base / "sockets"
        self.workspace = self.base / "work"
        self.workspace.mkdir()
        self.admin_token = secrets.token_urlsafe(32)
        self.admin_file = self.base / "admin.token"
        self.admin_file.touch(mode=0o600)
        self.admin_file.write_text(self.admin_token)
        self.operator_socket = self.sockets / "admin.sock"
        self.log = (self.base / "daemon.log").open("w+")
        self.addCleanup(self.log.close)
        self.proc: subprocess.Popen | None = None
        self.addCleanup(self.stop_daemon)
        self.start_daemon()
        self.creds: dict[str, dict] = {}

    def start_daemon(self):
        self.proc = subprocess.Popen(
            [
                sys.executable, "-B", "-m", "lab.daemon.server",
                "--state", str(self.state),
                "--sockets", str(self.sockets),
                "--admin-token-file", str(self.admin_file),
                "--test-same-uid",
            ],
            cwd=ROOT,
            stdout=self.log,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                self.log.seek(0)
                self.fail("daemon exited early:\n" + self.log.read())
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                try:
                    probe.connect(os.fspath(self.operator_socket))
                    return
                except (FileNotFoundError, ConnectionRefusedError):
                    time.sleep(0.02)
        self.fail("daemon did not open admin.sock in time")

    def stop_daemon(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)

    def kill_and_restart(self):
        assert self.proc is not None
        self.proc.kill()
        self.assertEqual(self.proc.wait(timeout=10), -signal.SIGKILL)
        self.start_daemon()

    def install_bga(self, target_dir: Path | None = None):
        dest = (target_dir or self.workspace) / "solvers/bga"
        dest.mkdir(parents=True, exist_ok=True)
        for name in ("__init__.py", "__main__.py", "bga.py", "decoder.py", "model.py", "cli.py"):
            (dest / name).write_bytes((BGA / name).read_bytes())

    def admin(self, verb: str, **params) -> dict:
        return call(self.operator_socket, self.admin_token, verb, **params)

    def ok(self, reply: dict) -> dict:
        self.assertTrue(reply.get("ok"), f"expected ok, got {reply}")
        return reply["result"]

    def register(self, template: str, *, expires_utc_ms: int | None = None, **updates) -> dict:
        seat = dict(example(template), **updates)
        sid = seat["seat_id"]
        seat["endpoint"] = str(self.sockets / f"{sid}.sock")
        res = self.ok(
            self.admin(
                "seat.register",
                seat=seat,
                expires_utc_ms=expires_utc_ms or now_ms() + 300_000,
            )
        )
        self.creds[sid] = res
        return res

    def bootstrap_standard(self):
        self.register("seat-pi-1")
        self.register("seat-algorithm-container", workspace=str(self.workspace))
        self.register("seat-auditor-1")

    def invoke(self, sid: str, verb: str, **params) -> dict:
        c = self.creds[sid]
        return call(
            c["endpoint"], c["token"], verb,
            seat_id=sid, generation=c["generation"], **params,
        )

    @staticmethod
    def coords(card: dict) -> dict:
        return {k: card[k] for k in ("task_id", "revision", "attempt")}

    def do(self, card: dict, verb: str, **params) -> dict:
        return self.invoke(card["seat_id"], verb, **self.coords(card), **params)

    def make_work(self, task_id: str = "T-adv", *, catalog: str | None = None, **updates) -> dict:
        card = example("task-card-example")
        cat = catalog or self.tiny_catalog["sha256"]
        card.update(
            task_id=task_id,
            deadline_utc_ms=now_ms() + 300_000,
            inputs=[{"kind": "dataset", "digest": cat}],
        )
        card["budget"].update(dev_runs=5, cpu_seconds=60, wall_seconds=90)
        card.update(updates)
        return card

    def issue(self, card: dict) -> dict:
        return self.ok(self.admin("card.issue", card=card))

    def make_review(self, work: dict, receipt: str, *, task_id: str | None = None, **updates) -> dict:
        card = example("task-card-acceptance-example")
        card.update(
            task_id=task_id or f"R-{work['task_id']}",
            deadline_utc_ms=now_ms() + 300_000,
            target={
                **self.coords(work),
                "receipt": receipt,
                "deliverer_seat": work["seat_id"],
            },
        )
        card.update(updates)
        self.issue(card)
        return card

    def wait_dev(self, card: dict, run_id: str, timeout: float = 40.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            res = self.ok(self.do(card, "dev.result", dev_run_id=run_id))
            if res["status"] in ("completed", "failed"):
                return res
            self.assertIn(res["status"], ("queued", "running"))
            time.sleep(0.08)
        self.fail(f"dev.run {run_id} did not settle within {timeout}s")

    def records(self, stream: str) -> list[dict]:
        return Ledger(self.state / "l0").records(stream)


# ---------------------------------------------------------------------------
# A. Agent Usability Walkthrough & Lifecycle Traps
# ---------------------------------------------------------------------------
class AgentUsabilityTests(DaemonHarness):
    def test_client_cli_full_lifecycle_and_default_bga_anytime_trap(self):
        """Walks the exact client.py CLI path and reproduces the default-anytime BGA trap."""
        self.bootstrap_standard()
        self.install_bga()
        work = self.make_work("T-cli")
        self.issue(work)

        alg = self.creds["seat-alg-1"]
        tok_file = self.base / "alg.token"
        tok_file.touch(mode=0o600)
        tok_file.write_text(alg["token"])

        def cli(verb: str, params: dict | None = None) -> tuple[int, dict]:
            cmd = [
                sys.executable, "-B", "-m", "lab.daemon.client",
                alg["endpoint"], verb,
                "--token-file", str(tok_file),
                "--seat-id", alg["seat_id"],
                "--generation", str(alg["generation"]),
            ]
            if params is not None:
                pf = self.base / f"params-{secrets.token_hex(4)}.json"
                pf.write_text(json.dumps(params))
                cmd.extend(["--params-file", str(pf)])
            proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=30)
            return proc.returncode, json.loads(proc.stdout)

        rc, listed = cli("task.list")
        self.assertEqual(rc, 0)
        self.assertEqual([t["task_id"] for t in listed["result"]["tasks"]], ["T-cli"])

        rc, shown = cli("task.show", {"task_id": "T-cli"})
        self.assertEqual(rc, 0)
        self.assertEqual(shown["result"]["state"], "issued")

        rc, acked = cli("task.ack", {**self.coords(work), "expected_seq": 1, "request_key": "cli-ack"})
        self.assertEqual(rc, 0)
        self.assertEqual(acked["result"]["state"], "acknowledged")

        rc, inp = cli("input.list", self.coords(work))
        self.assertEqual(rc, 0)
        cat_digest = inp["result"]["inputs"][0]["digest"]
        rc, ipath = cli("input.path", {**self.coords(work), "kind": "dataset", "digest": cat_digest})
        self.assertEqual(rc, 0)
        self.assertEqual(ipath["result"]["path"], f"/inputs/dataset/{cat_digest}")

        # Trap 1: invoking solvers.bga without --mode oneshot silently fails with no_submission.
        rc, r_default = cli("dev.run", {
            **self.coords(work),
            "request_key": "cli-run-default",
            "catalog": cat_digest,
            "instance": self.tiny_cases["odd-pair"],
            "entry": BGA_DEFAULT,
            "params": {"decoder": "faithful", "pop_size": 8, "max_iter": 4},
            "seed": 1,
            "cpu_seconds": 5,
            "wall_seconds": 10,
        })
        self.assertEqual(rc, 0)
        res_default = self.wait_dev(work, r_default["result"]["dev_run_id"])
        self.assertEqual(res_default["verdict"], "no_submission")
        self.assertIsNone(res_default["objective"])

        # With explicit --mode oneshot, the full CLI path reaches valid + freeze + done.
        rc, r_oneshot = cli("dev.run", {
            **self.coords(work),
            "request_key": "cli-run-oneshot",
            "catalog": cat_digest,
            "instance": self.tiny_cases["odd-pair"],
            "entry": BGA_ONESHOT,
            "params": {"decoder": "faithful", "pop_size": 12, "max_iter": 8},
            "seed": 1,
            "cpu_seconds": 5,
            "wall_seconds": 10,
        })
        self.assertEqual(rc, 0)
        rid = r_oneshot["result"]["dev_run_id"]
        res_oneshot = self.wait_dev(work, rid)
        self.assertEqual((res_oneshot["status"], res_oneshot["verdict"], res_oneshot["objective"]),
                         ("completed", "valid", 10))

        rc, logs = cli("dev.logs", {**self.coords(work), "dev_run_id": rid})
        self.assertEqual(rc, 0)
        self.assertIn("progress", logs["result"]["logs"])

        rc, frz = cli("freeze", {**self.coords(work), "request_key": "cli-freeze"})
        self.assertEqual(rc, 0)
        self.assertIn("receipt", frz["result"])

        # Note: dev.run auto-started acknowledged -> in_progress (seq=3), so done needs expected_seq=3.
        rc, done = cli("task.done", {**self.coords(work), "expected_seq": 3, "request_key": "cli-done"})
        self.assertEqual(rc, 0)
        self.assertEqual(done["result"]["state"], "delivered")

    def test_F2a_unacknowledged_acceptance_card_cannot_read_or_decide(self):
        """[RED -> Must-Fix F2a] An unacknowledged (issued) acceptance card must not permit deliverable.read or task.accept."""
        self.bootstrap_standard()
        (self.workspace / "solver.py").write_text("print('ok')\n")
        work = self.make_work("T-aud-unacked")
        self.issue(work)
        self.ok(self.do(work, "task.ack", expected_seq=1, request_key="ack"))
        frz = self.ok(self.do(work, "freeze", request_key="frz"))
        self.ok(self.do(work, "task.done", expected_seq=3, request_key="done"))

        review = self.make_review(work, frz["receipt"])

        # D3 §9: card has not been acknowledged (still in issued); deliverable.read must be refused.
        unacked_read = self.do(review, "deliverable.read")
        self.assertFalse(
            unacked_read["ok"],
            "deliverable.read succeeded on an unacknowledged (issued) acceptance card",
        )
        unacked_accept = self.do(
            review, "task.accept",
            expected_seq=4,
            request_key="accept-unacked",
            checks=frz["checks"],
        )
        self.assertFalse(
            unacked_accept["ok"],
            "task.accept succeeded on an unacknowledged acceptance card without advancing its chain",
        )

    def test_F2b_auditor_can_discover_target_seq_through_public_verbs(self):
        """[RED -> Must-Fix F2b] After acking review, auditor must be able to complete task.accept without guessing work seq."""
        self.bootstrap_standard()
        (self.workspace / "solver.py").write_text("print('ok')\n")
        work = self.make_work("T-aud-seq")
        self.issue(work)
        self.ok(self.do(work, "task.ack", expected_seq=1, request_key="ack"))
        self.ok(self.do(work, "task.block", expected_seq=2, request_key="blk", reason="waiting"))
        self.ok(self.do(work, "task.unblock", expected_seq=3, request_key="ublk"))
        frz = self.ok(self.do(work, "freeze", request_key="frz"))
        self.ok(self.do(work, "task.done", expected_seq=5, request_key="done"))

        review = self.make_review(work, frz["receipt"])
        self.ok(self.do(review, "task.ack", expected_seq=1, request_key="rack"))
        self.ok(self.do(review, "task.start", expected_seq=2, request_key="rstart"))

        # Confirm auditor cannot read target work card directly.
        self.assertEqual(self.invoke(review["seat_id"], "task.show", task_id=work["task_id"])["error"], "denied")

        # Neither deliverable.read nor task.show(review) discloses work's seq=6.
        read_res = self.ok(self.do(review, "deliverable.read"))
        review_view = self.ok(self.invoke(review["seat_id"], "task.show", task_id=review["task_id"]))
        discovered_seq = read_res.get("target_seq") or review_view["card"]["target"].get("seq")
        self.assertIsNotNone(
            discovered_seq,
            f"neither deliverable.read (keys={sorted(read_res)}) nor task.show(review) exposes target_seq needed for task.accept",
        )
        self.ok(
            self.do(
                review, "task.accept",
                expected_seq=discovered_seq,
                request_key="accept",
                checks=frz["checks"],
            )
        )

    def test_F3_freeze_blocks_inflight_run_and_can_update_before_task_done(self):
        """[RED -> Must-Fix F3] Before task.done, freeze must not lock unfinished runs or brick re-freeze."""
        self.bootstrap_standard()
        (self.workspace / "slow.py").write_text("import time; time.sleep(2.0)\n")
        work = self.make_work("T-refreeze")
        self.issue(work)
        self.ok(self.do(work, "task.ack", expected_seq=1, request_key="ack"))

        # Start an in-flight dev.run, then immediately attempt freeze.
        rid = self.ok(self.do(
            work, "dev.run",
            request_key="r1",
            catalog=self.tiny_catalog["sha256"],
            instance=self.tiny_cases["odd-pair"],
            entry=["python3", "/solver/slow.py"],
            cpu_seconds=5,
            wall_seconds=10,
        ))["dev_run_id"]
        early_freeze = self.do(work, "freeze", request_key="frz-early")
        self.wait_dev(work, rid)

        # Even if an earlier freeze happened before task.done, editing workspace and
        # freezing again with a new request_key BEFORE task.done must succeed.
        (self.workspace / "slow.py").write_text("import time; time.sleep(0.1)  # updated\n")
        updated_freeze = self.do(work, "freeze", request_key="frz-updated")
        self.assertFalse(
            early_freeze["ok"] and not updated_freeze["ok"],
            f"early freeze locked in-flight run ({early_freeze}) and permanently bricked re-freeze ({updated_freeze})",
        )
        self.assertTrue(updated_freeze["ok"], f"re-freeze before task.done failed: {updated_freeze}")

    def test_F5a_invalid_dev_run_must_not_freeze_seat_on_zero_budget(self):
        """[RED -> Must-Fix F5a] Malformed dev.run must fail validation without mutating state to budget_exhausted."""
        self.bootstrap_standard()
        (self.workspace / "solver.py").write_text("print('ok')\n")
        work = self.make_work("T-zero-invalid")
        work["budget"].update(dev_runs=0, cpu_seconds=60, wall_seconds=60)
        self.issue(work)
        self.ok(self.do(work, "task.ack", expected_seq=1, request_key="ack"))

        bad = self.do(
            work, "dev.run",
            request_key="bad-params",
            catalog=self.tiny_catalog["sha256"],
            instance=self.tiny_cases["odd-pair"],
            entry=["python3", "-c", "print(1)"],
            seed="not-an-integer",
        )
        self.assertFalse(bad["ok"])
        self.assertIn(
            bad["error"], ("invalid_request", "invalid_entry"),
            f"invalid dev.run triggered {bad} instead of parameter validation",
        )
        state = self.ok(self.invoke("seat-alg-1", "task.show", task_id="T-zero-invalid"))["state"]
        self.assertNotEqual(state, "budget_exhausted", "invalid dev.run froze the card and seat")


# ---------------------------------------------------------------------------
# B. Resource Exhaustion (Queueing, Oversized Logs, Huge Reports, Large Bundles)
# ---------------------------------------------------------------------------
class ResourceExhaustionTests(DaemonHarness):
    def test_queued_dev_runs_beyond_concurrency_limit_and_budget_reserved(self):
        """Fires 6 concurrent runs (>4 slots); verifies queued state, soft budget_reserved, and release."""
        self.bootstrap_standard()
        (self.workspace / "nap.py").write_text("import time; time.sleep(1.5)\n")
        work = self.make_work("T-queue")
        work["budget"].update(dev_runs=8, cpu_seconds=60, wall_seconds=60)
        self.issue(work)
        self.ok(self.do(work, "task.ack", expected_seq=1, request_key="ack"))

        rids = []
        for i in range(6):
            res = self.ok(self.do(
                work, "dev.run",
                request_key=f"q-{i}",
                catalog=self.tiny_catalog["sha256"],
                instance=self.tiny_cases["odd-pair"],
                entry=["python3", "/solver/nap.py"],
                cpu_seconds=5,
                wall_seconds=10,
            ))
            rids.append(res["dev_run_id"])

        statuses = [self.ok(self.do(work, "dev.result", dev_run_id=r))["status"] for r in rids]
        self.assertIn("queued", statuses, f"expected queued runs beyond 4 slots, got {statuses}")
        self.assertIn("running", statuses)

        # 7th run hits in-flight wall reservation (6 * 10 == 60): must return soft budget_reserved.
        seventh = self.do(
            work, "dev.run",
            request_key="q-reserved",
            catalog=self.tiny_catalog["sha256"],
            instance=self.tiny_cases["odd-pair"],
            entry=["python3", "/solver/nap.py"],
            cpu_seconds=5,
            wall_seconds=10,
        )
        self.assertFalse(seventh["ok"])
        self.assertEqual(seventh["error"], "budget_reserved")
        self.assertEqual(self.ok(self.invoke("seat-alg-1", "task.show", task_id="T-queue"))["state"], "in_progress")

        for rid in rids:
            out = self.wait_dev(work, rid)
            self.assertEqual(out["status"], "completed")

        # After settlement releases unused wall seconds, a 7th run succeeds.
        retry = self.ok(self.do(
            work, "dev.run",
            request_key="q-after-release",
            catalog=self.tiny_catalog["sha256"],
            instance=self.tiny_cases["odd-pair"],
            entry=["python3", "/solver/nap.py"],
            cpu_seconds=5,
            wall_seconds=10,
        ))
        self.assertEqual(self.wait_dev(work, retry["dev_run_id"])["status"], "completed")

    def test_oversized_utf8_binary_and_symlink_logs_on_gen_dev_catalog(self):
        """Exercises GeneratorSpec v1 dev catalog with symlinked and >16 KiB binary/UTF-8 progress.jsonl."""
        self.bootstrap_standard()
        (self.workspace / "sym_log.py").write_text(
            "import os\nos.symlink('/etc/passwd', '/output/progress.jsonl')\n"
        )
        (self.workspace / "huge_utf8.py").write_text(
            "from pathlib import Path\n"
            "Path('/output/progress.jsonl').write_bytes(b'\\xff\\x00' + '中'.encode('utf-8') * 7000)\n"
        )
        work = self.make_work("T-gen-logs", catalog=self.gen_catalog_sha)
        self.issue(work)
        self.ok(self.do(work, "task.ack", expected_seq=1, request_key="ack"))

        rid_sym = self.ok(self.do(
            work, "dev.run",
            request_key="sym",
            catalog=self.gen_catalog_sha,
            instance=self.gen_first_instance,
            entry=["python3", "/solver/sym_log.py"],
            cpu_seconds=5,
            wall_seconds=10,
        ))["dev_run_id"]
        rid_u8 = self.ok(self.do(
            work, "dev.run",
            request_key="u8",
            catalog=self.gen_catalog_sha,
            instance=self.gen_first_instance,
            entry=["python3", "/solver/huge_utf8.py"],
            cpu_seconds=5,
            wall_seconds=10,
        ))["dev_run_id"]

        self.wait_dev(work, rid_sym)
        sym_logs = self.ok(self.do(work, "dev.logs", dev_run_id=rid_sym))["logs"]
        self.assertEqual(sym_logs["progress"], "")
        self.assertFalse(sym_logs["truncated"])

        self.wait_dev(work, rid_u8)
        u8_logs = self.ok(self.do(work, "dev.logs", dev_run_id=rid_u8))["logs"]
        self.assertTrue(u8_logs["truncated"])
        self.assertEqual(u8_logs["limit_bytes"], 16 * 1024)
        self.assertLessEqual(len(u8_logs["progress"].encode("utf-8")), 16 * 1024)
        self.assertGreater(len(u8_logs["progress"]), 0)

    def test_large_report_boundary_and_large_freeze_readback(self):
        """Tests near-1MiB report.submit, >1MiB rejection, and >1MiB freeze readback."""
        self.bootstrap_standard()
        rep_card = self.make_work(
            "T-big-report",
            role="pi",
            seat_id="seat-pi-1",
            deliverable="report",
            allowed_verbs=["task.ack", "task.start", "task.done", "report.submit"],
        )
        self.issue(rep_card)
        self.ok(self.do(rep_card, "task.ack", expected_seq=1, request_key="ack"))

        # Oversized report exceeds client MAX_FRAME (1 MiB).
        with self.assertRaises(ValueError):
            self.do(rep_card, "report.submit", request_key="too-big", content="R" * (MAX_FRAME + 1024))

        # Near-limit report (~950 KiB) succeeds and round-trips through deliverable.read.
        big_text = "R" * 950_000
        receipt = self.ok(self.do(rep_card, "report.submit", request_key="near-limit", content=big_text))
        self.ok(self.do(rep_card, "task.done", expected_seq=3, request_key="done"))
        rev_rep = self.make_review(rep_card, receipt["receipt"])
        self.ok(self.do(rev_rep, "task.ack", expected_seq=1, request_key="rack"))
        self.ok(self.do(rev_rep, "task.start", expected_seq=2, request_key="rstart"))
        body = self.ok(self.do(rev_rep, "deliverable.read"))["artifact_content"]
        self.assertEqual(body["content"], big_text)
        self.assertEqual(body["content_digest"], sha256_bytes(big_text.encode("utf-8")))

        # >1 MiB workspace freeze produces >1.6 MiB base64 JSON reply via deliverable.read.
        blob = b"B" * (1200 * 1024)
        (self.workspace / "weights.bin").write_bytes(blob)
        frz_card = self.make_work("T-big-freeze")
        self.issue(frz_card)
        self.ok(self.do(frz_card, "task.ack", expected_seq=1, request_key="ack"))
        frz = self.ok(self.do(frz_card, "freeze", request_key="fbig"))
        self.ok(self.do(frz_card, "task.done", expected_seq=3, request_key="done"))
        rev_frz = self.make_review(frz_card, frz["receipt"])
        self.ok(self.do(rev_frz, "task.ack", expected_seq=1, request_key="rack"))
        self.ok(self.do(rev_frz, "task.start", expected_seq=2, request_key="rstart"))
        read_big = self.ok(self.do(rev_frz, "deliverable.read"))
        self.assertEqual(base64.b64decode(read_big["artifact_files"]["weights.bin"], validate=True), blob)

    def test_workspace_entry_and_byte_limits_over_socket(self):
        """Verifies MAX_BYTES (>8 MiB) and MAX_ENTRIES (>2048) return bundle_limit cleanly over socket."""
        self.bootstrap_standard()
        card = self.make_work("T-limits")
        self.issue(card)
        self.ok(self.do(card, "task.ack", expected_seq=1, request_key="ack"))

        big_file = self.workspace / "oversized.bin"
        big_file.write_bytes(b"\x00" * (8 * 1024 * 1024 + 1))
        r_bytes = self.do(card, "freeze", request_key="over-bytes")
        self.assertFalse(r_bytes["ok"])
        self.assertEqual(r_bytes["error"], "bundle_limit")
        big_file.unlink()

        many_dir = self.workspace / "many"
        many_dir.mkdir()
        for i in range(2050):
            (many_dir / f"f{i}.txt").write_bytes(b"x")
        r_entries = self.do(card, "freeze", request_key="over-entries")
        self.assertFalse(r_entries["ok"])
        self.assertEqual(r_entries["error"], "bundle_limit")
        self.assertEqual(self.records("task-deliveries"), [])
        self.ok(self.invoke("seat-alg-1", "task.list"))


# ---------------------------------------------------------------------------
# C. Timing & Lifecycle Races
# ---------------------------------------------------------------------------
class TimingAndLifecycleTests(DaemonHarness):
    def test_F4a_card_expiry_preserves_idempotent_replay(self):
        """[RED -> Must-Fix F4a] Past deadline, new writes expire, but replaying an already-committed request must return its receipt (D3 §8)."""
        self.bootstrap_standard()
        work = self.make_work("T-expiry-replay", deadline_utc_ms=now_ms() + 1200)
        self.issue(work)
        ack_receipt = self.ok(self.do(work, "task.ack", expected_seq=1, request_key="ack-pre"))

        time.sleep(1.5)

        # A brand-new mutation past deadline must fail with expired.
        new_block = self.do(work, "task.block", expected_seq=2, request_key="blk-late", reason="late")
        self.assertFalse(new_block["ok"])
        self.assertEqual(new_block["error"], "expired")

        # D3 §8: idempotent replay of an already-committed request must return the original receipt.
        replay_ack = self.do(work, "task.ack", expected_seq=1, request_key="ack-pre")
        self.assertTrue(replay_ack["ok"], f"post-expiry replay failed: {replay_ack}")
        self.assertEqual(replay_ack["result"], ack_receipt)

    def test_F4b_card_expiry_preserves_readonly_dev_result_and_logs(self):
        """[RED -> Must-Fix F4b] Read-only dev.result and dev.logs for a pre-deadline dev.run must remain readable past deadline."""
        self.bootstrap_standard()
        (self.workspace / "quick.py").write_text("print('done')\n")
        work = self.make_work("T-expiry-dev", deadline_utc_ms=now_ms() + 1800)
        self.issue(work)
        self.ok(self.do(work, "task.ack", expected_seq=1, request_key="ack-pre"))
        run_id = self.ok(self.do(
            work, "dev.run",
            request_key="run-pre",
            catalog=self.tiny_catalog["sha256"],
            instance=self.tiny_cases["odd-pair"],
            entry=["python3", "/solver/quick.py"],
            cpu_seconds=1,
            wall_seconds=1,
        ))["dev_run_id"]

        time.sleep(2.1)

        res = self.do(work, "dev.result", dev_run_id=run_id)
        self.assertTrue(res["ok"], f"post-expiry dev.result failed: {res}")
        logs = self.do(work, "dev.logs", dev_run_id=run_id)
        self.assertTrue(logs["ok"], f"post-expiry dev.logs failed: {logs}")

    def test_F5b_inflight_dev_run_settling_after_task_done_must_not_exhaust_delivered_card(self):
        """[RED -> Must-Fix F5b] Background dev.run settlement must not push an already-delivered card to budget_exhausted."""
        self.bootstrap_standard()
        (self.workspace / "burn.py").write_text(
            "#!/usr/local/bin/python3\n"
            "import time\n"
            "end = time.process_time() + 1.5\n"
            "while time.process_time() < end:\n"
            "    sum(i * i for i in range(1000))\n"
        )
        work = self.make_work("T-post-done")
        work["budget"].update(dev_runs=3, cpu_seconds=1, wall_seconds=15)
        self.issue(work)
        self.ok(self.do(work, "task.ack", expected_seq=1, request_key="ack"))
        rid = self.ok(self.do(
            work, "dev.run",
            request_key="burn",
            catalog=self.tiny_catalog["sha256"],
            instance=self.tiny_cases["odd-pair"],
            entry=["/solver/burn.py"],
            cpu_seconds=1,
            wall_seconds=10,
        ))["dev_run_id"]

        # Deliver the task while the background dev.run is still active.
        self.ok(self.admin(
            "delivery.record",
            **self.coords(work),
            artifact={"kind": "fixture"},
            checks={"note": "delivered-before-settlement"},
        ))
        self.ok(self.do(work, "task.done", expected_seq=3, request_key="done"))
        self.assertEqual(self.ok(self.invoke("seat-alg-1", "task.show", task_id="T-post-done"))["state"], "delivered")

        self.wait_dev(work, rid)
        final_view = self.ok(self.invoke("seat-alg-1", "task.show", task_id="T-post-done"))
        self.assertEqual(
            final_view["state"], "delivered",
            f"already-delivered task was mutated after settlement: {[(e['seq'], e['from'], e['to']) for e in final_view['events']]}",
        )

    def test_seat_generation_rotation_midflight_revokes_old_and_preserves_inflight_run(self):
        """Rotating seat generation mid-run immediately invalidates gen=1 while gen=2 observes and replays cleanly."""
        self.bootstrap_standard()
        (self.workspace / "slow.py").write_text("import time; time.sleep(2.5)\n")
        work = self.make_work("T-rotate")
        self.issue(work)
        self.ok(self.do(work, "task.ack", expected_seq=1, request_key="ack"))

        run_args = dict(
            request_key="mid-rotate",
            catalog=self.tiny_catalog["sha256"],
            instance=self.tiny_cases["odd-pair"],
            entry=["python3", "/solver/slow.py"],
            cpu_seconds=5,
            wall_seconds=10,
        )
        old_cred = dict(self.creds["seat-alg-1"])
        rid = self.ok(self.do(work, "dev.run", **run_args))["dev_run_id"]

        # Rotate seat-alg-1 to generation 2 while container is running.
        new_cred = self.register(
            "seat-algorithm-container",
            workspace=str(self.workspace),
            generation=2,
            approval="A-rotate-2",
        )
        self.assertEqual(new_cred["generation"], 2)

        # Old token and mismatched generation are immediately rejected.
        stale_tok = call(old_cred["endpoint"], old_cred["token"], "dev.result",
                         seat_id="seat-alg-1", generation=1, **self.coords(work), dev_run_id=rid)
        self.assertFalse(stale_tok["ok"])
        self.assertEqual(stale_tok["error"], "unauthorized")
        wrong_gen = call(new_cred["endpoint"], new_cred["token"], "dev.result",
                         seat_id="seat-alg-1", generation=1, **self.coords(work), dev_run_id=rid)
        self.assertFalse(wrong_gen["ok"])
        self.assertEqual(wrong_gen["error"], "unauthorized")

        # Generation 2 replays dev.run without double charging and reads completion.
        replay = self.ok(self.do(work, "dev.run", **run_args))
        self.assertEqual(replay["dev_run_id"], rid)
        self.assertEqual(len(self.records("dev-admissions")), 1)
        out = self.wait_dev(work, rid)
        self.assertEqual(out["status"], "completed")
        self.ok(self.do(work, "freeze", request_key="frz"))
        done = self.ok(self.do(work, "task.done", expected_seq=3, request_key="done"))
        self.assertEqual(done["state"], "delivered")

    def test_reissue_target_immediately_invalidates_review_before_and_after_new_delivery(self):
        """Reissuing target work card (same revision, attempt+1) immediately invalidates an open acceptance card."""
        self.bootstrap_standard()
        (self.workspace / "solver.py").write_text("print('v1')\n")
        work = self.make_work("T-reissue-target")
        self.issue(work)
        self.ok(self.do(work, "task.ack", expected_seq=1, request_key="ack"))
        frz1 = self.ok(self.do(work, "freeze", request_key="frz1"))
        self.ok(self.do(work, "task.done", expected_seq=3, request_key="done"))

        review = self.make_review(work, frz1["receipt"])
        self.ok(self.do(review, "task.ack", expected_seq=1, request_key="rack"))
        self.ok(self.do(review, "task.start", expected_seq=2, request_key="rstart"))

        # Reissue work at same revision, attempt=2 BEFORE any new delivery occurs.
        work_a2 = dict(work, attempt=2)
        self.issue(work_a2)

        self.assertEqual(self.do(review, "deliverable.read")["error"], "denied")
        self.assertEqual(
            self.do(review, "task.accept", expected_seq=4, request_key="a1", checks=frz1["checks"])["error"],
            "denied",
        )
        self.assertEqual(
            self.do(review, "task.reject", expected_seq=4, request_key="r1", checks=frz1["checks"], reason="no")["error"],
            "denied",
        )

        # Even after attempt=2 delivers identical workspace bytes, old attempt=1 review stays denied.
        self.ok(self.do(work_a2, "task.ack", expected_seq=5, request_key="ack"))
        frz2 = self.ok(self.do(work_a2, "freeze", request_key="frz2"))
        self.ok(self.do(work_a2, "task.done", expected_seq=7, request_key="done"))
        self.assertEqual(self.do(review, "deliverable.read")["error"], "denied")
        self.assertEqual(
            self.do(review, "task.accept", expected_seq=8, request_key="a2", checks=frz2["checks"])["error"],
            "denied",
        )

    def test_competing_acceptance_cards_commit_once_and_reassignment_hides_prior_reason(self):
        """Two auditors racing on separate acceptance cards produce one decision; reassignment hides prior notes."""
        self.bootstrap_standard()
        self.register("seat-auditor-2")
        ws2 = self.base / "work2"
        ws2.mkdir()
        self.register("seat-algorithm-container", seat_id="seat-alg-2", approval="A-alg-2", workspace=str(ws2))
        (self.workspace / "solver.py").write_text("print('ok')\n")

        # Part 1: Competing acceptance cards race concurrently.
        work = self.make_work("T-compete")
        self.issue(work)
        self.ok(self.do(work, "task.ack", expected_seq=1, request_key="ack"))
        frz = self.ok(self.do(work, "freeze", request_key="frz"))
        self.ok(self.do(work, "task.done", expected_seq=3, request_key="done"))

        rev1 = self.make_review(work, frz["receipt"], task_id="R-comp-1", seat_id="seat-aud-1")
        rev2 = self.make_review(work, frz["receipt"], task_id="R-comp-2", seat_id="seat-aud-2")
        for r in (rev1, rev2):
            self.ok(self.do(r, "task.ack", expected_seq=1, request_key="rack"))
            self.ok(self.do(r, "task.start", expected_seq=2, request_key="rstart"))

        barrier = threading.Barrier(2)

        def decide(rev_card: dict) -> dict:
            barrier.wait(timeout=5)
            return self.do(
                rev_card, "task.accept",
                expected_seq=4, request_key="race-accept", checks=frz["checks"],
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(decide, (rev1, rev2)))
        self.assertEqual(sorted(r["ok"] for r in replies), [False, True])
        self.assertEqual(len(self.records("task-decisions")), 1)
        self.assertEqual(self.ok(self.invoke("seat-alg-1", "task.show", task_id="T-compete"))["state"], "accepted")

        # Part 2: Reassignment hides prior seat's block reason and supplies previous_event anchor.
        work2 = self.make_work("T-reassign")
        self.issue(work2)
        self.ok(self.do(work2, "task.block", expected_seq=1, request_key="blk", reason="private-seat1-note"))
        reassigned = dict(work2, revision=2, attempt=2, seat_id="seat-alg-2")
        self.issue(reassigned)

        self.assertEqual(self.invoke("seat-alg-1", "task.show", task_id="T-reassign")["error"], "denied")
        view2 = self.ok(self.invoke("seat-alg-2", "task.show", task_id="T-reassign"))
        self.assertIsNotNone(view2["previous_event"])
        self.assertNotIn("private-seat1-note", json.dumps(view2))


# ---------------------------------------------------------------------------
# D. Cross-Task & Cross-Seat Object Access
# ---------------------------------------------------------------------------
class CrossTaskAccessTests(DaemonHarness):
    def test_cross_task_same_seat_inputs_freeze_runs_request_keys_and_reissue_runs(self):
        """Verifies cross-task catalog/input isolation, freeze run scoping, key scoping, and cross-attempt run denial."""
        self.bootstrap_standard()
        self.install_bga()
        card_tiny = self.make_work("T-tiny", catalog=self.tiny_catalog["sha256"])
        card_gen = self.make_work("T-gen", catalog=self.gen_catalog_sha)
        self.issue(card_tiny)
        self.issue(card_gen)

        # Same request_key across two distinct tasks on the same seat must not collide.
        self.ok(self.do(card_tiny, "task.ack", expected_seq=1, request_key="shared-ack"))
        self.ok(self.do(card_gen, "task.ack", expected_seq=1, request_key="shared-ack"))

        # Cross-task input.path and dev.run catalog access must be denied.
        self.assertEqual(
            self.do(card_gen, "input.path", kind="dataset", digest=self.tiny_catalog["sha256"])["error"],
            "denied",
        )
        self.assertEqual(
            self.do(
                card_gen, "dev.run",
                request_key="wrong-cat",
                catalog=self.tiny_catalog["sha256"],
                instance=self.tiny_cases["odd-pair"],
                entry=BGA_ONESHOT,
            )["error"],
            "denied",
        )

        # Run a valid dev.run on T-tiny, then freeze T-gen on the SAME workspace:
        # T-gen's freeze checks must NOT inherit T-tiny's dev.run evidence.
        rid = self.ok(self.do(
            card_tiny, "dev.run",
            request_key="tiny-run",
            catalog=self.tiny_catalog["sha256"],
            instance=self.tiny_cases["odd-pair"],
            entry=BGA_ONESHOT,
            params={"decoder": "faithful", "pop_size": 12, "max_iter": 8},
            seed=1,
            cpu_seconds=5,
            wall_seconds=10,
        ))["dev_run_id"]
        self.assertEqual(self.wait_dev(card_tiny, rid)["verdict"], "valid")

        frz_gen = self.ok(self.do(card_gen, "freeze", request_key="gen-freeze"))
        self.ok(self.do(card_gen, "task.done", expected_seq=3, request_key="gen-done"))
        rev_gen = self.make_review(card_gen, frz_gen["receipt"])
        self.ok(self.do(rev_gen, "task.ack", expected_seq=1, request_key="rack"))
        self.ok(self.do(rev_gen, "task.start", expected_seq=2, request_key="rstart"))
        gen_checks = self.ok(self.do(rev_gen, "deliverable.read"))["checks_content"]
        self.assertEqual(gen_checks["runs"], [], "T-gen freeze leaked dev.run results from T-tiny")

        # Reissuing T-tiny to attempt=2 blocks reading attempt=1's dev_run_id under attempt=2 coords.
        card_tiny_a2 = dict(card_tiny, attempt=2)
        self.issue(card_tiny_a2)
        self.ok(self.do(card_tiny_a2, "task.ack", expected_seq=4, request_key="ack2"))
        self.assertEqual(self.do(card_tiny_a2, "dev.result", dev_run_id=rid)["error"], "denied")
        self.assertEqual(self.do(card_tiny_a2, "dev.logs", dev_run_id=rid)["error"], "denied")

    def test_cross_task_acceptance_checks_swap_is_denied(self):
        """An auditor holding two review cards cannot cross-apply checks from one task to another."""
        self.bootstrap_standard()
        (self.workspace / "solver.py").write_text("print('a')\n")
        t1 = self.make_work("T-swap-1")
        t2 = self.make_work("T-swap-2")
        self.issue(t1)
        self.issue(t2)
        self.ok(self.do(t1, "task.ack", expected_seq=1, request_key="ack"))
        f1 = self.ok(self.do(t1, "freeze", request_key="frz"))
        self.ok(self.do(t1, "task.done", expected_seq=3, request_key="done"))

        (self.workspace / "solver.py").write_text("print('b')\n")
        self.ok(self.do(t2, "task.ack", expected_seq=1, request_key="ack"))
        f2 = self.ok(self.do(t2, "freeze", request_key="frz"))
        self.ok(self.do(t2, "task.done", expected_seq=3, request_key="done"))
        self.assertNotEqual(f1["checks"], f2["checks"])

        r1 = self.make_review(t1, f1["receipt"])
        r2 = self.make_review(t2, f2["receipt"])
        for r in (r1, r2):
            self.ok(self.do(r, "task.ack", expected_seq=1, request_key="rack"))
            self.ok(self.do(r, "task.start", expected_seq=2, request_key="rstart"))

        swapped = self.do(r1, "task.accept", expected_seq=4, request_key="swap", checks=f2["checks"])
        self.assertFalse(swapped["ok"])
        self.assertEqual(swapped["error"], "denied")
        self.assertEqual(self.ok(self.invoke("seat-alg-1", "task.show", task_id="T-swap-1"))["state"], "delivered")


# ---------------------------------------------------------------------------
# E. Daemon Restart (SIGKILL) & Full Replay Matrix
# ---------------------------------------------------------------------------
class RestartAndReplayTests(DaemonHarness):
    def test_sigkill_replay_across_freeze_report_done_and_accept(self):
        """Verifies exact receipt replay and zero duplicates across SIGKILL for freeze, report, done, accept."""
        self.bootstrap_standard()
        (self.workspace / "solver.py").write_text("print('v1')\n")

        # 1. Freeze + done + accept lifecycle on algorithm + auditor seats.
        work = self.make_work("T-rep-frz")
        self.issue(work)
        self.ok(self.do(work, "task.ack", expected_seq=1, request_key="ack"))
        frz = self.ok(self.do(work, "freeze", request_key="frz-key"))
        # Mutate workspace AFTER freeze, BEFORE SIGKILL.
        (self.workspace / "solver.py").write_text("print('v2-mutated')\n")
        done = self.ok(self.do(work, "task.done", expected_seq=3, request_key="done-key"))
        rev = self.make_review(work, frz["receipt"])
        self.ok(self.do(rev, "task.ack", expected_seq=1, request_key="rack"))
        self.ok(self.do(rev, "task.start", expected_seq=2, request_key="rstart"))
        acc = self.ok(self.do(rev, "task.accept", expected_seq=4, request_key="acc-key", checks=frz["checks"]))

        # 2. Report lifecycle on pi seat.
        rep = self.make_work(
            "T-rep-txt",
            role="pi",
            seat_id="seat-pi-1",
            deliverable="report",
            allowed_verbs=["task.ack", "task.start", "task.done", "report.submit"],
        )
        self.issue(rep)
        self.ok(self.do(rep, "task.ack", expected_seq=1, request_key="ack"))
        rep_receipt = self.ok(self.do(rep, "report.submit", request_key="sub-key", content="hello report"))
        rep_done = self.ok(self.do(rep, "task.done", expected_seq=3, request_key="rep-done-key"))

        snapshot_streams = {
            s: self.records(s)
            for s in ("task-events", "task-outbox", "task-requests", "task-deliveries", "task-decisions", "dev-requests")
        }

        self.kill_and_restart()

        # Replays return identical receipts and append zero records.
        self.assertEqual(self.ok(self.do(work, "freeze", request_key="frz-key")), frz)
        self.assertEqual(self.do(work, "freeze", request_key="frz-key", path="solver.py")["error"], "conflict")
        self.assertEqual(self.ok(self.do(work, "task.done", expected_seq=3, request_key="done-key")), done)
        self.assertEqual(
            self.ok(self.do(rev, "task.accept", expected_seq=4, request_key="acc-key", checks=frz["checks"])),
            acc,
        )
        self.assertEqual(
            self.ok(self.do(rep, "report.submit", request_key="sub-key", content="hello report")),
            rep_receipt,
        )
        self.assertEqual(
            self.do(rep, "report.submit", request_key="sub-key", content="changed")["error"],
            "conflict",
        )
        self.assertEqual(self.ok(self.do(rep, "task.done", expected_seq=3, request_key="rep-done-key")), rep_done)

        for stream, before in snapshot_streams.items():
            self.assertEqual(self.records(stream), before, f"replay modified ledger stream {stream}")

    def test_F7_sigkill_while_dev_runs_queued_must_not_charge_unlaunched_runs(self):
        """[RED -> Must-Fix F7] SIGKILL while runs are queued (never launched) must not deduct full reserved cpu/wall."""
        self.bootstrap_standard()
        (self.workspace / "sleep3.py").write_text("import time; time.sleep(3.0)\n")
        work = self.make_work("T-kill-queue")
        work["budget"].update(dev_runs=10, cpu_seconds=40, wall_seconds=80)
        self.issue(work)
        self.ok(self.do(work, "task.ack", expected_seq=1, request_key="ack"))

        rids = []
        for i in range(6):
            rids.append(self.ok(self.do(
                work, "dev.run",
                request_key=f"kq-{i}",
                catalog=self.tiny_catalog["sha256"],
                instance=self.tiny_cases["odd-pair"],
                entry=["python3", "/solver/sleep3.py"],
                cpu_seconds=5,
                wall_seconds=10,
            ))["dev_run_id"])

        statuses = [self.ok(self.do(work, "dev.result", dev_run_id=r))["status"] for r in rids]
        self.assertIn("queued", statuses, f"expected queued runs before SIGKILL, got {statuses}")

        self.kill_and_restart()

        interrupted = []
        for rid in rids:
            out = self.wait_dev(work, rid)
            if out.get("reason") == "interrupted_before_runner_attempt":
                interrupted.append(out)
        self.assertGreaterEqual(len(interrupted), 1, "expected at least one queued run interrupted before attempt")
        for out in interrupted:
            self.assertEqual(
                out["charged"], {"cpu_seconds": 0, "wall_seconds": 0},
                f"unlaunched queued run {out['dev_run_id']} was charged full reserved budget: {out['charged']}",
            )


if __name__ == "__main__":
    unittest.main()
