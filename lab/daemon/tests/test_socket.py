"""D3 service acceptance through real Unix sockets and durable ledger projections."""

from concurrent.futures import ThreadPoolExecutor
import contextlib
import copy
import hashlib
import io
import json
import os
import pwd
from pathlib import Path
import runpy
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from lab.daemon.client import call
from lab.daemon.registry import Registry
from lab.ledger import Ledger


ROOT = Path(__file__).resolve().parents[3]
DESIGN = ROOT / "docs/design/d3"


def now_ms():
    return time.time_ns() // 1_000_000


def example(name):
    return json.loads((DESIGN / "examples" / (name + ".json")).read_bytes())


def check_exit(code):
    if code:
        raise AssertionError(f"D3 reference vectors failed with status {code}")


class SocketFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp", prefix="d3-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.state = self.base / "state"
        self.sockets = self.base / "sockets"
        self.admin_file = self.base / "admin.token"
        self.admin_token = secrets.token_urlsafe(32)
        self.admin_file.touch(mode=0o600)
        self.admin_file.write_text(self.admin_token)
        self.operator_socket = self.sockets / "admin.sock"
        self.stderr = (self.base / "daemon.log").open("w+")
        self.addCleanup(self.stderr.close)
        self.process = None
        self.addCleanup(self.stop_service)
        self.start_service()
        self.seats = {}
        self.rows = {}

    def start_service(self):
        self.process = subprocess.Popen(
            [sys.executable, "-B", "-m", "lab.daemon.server", "--state", str(self.state),
             "--sockets", str(self.sockets), "--admin-token-file", str(self.admin_file),
             "--test-same-uid"],
            cwd=ROOT, stdout=self.stderr, stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                self.stderr.seek(0)
                self.fail("daemon exited at startup: " + self.stderr.read())
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                try:
                    probe.connect(os.fspath(self.operator_socket))
                    return
                except (FileNotFoundError, ConnectionRefusedError):
                    time.sleep(.02)
        self.fail("daemon did not start listening")

    def stop_service(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=10)

    def admin(self, verb, **params):
        return call(self.operator_socket, self.admin_token, verb, **params)

    def success(self, reply):
        # Registration responses contain an opaque secret. Keep failures concise.
        self.assertTrue(reply.get("ok"), reply.get("error"))
        return reply["result"]

    def denied(self, reply):
        self.assertFalse(reply["ok"])
        self.assertNotIn(reply["error"], ("not_implemented", "internal_error"))

    def register(self, name, *, expires_utc_ms=None, **updates):
        seat = dict(example(name), **updates)
        sid = seat["seat_id"]
        seat["endpoint"] = str(self.sockets / (sid + ".sock"))
        result = self.success(self.admin("seat.register", seat=seat, expires_utc_ms=expires_utc_ms or now_ms()+300_000))
        self.seats[sid] = result
        self.rows[sid] = seat
        return result

    def bootstrap(self):
        self.register("seat-pi-1")
        self.register("seat-algorithm-container")
        self.register("seat-auditor-1")
        self.register("seat-auditor-2")

    def invoke(self, sid, verb, **params):
        cred = self.seats[sid]
        return call(cred["endpoint"], cred["token"], verb,
                    seat_id=sid, generation=cred["generation"], **params)

    def work(self, **updates):
        card = example("task-card-example")
        card.update(deadline_utc_ms=now_ms()+300_000)
        card.update(updates)
        return card

    def issue(self, card):
        return self.success(self.admin("card.issue", card=card))

    def show(self, card):
        return self.success(self.invoke(card["seat_id"], "task.show", task_id=card["task_id"]))

    @staticmethod
    def address(card):
        return {k: card[k] for k in ("task_id", "revision", "attempt")}

    def do(self, card, verb, **params):
        return self.invoke(card["seat_id"], verb, **self.address(card), **params)

    def advance(self, card):
        self.success(self.do(card, "task.ack", expected_seq=1, request_key="ack"))
        self.success(self.do(card, "task.start", expected_seq=2, request_key="start"))

    def deliver(self, card):
        self.advance(card)
        result = self.success(self.admin("delivery.record", **self.address(card),
                                         artifact={"report": "fixture"}, checks={"test-a": "pass"}))
        self.success(self.do(card, "task.done", expected_seq=3, request_key="done"))
        self.assertEqual(self.show(card)["state"], "delivered")
        return result

    def review(self, work, receipt, **updates):
        card = example("task-card-acceptance-example")
        card.update(deadline_utc_ms=now_ms()+300_000,
                    target=dict(self.address(work), receipt=receipt, deliverer_seat=work["seat_id"]))
        card.update(updates)
        self.issue(card)
        return card

    def records(self, stream):
        return Ledger(self.state / "l0").records(stream)


class DaemonSocketTest(SocketFixture):
    @classmethod
    def setUpClass(cls):
        # The generator rewrites schemas/examples and calls sys.exit. Load its
        # *actual* named examples in isolation, leaving the source tree intact.
        with tempfile.TemporaryDirectory() as tmp:
            source = shutil.copy(DESIGN / "make_d3.py", tmp)
            with contextlib.redirect_stdout(io.StringIO()), patch.object(sys, "exit", check_exit):
                reference = runpy.run_path(source)
        cls.negative_histories = reference["EVNEG"]
        cls.reference_chain = reference["CHAIN"]
        cls.negative_objects = reference["NEG"]

    def test_event_vectors_on_management_socket(self):
        original = self.records("task-events")
        self.assertEqual(self.success(self.admin("events.validate", events=self.reference_chain)),
                         {"valid": True, "count": 11})
        unclaimed = example("task-events-unblock-unacknowledged")
        self.assertEqual(self.success(self.admin("events.validate", events=unclaimed)),
                         {"valid": True, "count": 4})
        self.assertEqual(len(self.negative_histories), 8)
        for name, history in self.negative_histories.items():
            with self.subTest(name=name):
                reply = self.admin("events.validate", events=history)
                self.assertFalse(reply["ok"])
                self.assertEqual(reply["error"], "invalid_chain")
        missing_resume = copy.deepcopy(self.reference_chain[:4])
        del missing_resume[-1]["resume_to"]
        self.denied(self.admin("events.validate", events=missing_resume))
        self.assertEqual(original, self.records("task-events"))

    def test_adapter_validation(self):
        for file in sorted((DESIGN / "examples").glob("adapter-*.json")):
            with self.subTest(name=file.name):
                adapter = json.loads(file.read_bytes())
                self.success(self.admin("adapter.validate", adapter=adapter))
        for name, (_, obj) in self.negative_objects.items():
            if obj["schema"] == "lab/agent-adapter@2":
                with self.subTest(name=name):
                    self.assertEqual(self.admin("adapter.validate", adapter=obj).get("error"), "invalid_schema")

    def test_seat_and_card_validation(self):
        self.bootstrap()
        self.register("seat-algorithm-host-restricted", os_user=pwd.getpwuid(os.geteuid()).pw_name)
        for name, (rule, record) in self.negative_objects.items():
            obj = copy.deepcopy(record)
            if obj["schema"] == "lab/task-card@2":
                verb = "card.issue"
                obj["task_id"] = "Invalid"
                obj["deadline_utc_ms"] = now_ms() + 300_000
                args = {"card": obj}
            elif obj["schema"] == "lab/seat@2":
                verb = "seat.register"
                obj.update(seat_id="Invalid", approval="Invalid",
                           endpoint=str(self.sockets / "Invalid.sock"))
                args = {"seat": obj, "expires_utc_ms": now_ms()+300_000}
            else:
                continue
            with self.subTest(name=name):
                rejected = self.admin(verb, **args)
                self.denied(rejected)
                expected = {"schema": "invalid_schema", "cross": "invalid_seat", "card": "invalid_card"}
                self.assertEqual(rejected["error"], expected[rule])
        self.assertFalse(self.records("cards"))
        self.assertEqual(len(self.records("seats")), 5)

    def test_legacy_uid_only_record_keeps_admin_available_for_rotation(self):
        self.stop_service()
        ledger = Ledger(self.state / "l0")
        old_directory = self.base / "old-home" / "sockets"
        registry = Registry(ledger, old_directory, test_same_uid=True)
        seat = example("seat-algorithm-container")
        endpoint = self.sockets / (seat["seat_id"] + ".sock")
        seat["endpoint"] = str(old_directory / endpoint.name)
        approval, credential, old_token = registry.prepare(seat, now_ms() + 300_000)
        for record in (approval, credential):
            del record["socket_gid"]
            record["owner_uid"] = os.geteuid() + 1
        registry.register(seat, approval, credential)

        self.start_service()
        self.assertFalse(endpoint.exists())
        self.assertEqual(stat.S_IMODE(self.operator_socket.stat().st_mode), 0o600)
        replacement = self.register("seat-algorithm-container", generation=2, approval="Rotated")
        self.assertTrue(endpoint.is_socket())
        self.success(self.invoke(replacement["seat_id"], "task.list"))
        self.denied(call(endpoint, old_token, "task.list", seat_id=seat["seat_id"], generation=1))

    def test_identity_projection_rotation_and_revocation(self):
        self.bootstrap()
        a = self.seats["seat-alg-1"]
        b = self.register("seat-algorithm-container", seat_id="seat-alg-B", approval="A-B")
        wa = self.work()
        wb = self.work(seat_id=b["seat_id"], task_id="T-B")
        self.issue(wa)
        self.issue(wb)
        for cred, card in ((a, wa), (b, wb)):
            self.assertEqual(self.show(card)["card"], card)
            self.assertEqual(stat.S_IMODE(os.stat(cred["endpoint"]).st_mode), 0o600)
            listing = self.success(self.invoke(cred["seat_id"], "task.list"))
            self.assertIn(card["task_id"], json.dumps(listing))
            other = wb if card == wa else wa
            self.assertNotIn(other["task_id"], json.dumps(listing))
        for endpoint, token, sid, generation, task in (
                (a["endpoint"], b["token"], a["seat_id"], 1, wa["task_id"]),
                (b["endpoint"], a["token"], a["seat_id"], 1, wa["task_id"]),
                (a["endpoint"], a["token"], b["seat_id"], 1, wa["task_id"]),
                (a["endpoint"], a["token"], a["seat_id"], 2, wa["task_id"]),
                (a["endpoint"], a["token"], a["seat_id"], 1, wb["task_id"])):
            with self.subTest(endpoint=Path(endpoint).name, seat=sid, generation=generation, task=task):
                self.denied(call(endpoint, token, "task.show", seat_id=sid,
                                 generation=generation, task_id=task))
        new = self.register("seat-algorithm-container", generation=2, approval="A-replacement")
        self.denied(call(a["endpoint"], a["token"], "task.show", seat_id=a["seat_id"],
                         generation=1, task_id=wa["task_id"]))
        self.assertEqual(self.show(wa)["card"], wa)
        audit = self.records("daemon-audit")
        self.assertTrue(any(r["credential_id"] == new["credential_id"] and r["ok"]
                            and r["verb"] == "task.show" for r in audit))
        self.assertGreaterEqual(sum(not r["ok"] for r in audit), 6)
        self.success(self.admin("seat.revoke", credential_id=new["credential_id"]))
        self.denied(self.invoke(a["seat_id"], "task.list"))
        # Inspect the complete L0 (CAS, stream files and local index) after actual requests.
        for path in (self.state / "l0").rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                for token in (a["token"], b["token"], new["token"], self.admin_token):
                    self.assertFalse(token.encode() in data, f"plaintext credential in {path.name}")

    def test_token_expiry_and_approval(self):
        expires = now_ms() + 700
        seat = self.register("seat-auditor-1", expires_utc_ms=expires)
        self.success(self.invoke(seat["seat_id"], "task.list"))
        approval, = self.records("approvals")
        persisted, = self.records("seats")
        raw = json.dumps(persisted, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        self.assertEqual(approval["object"], "sha256:" + hashlib.sha256(raw).hexdigest())
        self.assertTrue(approval["subject"])
        self.assertEqual(approval["scope"]["seat_id"], persisted["seat_id"])
        self.assertEqual(approval["scope"]["generation"], 1)
        self.assertLess(approval["issued_utc_ms"], approval["expires_utc_ms"])
        self.assertLessEqual(seat["expires_utc_ms"], approval["expires_utc_ms"])
        time.sleep(max(0, seat["expires_utc_ms"] - now_ms()) / 1000 + .01)
        self.denied(self.invoke(seat["seat_id"], "task.list"))

    def test_inputs_and_dev_verbs_are_card_scoped(self):
        self.bootstrap()
        card = self.work(allowed_verbs=self.rows["seat-alg-1"]["allowed_verbs"])
        self.issue(card)
        self.advance(card)
        inside = card["inputs"][0]
        listed = self.success(self.do(card, "input.list"))
        self.assertIn(inside["digest"], json.dumps(listed))
        path = self.success(self.do(card, "input.path", **inside))
        self.assertEqual(path["path"], f"/inputs/{inside['kind']}/{inside['digest']}")
        self.denied(self.do(card, "input.path", kind="dataset", digest="sha256:"+"f"*64))
        for verb in ("dev.run", "dev.result", "dev.logs", "freeze", "report.submit"):
            with self.subTest(verb=verb):
                self.denied(self.invoke(card["seat_id"], verb))
        before = self.show(card)
        self.do(card, "task.done", expected_seq=3, request_key="premature")
        self.assertEqual(self.show(card)["state"], before["state"])

    def test_targeted_acceptance_and_card_scoped_dev_run(self):
        self.bootstrap()
        work = self.work()
        self.issue(work)
        # The positive dev.run case now executes on Docker in test_dev_socket.
        # Without a task, the same algorithm seat must still be refused.
        self.denied(self.invoke(work["seat_id"], "dev.run"))
        self.register("seat-algorithm-container", seat_id="seat-alg-2", approval="A-0002")
        self.success(self.invoke("seat-alg-2", "task.list"))     # case 10
        delivered = self.deliver(work)
        review = self.review(work, delivered["receipt"])
        coords = self.address(review)
        decision = dict(request_key="accept", expected_seq=4, checks=delivered["checks"])
        self.denied(self.invoke("seat-aud-2", "task.accept", **coords, **decision))  # case 3
        self.denied(self.invoke("seat-aud-2", "deliverable.read"))                   # case 4
        self.denied(self.do(work, "task.accept", **decision))                        # case 5
        self.denied(self.invoke("seat-aud-2", "deliverable.read", **coords))
        self.advance(review)
        result = self.success(self.do(review, "deliverable.read"))                   # case 2
        self.assertEqual(result["receipt"], delivered["receipt"])
        self.assertEqual(result["artifact_content"], {"report": "fixture"})
        self.assertEqual(result["checks_content"], {"test-a": "pass"})
        self.success(self.do(review, "task.accept", **decision))                     # case 1
        self.assertEqual(self.show(work)["state"], "accepted")

    def test_acknowledged_review_read_and_direct_decision_implicitly_start(self):
        self.bootstrap()
        for read_first in (True, False):
            with self.subTest(read_first=read_first):
                work = self.work(task_id=f"T-work-{int(read_first)}")
                self.issue(work)
                delivered = self.deliver(work)
                review = self.review(work, delivered["receipt"], task_id=f"T-review-{int(read_first)}")
                self.success(self.do(review, "task.ack", request_key="ack", expected_seq=1))
                seq = self.show(work)["seq"]
                if read_first:
                    read = self.success(self.do(review, "deliverable.read"))
                    self.assertEqual(read["target_seq"], seq)
                    self.assertEqual(self.show(review)["state"], "in_progress")
                decision = {"request_key": "decide", "checks": delivered["checks"], "expected_seq": seq}
                result = self.success(self.do(review, "task.accept", **decision))
                self.assertEqual(result["state"], "accepted")
                expected = ["issued", "acknowledged", "in_progress", "delivered"]
                self.assertEqual([event["to"] for event in self.show(review)["events"]], expected)
                self.stop_service()
                self.start_service()
                self.assertEqual(self.success(self.do(review, "task.accept", **decision)), result)
                self.assertEqual([event["to"] for event in self.show(review)["events"]], expected)

    def test_report_revision_uses_latest_draft_across_restart(self):
        self.bootstrap()
        card = self.work(task_id="T-report", role="pi", seat_id="seat-pi-1", deliverable="report",
                         allowed_verbs=["task.ack", "task.start", "task.done", "report.submit"])
        self.issue(card)
        self.advance(card)
        def submit(key, content):
            return self.success(self.do(card, "report.submit", request_key=key, content=content))
        first = submit("r1", "one")
        second = submit("r2", "two")
        self.assertNotEqual(first["receipt"], second["receipt"])
        self.stop_service()
        self.start_service()
        self.assertEqual(submit("r1", "one"), first)
        done = self.success(self.do(card, "task.done", request_key="done", expected_seq=3))
        self.assertEqual(done["state"], "delivered")
        self.assertEqual(self.show(card)["events"][-1]["evidence"], second["receipt"])
        self.assertEqual(submit("r2", "two"), second)
        self.assertEqual(len(self.records("task-deliveries")), 2)
        self.denied(self.do(card, "report.submit", request_key="r3", content="three"))

    def test_reject_binds_frozen_checks_and_reason(self):
        self.bootstrap()
        work = self.work()
        self.issue(work)
        delivered = self.deliver(work)
        review = self.review(work, delivered["receipt"])
        self.advance(review)
        decide = dict(expected_seq=4, request_key="decision", checks=delivered["checks"])
        self.denied(self.do(review, "task.reject", **decide))
        self.denied(self.do(review, "task.accept", **dict(decide, checks="sha256:"+"f"*64)))
        self.assertEqual(self.show(work)["state"], "delivered")
        self.success(self.do(review, "task.reject", **decide, reason="manual criterion failed"))
        self.assertEqual(self.show(work)["state"], "rejected")

    def test_pi_cannot_accept_own_delivery(self):
        self.bootstrap()
        work = self.work(task_id="T-PI", seat_id="seat-pi-1", role="pi",
                         deliverable="report", allowed_verbs=["task.ack", "task.start",
                                                              "task.done", "report.submit"])
        # Leave capacity for the separate review card so this test reaches
        # the self-acceptance check under v0.5.1 reservation semantics.
        work["budget"]["tokens"] = {"enforcement": "hard", "limit": 100_000}
        self.issue(work)
        delivered = self.deliver(work)
        review = self.review(work, delivered["receipt"], role="pi", seat_id="seat-pi-1")
        self.advance(review)
        self.denied(self.do(review, "task.accept", expected_seq=4, request_key="accept",
                            checks=delivered["checks"]))                              # case 6
        self.assertEqual(self.show(work)["state"], "delivered")

    def test_new_delivery_invalidates_previous_acceptance_card(self):
        self.bootstrap()
        work = self.work()
        self.issue(work)
        old = self.deliver(work)
        review = self.review(work, old["receipt"])
        self.advance(review)
        revised = dict(work, revision=2, attempt=2, goal="revised experiment")
        self.issue(revised)
        self.success(self.do(revised, "task.ack", expected_seq=5, request_key="ack"))
        self.success(self.do(revised, "task.start", expected_seq=6, request_key="start"))
        new = self.success(self.admin("delivery.record", **self.address(revised),
                                     artifact={"report": "revised"}, checks={"test-b": "pass"}))
        self.success(self.do(revised, "task.done", expected_seq=7, request_key="done"))
        self.denied(self.do(review, "deliverable.read"))
        self.denied(self.do(review, "task.accept", expected_seq=8, request_key="accept",
                            checks=new["checks"]))                                    # case 7
        self.assertEqual(self.show(revised)["state"], "delivered")

    def test_assignee_resumes_unclaimed_card_in_same_attempt(self):
        self.bootstrap()
        work = self.work()
        self.issue(work)
        self.success(self.do(work, "task.block", expected_seq=1, request_key="wait", reason="hold"))
        blocked = self.show(work)
        self.denied(self.do(dict(work, attempt=2), "task.unblock", expected_seq=2, request_key="resume"))
        self.assertEqual(self.show(work), blocked)
        self.success(self.do(work, "task.unblock", expected_seq=2, request_key="resume"))
        self.success(self.do(work, "task.ack", expected_seq=3, request_key="claim"))
        events = self.show(work)["events"]
        expected = example("task-events-unblock-unacknowledged")
        fields = ("seq", "from", "to", "attempt", "revision", "actor")
        self.assertEqual([[e[k] for k in fields] for e in events],
                         [[e[k] for k in fields] for e in expected])
        self.assertEqual({e["card"] for e in events}, {events[0]["card"]})

    def test_concurrent_acknowledgements_commit_once(self):
        self.bootstrap()
        card = self.work()
        self.issue(card)
        barrier = threading.Barrier(2)

        def acknowledge(key):
            barrier.wait(timeout=5)
            return self.do(card, "task.ack", request_key=key, expected_seq=1)

        keys = ["first", "second"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(acknowledge, keys))
        self.assertEqual(sorted(r["ok"] for r in responses), [False, True])
        index = next(i for i, r in enumerate(responses) if r["ok"])
        self.assertEqual(responses[1-index]["error"], "stale")
        self.assertEqual(self.do(card, "task.ack", request_key=keys[index], expected_seq=1),
                         responses[index])
        self.assertEqual([e["to"] for e in self.records("task-events")], ["issued", "acknowledged"])

    def test_sigkill_replays_chain_and_original_receipt(self):
        self.bootstrap()
        work = self.work()
        self.issue(work)
        ack_request = dict(request_key="ack", expected_seq=1)
        receipt = self.success(self.do(work, "task.ack", **ack_request))
        self.success(self.do(work, "task.start", expected_seq=2, request_key="start"))
        self.success(self.do(work, "task.block", expected_seq=3, request_key="block", reason="hold"))
        before = self.show(work)
        self.assertEqual(before["state"], "blocked")
        streams = ("task-events", "task-outbox", "task-requests")
        records = {s: self.records(s) for s in streams}
        self.assertEqual([len(records[s]) for s in streams], [4, 4, 4])
        self.process.kill()
        self.assertEqual(self.process.wait(timeout=10), -signal.SIGKILL)
        self.start_service()
        self.assertEqual(self.show(work), before)
        self.assertEqual(self.success(self.do(work, "task.ack", **ack_request)), receipt)
        self.denied(self.do(work, "task.start", **ack_request))
        self.denied(self.do(work, "task.unblock", expected_seq=3, request_key="stale"))
        self.assertEqual({s: self.records(s) for s in streams}, records)
        self.success(self.do(work, "task.unblock", expected_seq=4, request_key="resume"))
        self.assertEqual(self.show(work)["state"], "in_progress")
        for stream in streams:
            self.assertEqual(len(self.records(stream)), 5)


if __name__ == "__main__":
    unittest.main()
