"""M1-9b acceptance through a real seat socket, DockerBackend, and production referee."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import signal
import threading
import time

from lab.daemon.tests.test_socket import ROOT, SocketFixture
from lab.ledger import Ledger
from lab.referee.service import Referee
from lab.sandbox import DEFAULT_SOLVER_IMAGE, DockerClient, ensure_solver_image


PACKAGE = ROOT / "packages/scheduling"
BGA = ROOT / "solvers/bga"
BGA_ENTRY = ["python3", "-B", "-m", "solvers.bga", "--mode", "oneshot"]


def sha256(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


class DevSocketTest(SocketFixture):
    @classmethod
    def setUpClass(cls):
        ensure_solver_image(DEFAULT_SOLVER_IMAGE)
        cls.catalog = json.loads((PACKAGE / "releases.lock.json").read_bytes())["releases"]["tiny-v1.1"]["catalog"]
        cls.cases = {row["name"]: row["instance"]["sha256"]
                     for row in json.loads((PACKAGE / cls.catalog["path"]).read_bytes())["entries"]}

    def setUp(self):
        super().setUp()
        self.workspace = self.base / "work"
        package = self.workspace / "solvers/bga"
        package.mkdir(parents=True)
        # The actual package used by the paper-faithful BGA CLI, including its decoder.
        for name in ("__init__.py", "__main__.py", "bga.py", "decoder.py", "model.py", "cli.py"):
            (package / name).write_bytes((BGA / name).read_bytes())
        self.register("seat-pi-1")
        self.register("seat-algorithm-container", workspace=str(self.workspace))
        self.register("seat-auditor-1")

    def start_card(self, task_id="T-dev", **changes):
        work = self.work(task_id=task_id, inputs=[{"kind": "dataset", "digest": self.catalog["sha256"]}])
        work["budget"].update(dev_runs=3, cpu_seconds=60, wall_seconds=60)
        work.update(changes)
        self.issue(work)
        self.advance(work)
        return work

    def arguments(self, key, case="odd-pair", **changes):
        return {"request_key": key, "catalog": self.catalog["sha256"], "instance": self.cases[case],
                "entry": BGA_ENTRY, "seed": 1, "params": {"decoder": "faithful", "pop_size": 12, "max_iter": 8},
                "wall_seconds": 5, "cpu_seconds": 5, **changes}

    def run_id(self, card, args):
        return self.success(self.do(card, "dev.run", **args))["dev_run_id"]

    def terminal(self, card, run_id):
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            result = self.success(self.do(card, "dev.result", dev_run_id=run_id))
            if result["status"] in ("completed", "failed"):
                return result
            self.assertIn(result["status"], ("queued", "running"))
            time.sleep(.08)
        self.fail(f"no terminal result for {run_id}")

    def check_bga(self, card, run_id, objective):
        result = self.terminal(card, run_id)
        self.assertEqual((result["status"], result["verdict"], result["objective"]),
                         ("completed", "valid", objective), result)
        self.assertGreater(result["usage"]["wall_seconds"], 0)
        self.assertGreaterEqual(result["usage"]["cpu_seconds"], 0)
        # Follow this dev.run to its own signed verdict and production selection.
        ref = Referee(self.state / "dev-runs" / run_id)
        selection, = ref.ledger.records("selections")
        verdict, = ref.ledger.records("verdicts")
        self.assertTrue(ref.verify_signature(verdict))
        self.assertEqual((selection["outcome"], verdict["objective"]), ("selected", objective))
        self.assertEqual(result["runner_run_id"], selection["run_id"])
        return result

    def test_three_bga_runs_on_two_instances_and_concurrent_last_slot(self):
        work = self.start_card()
        other_card = self.start_card("T-other")
        first = self.arguments("first")
        id1 = self.run_id(work, first)
        self.assertEqual(self.run_id(work, first), id1)
        self.denied(self.do(work, "dev.run", **dict(first, seed=2)))
        self.check_bga(work, id1, 10)
        id2 = self.run_id(work, self.arguments("second", "buffer-detour"))
        self.check_bga(work, id2, 8)
        barrier = threading.Barrier(2)
        def last(key):
            barrier.wait(timeout=5)
            return self.do(work, "dev.run", **self.arguments(key))
        with ThreadPoolExecutor(max_workers=2) as pool:
            answers = list(pool.map(last, ("third-a", "third-b")))
        self.assertEqual(sorted(answer["ok"] for answer in answers), [False, True])
        accepted, = [a for a in answers if a["ok"]]
        rejected, = [a for a in answers if not a["ok"]]
        self.assertEqual(rejected["error"], "budget_exhausted")
        id3 = accepted["result"]["dev_run_id"]
        self.assertEqual(len({id1, id2, id3}), 3)
        self.check_bga(work, id3, 10)
        self.assertEqual(self.show(work)["state"], "budget_exhausted")
        self.assertEqual(self.run_id(work, first), id1)
        self.denied(self.do(other_card, "dev.run", **self.arguments("frozen-seat")))
        self.assertEqual(len(self.records("dev-admissions")), 3)
        budget_events = [e for e in self.records("task-events")
                         if e["to"] == "budget_exhausted" and e["task_id"] == work["task_id"]]
        self.assertEqual(len(budget_events), 1)
        self.assertEqual(budget_events[0]["actor"]["kind"], "service")

    def test_empty_cpu_or_wall_budget_exhausts_without_admission(self):
        for meter in ("cpu_seconds", "wall_seconds"):
            with self.subTest(meter=meter):
                sid = f"alg-{meter}"
                self.register("seat-algorithm-container", seat_id=sid, approval=f"approve-{meter}",
                              workspace=str(self.workspace))
                budget = dict(self.work()["budget"], dev_runs=3, cpu_seconds=60, wall_seconds=60)
                budget[meter] = 0
                work = self.start_card(f"T-{meter}", seat_id=sid, budget=budget)
                denied = self.do(work, "dev.run", **self.arguments("zero"))
                self.assertEqual(denied.get("error"), "budget_exhausted")
                event = self.show(work)["events"][-1]
                self.assertEqual((event["to"], event["reason"]), ("budget_exhausted", meter))
        self.assertEqual(self.records("dev-admissions"), [])

    def test_running_solver_uses_last_cpu_second_and_freezes_seat(self):
        budget = dict(self.work()["budget"], cpu_seconds=1, wall_seconds=8, dev_runs=3)
        work = self.start_card("T-metered", budget=budget)
        other = self.start_card("T-other")
        (self.workspace / "math_work.py").write_text(
            "#!/usr/local/bin/python3\n"
            "import time\n"
            "until = time.process_time() + 1.6\n"
            "while time.process_time() < until:\n"
            "    sum(i*i for i in range(1000))\n"
        )
        run_id = self.run_id(work, self.arguments("cpu", entry=["/solver/math_work.py"],
                                                  cpu_seconds=1, wall_seconds=8))
        result = self.terminal(work, run_id)
        self.assertEqual(result["budget_exhausted"], "cpu_seconds", result)
        self.assertEqual(result["usage"]["source"], "cgroup_v2_cpu_stat")
        self.assertGreater(result["usage"]["cpu_seconds"], 0)
        self.assertLess(result["usage"]["wall_seconds"], budget["wall_seconds"])
        event = self.show(work)["events"][-1]
        self.assertEqual((event["to"], event["reason"], event["actor"]["kind"]),
                         ("budget_exhausted", "cpu_seconds", "service"))
        self.assertEqual(self.do(other, "dev.run", **self.arguments("frozen"))["error"], "budget_exhausted")
        self.assertEqual(len(self.records("dev-admissions")), 1)

    def test_reissue_releases_seat_budget_freeze(self):
        limit = dict(self.work()["budget"], cpu_seconds=0)
        exhausted = self.start_card("T-short", budget=limit)
        other = self.start_card("T-second", deliverable="report",
                                allowed_verbs=["task.ack", "task.start", "task.done", "report.submit"])
        self.assertEqual(self.do(exhausted, "dev.run", **self.arguments("run"))["error"], "budget_exhausted")
        submission = {"request_key": "deliver", "content": "same seat, separate task"}
        self.assertEqual(self.do(other, "report.submit", **submission)["error"], "budget_exhausted")
        self.assertEqual(self.records("task-deliveries"), [])
        renewed = dict(exhausted, revision=2, attempt=2, budget=dict(limit, cpu_seconds=5))
        self.issue(renewed)
        self.assertEqual(self.show(renewed)["state"], "issued")
        self.success(self.do(other, "report.submit", **submission))
        self.success(self.do(renewed, "task.ack", expected_seq=5, request_key="reclaim"))
        self.assertEqual(self.records("dev-admissions"), [])

    def test_run_freeze_done_read_accept_and_ownership(self):
        work = self.start_card()
        self.denied(self.do(work, "dev.run", **self.arguments("unknown", instance="sha256:" + "f"*64)))
        self.denied(self.do(work, "dev.run", **self.arguments("unassigned", catalog="sha256:" + "b"*64)))
        self.denied(self.do(work, "freeze", request_key="outside", path=str(self.base)))
        self.assertEqual(self.records("dev-admissions"), [])
        self.assertEqual(self.records("task-deliveries"), [])
        # The same faithful BGA CLI emits a long progress stream for the log cap.
        (self.workspace / "logged.py").write_text(
            "from solvers.bga.cli import main\nfrom pathlib import Path\n"
            "code = main()\n"
            "with Path('/output/progress.jsonl').open('a') as f:\n"
            "    f.write('{\"note\":\"fixture\"}\\n' * 1200)\nraise SystemExit(code)\n"
        )
        run_id = self.run_id(work, self.arguments("only", entry=["python3", "/solver/logged.py", "--mode", "oneshot"]))
        self.check_bga(work, run_id, 10)
        logs = self.success(self.do(work, "dev.logs", dev_run_id=run_id))
        self.assertTrue(logs["logs"]["truncated"])
        self.assertGreater(len(logs["logs"]["progress"]), 0)
        self.assertLessEqual(len(logs["logs"]["progress"].encode()), logs["logs"]["limit_bytes"])
        self.assertLessEqual(logs["logs"]["limit_bytes"], 16 * 1024)
        other_root = self.base / "other-work"
        other_root.mkdir()
        self.register("seat-algorithm-container", seat_id="OtherAlg", approval="OtherApproval",
                      workspace=str(other_root))
        other = self.start_card("T-other", seat_id="OtherAlg")
        unrelated = self.start_card("T-unrelated")
        for card in (other, unrelated):
            for verb in ("dev.result", "dev.logs"):
                with self.subTest(task=card["task_id"], verb=verb):
                    self.denied(self.do(card, verb, dev_run_id=run_id))
        frozen = self.success(self.do(work, "freeze", request_key="freeze-1"))
        original = (BGA / "decoder.py").read_bytes()
        (self.workspace / "solvers/bga/decoder.py").write_bytes(b"# changed after freeze\n")
        self.assertEqual(frozen, self.success(self.do(work, "freeze", request_key="freeze-1")))
        self.assertEqual(self.do(work, "freeze", request_key="freeze-1", path="solvers/bga")["error"], "conflict")
        self.success(self.do(work, "task.done", expected_seq=3, request_key="done"))
        review = self.review(work, frozen["receipt"])
        self.advance(review)
        result = self.success(self.do(review, "deliverable.read"))
        self.assertEqual(result["receipt"], frozen["receipt"])
        self.assertEqual(result["checks_content"]["bundle"], frozen["artifact"])
        run_evidence, = result["checks_content"]["runs"]
        self.assertEqual((run_evidence["dev_run_id"], run_evidence["instance"],
                          run_evidence["verdict"], run_evidence["objective"]),
                         (run_id, self.cases["odd-pair"], "valid", 10))
        self.assertEqual(result["artifact_content"]["files"]["solvers/bga/decoder.py"], sha256(original))
        self.assertEqual(base64.b64decode(result["artifact_files"]["solvers/bga/decoder.py"], validate=True), original)
        self.success(self.do(review, "task.accept", expected_seq=4, checks=frozen["checks"], request_key="accept"))
        self.assertEqual(self.show(work)["state"], "accepted")

    def test_frozen_machine_checks_use_signed_objective_and_report_changed_bundle(self):
        check = self.work()["acceptance"]["machine_checks"][0]
        criteria = [check, dict(check, predicate="objective_at_most", threshold=5),
                    dict(check, checker_id="lab-receipt", version="1", predicate="receipt_exists", threshold=None)]
        work = self.start_card(acceptance={"machine_checks": criteria, "human_criteria": []})
        self.check_bga(work, self.run_id(work, self.arguments("measurement")), 10)
        first = self.success(self.do(work, "freeze", request_key="first-freeze"))
        ledger = Ledger(self.state / "l0")
        recorded = json.loads(ledger.get(first["checks"]))
        self.assertEqual([r["status"] for r in recorded["results"]], ["missing", "failed", "passed"])
        self.assertEqual([len(recorded["coverage"][k]) for k in ("required", "covered", "missing")], [6, 1, 5])
        self.assertEqual(recorded["runs"][0]["objective"], 10)
        (self.workspace / "version.txt").write_text("a different final artifact")
        second = self.success(self.do(work, "freeze", request_key="changed-freeze"))
        self.assertNotEqual(first["artifact"], second["artifact"])
        self.success(self.do(work, "task.done", expected_seq=3, request_key="done"))
        review = self.review(work, second["receipt"])
        self.advance(review)
        visible = self.success(self.do(review, "deliverable.read"))
        self.assertEqual(visible["checks"], second["checks"])
        self.assertEqual(visible["machine_checks"], "missing")
        self.assertIn("changed_bundle_without_matching_witness", visible["checks_content"]["warnings"])
        self.assertEqual(visible["checks_content"]["runs"], [])
        self.success(self.do(review, "task.reject", expected_seq=4, checks=second["checks"],
                             reason="changed code lacks signed witnesses", request_key="reject"))
        decision, = ledger.records("task-decisions")
        self.assertEqual(decision["target_check_status"], "missing")
        self.assertEqual(decision["decision_checks"]["summary"], "passed")

    def test_report_receipt_replays_and_can_be_read(self):
        report = self.work(task_id="T-report", role="pi", seat_id="seat-pi-1", deliverable="report",
                           allowed_verbs=["report.submit", "task.ack", "task.start", "task.done"])
        self.issue(report)
        self.success(self.do(report, "task.ack", expected_seq=1, request_key="ack"))
        content = "开发观察\nodd-pair = 10\n"
        request = dict(request_key="report#1", content=content)
        self.assertEqual(self.do(report, "report.submit", **dict(request, request_key="ack"))["error"], "conflict")
        receipt = self.success(self.do(report, "report.submit", **request))
        self.assertEqual(receipt, self.success(self.do(report, "report.submit", **request)))
        self.denied(self.do(report, "report.submit", **dict(request, content=content+"更改")))
        self.assertEqual(len(self.records("task-deliveries")), 1)
        self.assertEqual([e["to"] for e in self.show(report)["events"]],
                         ["issued", "acknowledged", "in_progress"])
        conflict = self.do(report, "task.done", expected_seq=3, request_key=request["request_key"])
        self.assertEqual(conflict["error"], "conflict")
        self.success(self.do(report, "task.done", expected_seq=3, request_key="report-done"))
        review = self.review(report, receipt["receipt"])
        self.success(self.do(review, "task.ack", expected_seq=1, request_key="review-ack"))
        body = self.success(self.do(review, "deliverable.read"))["artifact_content"]
        self.assertEqual((body["content"], body["content_digest"]), (content, sha256(content.encode())))

    def test_sigkill_during_solver_replays_run_without_new_charge(self):
        work = self.start_card()
        # A benign long-running solver writes a ready marker from inside Docker.
        (self.workspace / "wait.py").write_text(
            "from pathlib import Path\nimport time\n"
            "Path('/output/progress.jsonl').write_text('solver-ready\\n')\ntime.sleep(20)\n"
        )
        args = self.arguments("interrupted", entry=["python3", "/solver/wait.py"],
                              cpu_seconds=10, wall_seconds=10)
        run_id = self.run_id(work, args)
        started = False
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            for progress in self.state.rglob("output/progress.jsonl"):
                if progress.read_bytes() != b"solver-ready\n":
                    continue
                state = json.loads((progress.parents[1] / ".docker/state.json").read_bytes())
                started = DockerClient().inspect_container(state["container_id"])["State"]["Running"]
                if started:
                    break
            if started:
                break
            time.sleep(.04)
        self.assertTrue(started, "solver-ready marker must come from a running Docker container")
        charges = self.records("dev-admissions")
        self.assertEqual(len(charges), 1)
        self.process.kill()
        self.assertEqual(self.process.wait(timeout=10), -signal.SIGKILL)
        self.start_service()
        self.assertEqual(self.run_id(work, args), run_id)
        result = self.terminal(work, run_id)
        self.assertIn(result["status"], ("completed", "failed"))
        self.assertEqual(self.run_id(work, args), run_id)
        self.assertEqual(self.records("dev-admissions"), charges)
        self.assertEqual(len(self.records("dev-outcomes")), 1)
