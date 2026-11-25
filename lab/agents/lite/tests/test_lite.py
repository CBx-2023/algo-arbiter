import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest

from lab.agents.lite.agent import Gateway, GatewayError, MODEL, play
from lab.agents.lite.tools import SeatTools, ToolError, TINY, read_workspace, work_command
from lab.daemon.policy import validate


class FixtureSeat:
    def __init__(self):
        self.state = "issued"
        self.seq = 1
        self.executions = {}
        self.frozen = False
        self.calls = []
        self.events = []
        self.transitions = {}

    def rpc(self, verb, params):
        self.calls.append(verb)
        if params["task_id"] != "T1":
            raise AssertionError("wrong task")
        if verb == "task.show":
            return {"ok": True, "result": {
                "state": self.state, "seq": self.seq, "events": self.events[:],
                "card": {"task_id": "T1", "revision": 1, "attempt": 1,
                         "goal": "Run both cases", "budget": {"max_turns": 24}}}}
        if verb in self.transitions:
            previous_params, previous_receipt = self.transitions[verb]
            assert previous_params == params
            return {"ok": True, "result": previous_receipt}
        if verb == "task.ack":
            assert self.state == "issued" and params["expected_seq"] == self.seq
            self.state, self.seq = "acknowledged", self.seq + 1
            result = {"state": self.state, "seq": self.seq}
        elif verb == "task.start":
            assert self.state == "acknowledged" and params["expected_seq"] == self.seq
            self.state, self.seq = "in_progress", self.seq + 1
            result = {"state": self.state, "seq": self.seq}
        elif verb == "input.list":
            result = {"catalogs": [{"catalog": TINY, "instances": [
                {"instance": "sha256:" + h * 64, "name": name}
                for name, h in [("odd-pair", "a"), ("buffer-detour", "b"), ("outside", "c")]]}]}
        elif verb == "dev.run":
            assert self.state in ("acknowledged", "in_progress")
            assert params["params"]["decoder"] == "faithful" and params["entry"][-1] == "oneshot"
            if self.state == "acknowledged":
                self.state, self.seq = "in_progress", self.seq + 1
            result = self.executions.setdefault(params["request_key"], {"dev_run_id": "dev-" + params["instance"][-1]})
        elif verb == "dev.result":
            assert params["dev_run_id"] in [r["dev_run_id"] for r in self.executions.values()]
            result = {"status": "completed", "verdict": "valid", "objective": 10, "selected_seq": 1}
        elif verb == "freeze":
            self.frozen = True
            result = {"artifact": "bundle-digest", "receipt": "freeze-digest"}
        elif verb == "task.done":
            assert self.frozen and params["expected_seq"] == self.seq
            self.state, self.seq = "delivered", self.seq + 1
            result = {"state": self.state, "seq": self.seq}
        else:
            raise AssertionError("unexpected RPC")
        if verb in ("task.ack", "task.start", "task.done"):
            result.update(task_id="T1", revision=1, attempt=1, event=f"event-{self.seq}")
            self.transitions[verb] = (params, result)
            self.events.append(dict(revision=1, attempt=1, seq=self.seq, request_key=params["request_key"]))
        return {"ok": True, "result": result}


@contextlib.contextmanager
def fake_gateway(actions):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers["Idempotency-Key"], body))
            if self.headers.get("Authorization") != "Bearer fixture-gateway-token":
                self.send_error(403)
                return
            index = len(requests) - 1
            action = actions(index, json.loads(body["messages"][-1]["content"])) if callable(actions) else actions[index]
            if isinstance(action, int):
                self.send_error(action)
                return
            data = json.dumps({
                "choices": [{"message": {"role": "assistant", "content": action if isinstance(action, str)
                                          else json.dumps(action)}}],
                "usage": {"prompt_tokens": 17, "completion_tokens": 3, "total_tokens": 20},
            }).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        gateway = Gateway(f"http://127.0.0.1:{server.server_port}/v1", "fixture-gateway-token", MODEL)
        yield gateway, requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def lab(verb, case=None):
    args = {"verb": verb}
    if case is not None:
        args["case"] = case
    return {"tool": "lab", "args": args}


class LiteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "work"
        self.root.mkdir()
        self.service = FixtureSeat()
        self.seat = SeatTools("T1", ["odd-pair", "buffer-detour"], self.root, self.service.rpc)

    def test_fake_upstream_drives_all_task_transitions(self):
        actions = [lab("task.ack"), lab("input.list"), lab("dev.run", "odd-pair"), lab("dev.run", "buffer-detour"),
                   lab("dev.result", "odd-pair"), lab("dev.result", "buffer-detour"), lab("freeze"), lab("task.done")]
        records = []
        with fake_gateway(actions) as (gateway, requests):
            self.assertTrue(play(self.seat, gateway, 12, records.append))
        self.assertEqual(self.service.state, "delivered")
        self.assertEqual(len(self.service.executions), 2)
        self.assertEqual(len({rid for _, rid, _ in requests}), 8)
        self.assertEqual([r["verb"] for r in records[:-1]], [a["args"]["verb"] for a in actions])
        for path, _, req in requests:
            self.assertEqual(path, "/v1/chat/completions")
            self.assertEqual(req["model"], "deepseek-flash")
            self.assertEqual(set(req), {"model", "messages", "max_tokens", "temperature"})
        self.assertEqual(records[-1]["errors"], 0)
        self.assertNotIn("fixture-gateway-token", json.dumps([requests, records]))

    def test_replayed_ack_is_historical_and_fake_model_selects_next_case(self):
        prefix = [lab("task.ack"), lab("input.list"), lab("task.start"), lab("task.ack"), lab("input.list")]
        def model(index, observation):
            if index < len(prefix):
                return prefix[index]
            # Choose the LAST advertised option: this is the upstream's choice.
            return observation["available_actions"][-1]

        records = []
        with fake_gateway(model) as (gateway, requests):
            self.assertTrue(play(self.seat, gateway, 16, records.append))
        observations = [json.loads(req["messages"][-1]["content"]) for _, _, req in requests]
        after_replay, after_list = observations[4:6]
        self.assertEqual(after_replay["receipt"], self.service.transitions["task.ack"][1])
        self.assertEqual(after_replay["receipt"]["state"], "acknowledged")
        self.assertEqual((after_replay["current"]["state"], after_replay["current"]["seq"]), ("in_progress", 3))
        for obs in (after_replay, after_list):
            self.assertIn("task.ack", obs["completed_steps"])
            self.assertIn("input.list", obs["completed_steps"])
            self.assertIn("task.start (explicit or implicit)", obs["completed_steps"])
            self.assertEqual(obs["available_actions"], [lab("dev.run", "odd-pair"), lab("dev.run", "buffer-detour")])
        self.assertEqual(after_list["consecutive_no_progress"], 2)
        self.assertIn("guidance", after_list)
        run_cases = [r["case"] for r in records if r.get("verb") == "dev.run"]
        self.assertEqual(run_cases, ["buffer-detour", "odd-pair"])
        proof = {
            "fixture": "offline replay of ack/list/start/ack/list",
            "model_actions": [r["verb"] + ("/" + r["case"] if "case" in r else "")
                              for r in records if r["event"] == "turn"],
            "observation_after_replayed_ack": {
                k: after_replay[k] for k in ("receipt", "current", "completed_steps", "available_actions")},
            "observation_after_repeated_input_list": {
                k: after_list[k] for k in ("current", "consecutive_no_progress", "available_actions", "guidance")},
            "stop": records[-1],
        }
        verified = Path(__file__).with_name("replay_observation.json")
        self.assertEqual(proof, json.loads(verified.read_bytes()))
        self.assertEqual(records[-1], {"event": "stop", "status": "delivered", "errors": 0, "turns": 11,
                                       "receipt": "freeze-digest"})

    def test_no_progress_does_not_trigger_automatic_execution(self):
        actions = [lab("task.ack"), lab("input.list"), lab("task.start"), lab("task.ack"), lab("input.list"),
                   lab("task.ack"), lab("input.list")]
        records = []
        with fake_gateway(actions) as (gateway, requests):
            self.assertFalse(play(self.seat, gateway, len(actions), records.append))
        self.assertEqual(self.service.state, "in_progress")
        self.assertEqual(self.service.seq, 3)
        self.assertFalse(self.service.executions)
        self.assertEqual(records[-1]["status"], "max_turns")
        self.assertEqual(len(requests), len(actions))

    def test_correction_turn_cap_and_no_unrequested_work(self):
        actions = ['not JSON', lab("task.accept"), lab("dev.run", "outside"), lab("task.done")]
        records = []
        with fake_gateway(actions) as (gateway, requests):
            self.assertFalse(play(self.seat, gateway, 4, records.append))
        self.assertEqual(len(requests), 4)
        self.assertEqual(records[-1]["status"], "max_turns")
        self.assertEqual([r["error"] for r in records[:-1]],
                         ["expected_json_action", "tool_denied", "unknown_case", "freeze_first"])
        self.assertFalse(self.service.executions)
        self.assertNotIn("task.done", self.service.calls)

    def test_tool_bounds_and_credential_exclusion(self):
        target = self.root / "file.txt"
        target.write_bytes(b"A" * 2200)
        out = read_workspace(self.root, "file.txt")
        self.assertTrue(out["truncated"])
        self.assertEqual(len(out["text"]), 2048)
        for path in ["../file.txt", "/tmp/file", ".token"]:
            with self.assertRaises(ToolError):
                read_workspace(self.root, path)
        (self.root / "link").symlink_to(target)
        with self.assertRaises(OSError):
            read_workspace(self.root, "link")
        self.assertIn("file.txt", work_command(self.root, ["ls"])["text"])
        with self.assertRaises(ToolError):
            work_command(self.root, ["env"])
        target.write_text("private-fragment")
        with fake_gateway([{"tool": "read", "args": {"path": "file.txt"}}]) as (gateway, requests):
            with self.assertRaisesRegex(ToolError, "private_content"):
                play(self.seat, gateway, 2, lambda r: None, ("private-fragment",))
            self.assertEqual(len(requests), 1)

    def test_gateway_limit_is_terminal(self):
        with fake_gateway([429]) as (gateway, requests):
            with self.assertRaisesRegex(GatewayError, "gateway_http_429"):
                play(self.seat, gateway, 3, lambda r: None)
            self.assertEqual(len(requests), 1)
        self.assertFalse(self.service.executions)

    def test_adapter_validates(self):
        path = Path(__file__).resolve().parents[1] / "adapter.json"
        adapter = json.loads(path.read_bytes())
        validate("adapter", adapter)
        self.assertEqual(adapter["name"], "lab-lite-agent")
        self.assertEqual(adapter["metering"], "gateway")
