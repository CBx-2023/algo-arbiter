import contextlib
import http.client
import subprocess
import sys
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest

from lab.gateway.meter import Authority, Denied, GLOBAL_LIMIT, Meter, MODEL, now_ms
from lab.gateway.server import FAKE_KEY, Gateway, GatewayServer, Handler, Upstream, encode, payload, sha
from lab.ledger import Ledger


@contextlib.contextmanager
def running(server):
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
    t.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        t.join(2)


class FixtureUpstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        s = self.server
        s.calls += 1
        s.authorization = self.headers.get("Authorization")
        s.received = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        s.arrived.set()
        s.release.wait(3)
        raw = encode(s.reply)
        self.send_response(s.status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class GatewayFixture(unittest.TestCase):
    """A daemon L0, a meter and HTTP helpers; no tests of its own, so other modules can reuse it."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = Ledger(self.root / "daemon-l0")
        self.state = self.root / "gateway"
        self.meter = Meter(self.state, Authority(self.source.root))
        self.at = now_ms() + 300_000

    def register(self, sid, generation, limit, turns):
        budgets = {"tokens": {"enforcement": "hard", "limit": limit}, "max_turns": turns}
        tag = f"{sid}-{generation}"
        cid = "c-" + tag
        seat = {"seat_id": sid, "generation": generation, "side": "container", "role": "algorithm",
                "model": MODEL, "approval": tag, "budget": budgets}
        self.source.append("seats", seat, tag)
        self.source.append("approvals", {"id": tag, "expires_utc_ms": self.at, "object": "sha256:" + sha(json.dumps(seat, sort_keys=True, separators=(",", ":")).encode()),
                                       "scope": {"seat_id": sid, "generation": generation}}, tag)
        self.source.append("seat-credentials", {"seat_id": sid, "credential_id": cid, "generation": generation,
                                                "expires_utc_ms": self.at}, tag)
    def grant(self, sid="worker", tid="task", limit=200_000, generation=1, seat_limit=None):
        self.register(sid, generation, seat_limit or limit, 24)
        tag = f"{sid}-{generation}"
        budgets = {"tokens": {"enforcement": "hard", "limit": limit}, "max_turns": 24}
        card = {"task_id": tid, "revision": 1, "attempt": 1, "seat_id": sid, "role": "algorithm",
                "deadline_utc_ms": self.at, "budget": budgets}
        card_hash = "sha256:" + sha(json.dumps(card, sort_keys=True, separators=(",", ":")).encode())
        self.source.append("cards", card, card_hash)
        self.source.append("task-events", {"task_id": tid, "revision": 1, "attempt": 1, "to": "issued",
                                          "card": card_hash}, tag + tid)
        return self.meter.issue(sid, generation, tid)

    def http_fixture(self):
        fake = ThreadingHTTPServer(("127.0.0.1", 0), FixtureUpstream)
        fake.calls, fake.status = 0, 200
        fake.arrived, fake.release = threading.Event(), threading.Event()
        fake.release.set()
        fake.reply = {"choices": [{"message": {"role": "assistant", "content": "answer-marker"}, "finish_reason": "stop"}],
                      "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12}}
        port = self.enter_server(fake)
        gw = GatewayServer(("127.0.0.1", 0), Handler)
        gw.gateway = Gateway(self.meter, Upstream(FAKE_KEY, f"http://127.0.0.1:{port}/v1/chat/completions"))
        endpoint = self.enter_server(gw)

        def post(token, key, **updates):
            conn = http.client.HTTPConnection("127.0.0.1", endpoint, timeout=5)
            try:
                obj = {"model": MODEL, "messages": [{"role":"user", "content":"private-input-marker"}],
                       "max_tokens": 128, **updates}
                conn.request("POST", "/v1/chat/completions", encode(obj), headers={
                    "Authorization":"Bearer " + token, "Idempotency-Key": key, "Content-Type":"application/json"})
                result = conn.getresponse()
                return result.status, json.loads(result.read())
            finally:
                conn.close()
        return fake, post

    def enter_server(self, server):
        context = running(server)
        port = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        return port


class GatewayTest(GatewayFixture):
    def test_usage_and_no_content_in_storage(self):
        token = self.grant()
        fake, post = self.http_fixture()
        code, response = post(token, "private-key-marker")
        self.assertEqual(code, 200)
        self.assertEqual(response["choices"][0]["message"], fake.reply["choices"][0]["message"])
        self.assertEqual(response["usage"], fake.reply["usage"])
        self.assertEqual(fake.received["thinking"], {"type":"disabled"})
        self.assertEqual(fake.authorization, "Bearer " + FAKE_KEY.decode())
        self.assertEqual(post(token, "private-key-marker")[0], 409)
        self.assertEqual(fake.calls, 1)
        self.assertEqual(self.meter.report()["total_tokens"], 12)
        for path in self.state.rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                for marker in (FAKE_KEY, token.encode(), b"private-input-marker", b"private-key-marker", b"answer-marker"):
                    self.assertNotIn(marker, data)

    def test_allowlist_and_generation_and_card_state(self):
        token = self.grant()
        fake, post = self.http_fixture()
        self.assertEqual(post(token, "m", model="other")[0], 403)
        self.assertEqual(post(token, "f", tools=[{"type":"web_search"}])[0], 400)
        self.assertEqual(post(token, "think", thinking={"type":"enabled"})[0], 403)
        fresh = self.grant(generation=2)
        self.assertEqual(post(token, "old")[0], 403)
        self.assertEqual(post(fresh, "new")[0], 200)
        event = self.source.records("task-events")[-1]
        self.source.append("task-events", dict(event, to="delivered"), "close")
        self.assertEqual(post(fresh, "closed")[0], 403)
        self.assertEqual(fake.calls, 1)

    def test_concurrent_http_reservations_and_recovery(self):
        token = self.grant(limit=1800)
        fake, post = self.http_fixture()
        fake.release.clear()
        responses = []
        t = threading.Thread(target=lambda: responses.append(post(token, "first")))
        t.start()
        self.assertTrue(fake.arrived.wait(2))
        try:
            self.assertEqual(post(token, "second")[0], 429)
            reboot = Meter(self.state, self.meter.authority)
            self.assertGreater(reboot.report()["reserved_unconfirmed"], 1000)
            with self.assertRaisesRegex(Denied, "token_limit"):
                reboot.reserve(token, "third", 1200, MODEL, "00000000")
        finally:
            fake.release.set()
            t.join(3)
        self.assertEqual(responses[0][0], 200)
        self.assertEqual(post(token, "second")[0], 200)
        self.assertEqual(self.meter.report()["global_committed"], 24)

    def test_global_across_seats_and_card_across_tokens(self):
        t1 = self.grant(limit=GLOBAL_LIMIT)
        t2 = self.grant(sid="worker2", tid="task2", limit=GLOBAL_LIMIT)
        self.meter.reserve(t1, "first", GLOBAL_LIMIT - 1000, MODEL, "00000000")
        self.meter.reserve(t2, "balance", 1000, MODEL, "00000000")
        with self.assertRaisesRegex(Denied, "global_token_limit"):
            self.meter.reserve(t2, "beyond", 1, MODEL, "00000000")
        self.assertEqual(self.meter.report()["global_committed"], GLOBAL_LIMIT)
        self.assertEqual(GLOBAL_LIMIT, 5_000_000)  # D-016

    def test_distinct_seat_and_card_limits_across_token_rotation(self):
        token = self.grant(limit=2000, seat_limit=4000)
        next_token = self.meter.issue("worker", 1, "task")
        self.meter.reserve(token, "card", 2000, MODEL, "00000000")
        with self.assertRaisesRegex(Denied, "card_token_limit"):
            self.meter.reserve(next_token, "more", 1, MODEL, "00000000")
        # Grant the same seat its independent second task. Both card scopes
        # still share the same seat and deployment-wide charges.
        second = self.grant(tid="task2", limit=3000, seat_limit=4000)
        with self.assertRaisesRegex(Denied, "seat_token_limit"):
            self.meter.reserve(second, "other-card", 2001, MODEL, "00000000")

    def test_no_following_provider_redirect_and_no_reflected_body(self):
        token = self.grant()
        fake, post = self.http_fixture()
        fake.status = 307
        fake.reply = {"error":{"message":"untrusted provider diagnostic"}}
        status, answer = post(token, "redirect")
        self.assertEqual((status, answer["error"]["code"]), (502, "upstream_http_307"))
        self.assertEqual(fake.calls, 1)
        self.assertNotIn("untrusted", json.dumps(answer))
        self.assertGreater(self.meter.report()["reserved_unconfirmed"], 0)

    def test_two_segments_share_seat_turns_and_previous_usage(self):
        first = self.grant()
        fake, post = self.http_fixture()
        # A real pre-B18c record has no turn-limit metadata. Even an interrupted
        # reservation counts against both turns and held tokens on restart.
        legacy = self.meter.authorize(first)
        del legacy["seat_turn_limit"], legacy["card_turn_limit"]
        legacy.update(request_id="old-pending", reserved_tokens=40, model=MODEL,
                      key_fingerprint="00000000", admitted_ms=now_ms())
        self.meter.ledger.append("gateway-reservations", legacy, legacy["request_id"])
        for i in range(23):
            self.assertEqual(post(first, f"one-{i}")[0], 200)
        self.assertEqual(post(first, "too-many")[0], 429)
        self.assertEqual(fake.calls, 23)

        self.meter = Meter(self.state, self.meter.authority)
        # The operator approved 48 total seat turns. Credential rotation alone
        # cannot reset the current card's already-consumed 24 turns.
        self.register("worker", 2, 200_000, 48)
        rotated = self.meter.issue("worker", 2, "task")
        self.assertEqual(post(rotated, "same-attempt")[1]["error"]["code"], "card_turn_limit")
        with self.assertRaises(Denied):
            self.meter.authorize(first)

        original, = self.source.records("task-events")
        self.source.append("task-events", dict(original, attempt=2), "task/2")
        with self.assertRaises(Denied):
            self.meter.authorize(rotated)
        second = self.meter.issue("worker", 2, "task")
        grant = self.meter.authorize(second)
        self.assertEqual((grant["attempt"], grant["card"], grant["card_turn_limit"]), (2, original["card"], 24))
        with self.assertRaisesRegex(Denied, "seat_token_limit"):
            self.meter.reserve(second, "old-tokens-count", 200_000 - 23*12 - 40 + 1, MODEL, "00000000")
        for i in range(24):
            self.assertEqual(post(second, f"two-{i}")[0], 200)
        self.assertEqual(post(second, "third-extra")[1]["error"]["code"], "seat_turn_limit")
        self.source.append("task-events", dict(original, attempt=3), "task/3")
        third = self.meter.issue("worker", 2, "task")
        self.assertEqual(post(third, "new-attempt")[1]["error"]["code"], "seat_turn_limit")
        report = self.meter.report()
        self.assertEqual((report["admitted_turns"], report["total_tokens"], report["reserved_unconfirmed"]),
                         (48, 47 * 12, 40))
        self.assertEqual(fake.calls, 47)

    def test_revocation_and_unconfirmed_response(self):
        token = self.grant()
        fake, post = self.http_fixture()
        del fake.reply["usage"]
        self.assertEqual(post(token, "unknown")[0], 502)
        report = self.meter.report()
        self.assertGreater(report["reserved_unconfirmed"], 0)
        self.assertEqual(report["total_tokens"], 0)
        self.assertEqual(post(token, "unknown")[0], 409)
        self.source.append("seat-revocations", {"credential_id":"c-worker-1"}, "c-worker-1")
        self.assertEqual(post(token, "revoked")[0], 403)
        self.assertEqual(fake.calls, 1)

    def test_invalid_provider_usage_stops_future_admissions(self):
        token = self.grant()
        fake, post = self.http_fixture()
        fake.reply["usage"] = {"prompt_tokens": 100000, "completion_tokens": 1, "total_tokens":100001}
        self.assertEqual(post(token, "bad")[0], 502)
        self.assertEqual(post(token, "next")[0], 503)
        self.assertEqual(fake.calls, 1)
        self.assertEqual(self.meter.report()["requests"][0]["status"], "bound_violation")

    def test_stdin_audit_catches_boundary_and_never_prints_log(self):
        cmd = [sys.executable, "-B", "-m", "lab.gateway", "audit", "--state", str(self.state),
               "--fake-key", "--stdin-log"]
        for content, rc in [(b"private-log-marker", 0),
                            (b"_" * (65536 - 3) + FAKE_KEY + b"private-log-marker", 1)]:
            r = subprocess.run(cmd, input=content, capture_output=True)
            summary = json.loads(r.stdout)
            self.assertEqual(r.returncode, rc)
            self.assertEqual(summary["provider_secret_scan"], "passed" if rc == 0 else "failed")
            self.assertEqual(summary["stdin_bytes"], len(content))
            self.assertNotIn(FAKE_KEY, r.stdout + r.stderr)
            self.assertNotIn(b"private-log-marker", r.stdout + r.stderr)

    def test_byte_bound_unicode_and_output(self):
        text = "图ﷺ🎓"
        _, bound, _ = payload(encode({"model":MODEL, "max_tokens":20, "messages":[{"role":"user","content":text}]}))
        self.assertGreaterEqual(bound, len(text.encode()) + 20)
