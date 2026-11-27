"""Line P1: native tool calls and a synthesized stream for pi 1.5.2, under the same meter."""
import copy
import http.client
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from http.server import ThreadingHTTPServer
import unittest

from lab.gateway.meter import MODEL
from lab.gateway.server import (FAKE_KEY, MAX_TOOL_SCHEMA_BYTES, REQUEST_FRAMING, TOP_LEVEL, Denied, Gateway,
                                GatewayServer, Handler, Upstream, encode, payload, size)
from lab.gateway.tests.test_gateway import GatewayFixture
from ops.seat import fake_model

CAPTURE = json.loads((Path(__file__).parent / "fixtures" / "pi-1.5.2-requests.json").read_text())
PI = [r["body"] for r in CAPTURE["requests"]]
LS_CALL = {"id": "call_1", "type": "function", "function": {"name": "ls", "arguments": "{\"path\":\".\"}"}}

# A port of the public DeepSeek V4.1 prompt encoder (encoding/encoding.py at the
# revision cited in the README), non-thinking mode, used only to check the bound.
BOS, EOS = "<｜begin▁of▁sentence｜>", "<｜end▁of▁sentence｜>"
SYS, USER, ASSISTANT, DSML = "<｜System｜>", "<｜User｜>", "<｜Assistant｜>", "｜DSML｜"
TOOLS_TEMPLATE = f"""## Tools

You have access to a set of tools to help answer the user's question. You can invoke tools by writing a "<{DSML} calls>" block like the following:

<{DSML} calls>
<{DSML} invoke name="$TOOL_NAME">
<{DSML} parameter name="$PARAMETER_NAME" string="true|false">$PARAMETER_VALUE</{DSML} parameter>
...
</{DSML} invoke>
<{DSML} invoke name="$TOOL_NAME2">
...
</{DSML} invoke>
</{DSML} calls>

String parameters should be specified as is and set `string="true"`. For all other types (numbers, booleans, arrays, objects), pass the value in JSON format and set `string="false"`.

If thinking_mode is enabled (triggered by <think>), you MUST output your complete reasoning inside <think>...</think> BEFORE any tool calls or final response.

Otherwise, output directly after </think> with tool calls or final response.

### Available Tool Schemas

{{schemas}}

You MUST strictly follow the above defined tool name and parameter schemas to invoke tool calls.
"""


def render_v41(request):
    messages = []
    for m in request["messages"]:
        if m["role"] == "tool":
            block = f"<tool_result>{m['content']}</tool_result>"
            if messages and messages[-1].get("merged"):
                messages[-1]["parts"].append(block)
            else:
                messages.append({"role": "user", "parts": [block], "merged": True})
        elif m["role"] == "user":
            messages.append({"role": "user", "parts": [m["content"]]})
        else:
            messages.append(m)
    prompt = BOS
    for i, m in enumerate(messages):
        text = SYS if i == 0 and m["role"] == "system" else ""
        if m["role"] == "system":
            text += (SYS if i else "") + m["content"]
            if i == 0 and request.get("tools"):
                schemas = "\n".join(json.dumps(t["function"], ensure_ascii=False) for t in request["tools"])
                text += "\n\n" + TOOLS_TEMPLATE.replace("{schemas}", schemas)
        elif m["role"] == "user":
            text += USER + "\n\n".join(m["parts"])
        else:
            calls = ""
            if m.get("tool_calls"):
                invokes = []
                for c in m["tool_calls"]:
                    args = c["function"]["arguments"]
                    for _ in range(2):
                        if isinstance(args, str):
                            try:
                                args = json.loads(args)
                            except ValueError:
                                break
                    if not isinstance(args, dict):
                        args = {"arguments": c["function"]["arguments"]}
                    params = "\n".join(
                        f'<{DSML} parameter name="{k}" string="{"true" if isinstance(v, str) else "false"}">'
                        f'{v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}</{DSML} parameter>'
                        for k, v in args.items())
                    invokes.append(f'<{DSML} invoke name="{c["function"]["name"]}">\n{params}\n</{DSML} invoke>')
                calls = f"\n\n<{DSML} calls>\n" + "\n".join(invokes) + f"\n</{DSML} calls>"
            text += (m["content"] or "") + calls + EOS
        if i + 1 < len(messages) and messages[i + 1]["role"] != "assistant":
            prompt += text
            continue
        if m["role"] == "user" or (m["role"] == "system" and i > 0):
            text += ASSISTANT + "</think>"
        prompt += text
    return prompt


def events(body):
    """Parse an SSE body strictly: only `data:` lines, each event terminated by a blank line."""
    text = body.decode("utf-8")
    assert text.endswith("\n\n"), text[-20:]
    out = []
    for block in text[:-2].split("\n\n"):
        line, = block.split("\n")
        assert line.startswith("data: "), line
        out.append(line[6:])
    assert out[-1] == "[DONE]"
    return [json.loads(e) for e in out[:-1]]


def accumulate(chunks):
    """Reassemble a streamed message the way OpenAI-compatible clients (pi 1.5.2) do."""
    message, reason, usage = {"content": "", "tool_calls": {}}, None, None
    for chunk in chunks:
        usage = chunk.get("usage") or usage
        if not chunk["choices"]:
            continue
        choice, = chunk["choices"]
        reason = choice["finish_reason"] or reason
        delta = choice["delta"]
        message["content"] += delta.get("content") or ""
        for call in delta.get("tool_calls", ()):
            slot = message["tool_calls"].setdefault(call["index"], {"id": "", "name": "", "arguments": ""})
            slot["id"] += call.get("id", "")
            slot["name"] += call.get("function", {}).get("name", "")
            slot["arguments"] += call.get("function", {}).get("arguments", "")
    return message, reason, usage


def reserve_of(body):
    return payload(encode(body))[1]


def lite(text="private-input-marker", **updates):
    return {"model": MODEL, "messages": [{"role": "user", "content": text}], "max_tokens": 128, **updates}


class RequestShapeTest(unittest.TestCase):
    def denied(self, body, code="invalid_chat_request"):
        with self.assertRaises(Denied) as caught:
            payload(encode(body))
        self.assertEqual(caught.exception.code, code)

    def test_captured_pi_requests_are_accepted(self):
        self.assertEqual(len(PI), 5)
        for body in PI:
            # The capture is exactly the documented field set.
            self.assertEqual(set(body), {"model", "messages", "max_tokens", "stream", "stream_options", "tools"})
            self.assertLessEqual(set(body), TOP_LEVEL)
            self.assertEqual((body["stream"], body["stream_options"], body["max_tokens"]),
                             (True, {"include_usage": True}, 8192))
            upstream, reserve, stream = payload(encode(body))
            self.assertEqual(stream, {"include_usage": True})
            self.assertEqual(list(upstream), ["model", "messages", "max_tokens", "tools", "thinking"])
            self.assertEqual(upstream["thinking"], {"type": "disabled"})
            self.assertEqual(upstream["tools"], body["tools"])
            self.assertEqual([t["function"]["name"] for t in upstream["tools"]],
                             ["read", "edit", "write", "bash", "grep", "find", "ls"])
            for sent, got in zip(body["messages"], upstream["messages"]):
                self.assertEqual(sent["role"], got["role"])
                if isinstance(sent["content"], list):  # pi sends user text as one text part
                    self.assertEqual(got["content"], sent["content"][0]["text"])
                else:
                    self.assertEqual(got["content"], sent["content"])
                self.assertEqual(got.get("tool_calls"), sent.get("tool_calls"))
                self.assertEqual(got.get("tool_call_id"), sent.get("tool_call_id"))
            self.assertGreater(reserve, len(encode(body)) + 8192)
        roles = [[m["role"] for m in b["messages"]] for b in PI]
        self.assertIn(["system", "user", "assistant", "tool", "tool", "assistant", "user"], roles)
        nulls = [m for b in PI for m in b["messages"] if m["role"] == "assistant" and m["content"] is None]
        self.assertTrue(nulls and all(m["tool_calls"] for m in nulls))

    def test_unknown_fields_are_denied(self):
        base = PI[1]
        for field, value in (("store", False), ("prompt_cache_key", "s"), ("parallel_tool_calls", True),
                             ("reasoning_effort", "low"), ("n", 1), ("response_format", {"type": "json_object"}),
                             ("logprobs", True), ("top_p", 1), ("user", "x"), ("tool_stream", True),
                             ("chat_template_kwargs", {}), ("enable_thinking", False)):
            self.denied({**base, field: value})
        for i, extra in ((0, {"name": "sys"}), (2, {"reasoning_content": ""}), (2, {"prefix": True}),
                         (3, {"name": "ls"}), (1, {"cache_control": {"type": "ephemeral"}})):
            body = copy.deepcopy(base)
            body["messages"][i].update(extra)
            self.denied(body)
        for options in ({"include_usage": True, "chunk": 1}, {"include_usage": 1}, []):
            self.denied({**base, "stream_options": options})
        self.denied({**lite(), "stream_options": {"include_usage": True}})
        self.denied({**lite(), "stream": "yes"})
        for part in ({"type": "image_url", "image_url": {"url": "data:"}}, {"type": "text", "text": 1},
                     {"type": "text", "text": "a", "cache_control": {}}):
            self.denied(lite([part]))
        self.denied(lite([]))
        self.denied({**lite(), "messages": [{"role": "developer", "content": "x"}]})
        tool = copy.deepcopy(base)
        tool["tools"][0]["function"]["strict"] = False
        self.denied(tool)
        tool = copy.deepcopy(base)
        tool["tools"][0] = {"type": "custom", "custom": {"name": "x"}}
        self.denied(tool)

    def test_malformed_tool_calls_are_rejected(self):
        def conversation(call=LS_CALL, results=("call_1",), content=None, between=()):
            calls = call if isinstance(call, list) else [call]
            return {**lite(), "tools": PI[0]["tools"], "messages": [
                {"role": "user", "content": "go"}, {"role": "assistant", "content": content, "tool_calls": calls},
                *between, *({"role": "tool", "tool_call_id": r, "content": "a.txt"} for r in results)]}
        payload(encode(conversation()))
        payload(encode(conversation(content="Let me look.")))
        bad_calls = [
            {**LS_CALL, "id": "bad id"}, {**LS_CALL, "id": "x" * 129}, {**LS_CALL, "type": "custom"},
            {**LS_CALL, "index": 0}, {k: v for k, v in LS_CALL.items() if k != "id"},
            {**LS_CALL, "function": {"name": "ls", "arguments": {"path": "."}}},
            {**LS_CALL, "function": {"name": "l s", "arguments": "{}"}},
            {**LS_CALL, "function": {"name": "x" * 65, "arguments": "{}"}},
            {**LS_CALL, "function": {"name": "ls"}}, {**LS_CALL, "function": "ls"}, "ls"]
        for call in bad_calls:
            self.denied(conversation(call))
        self.denied(conversation([]))
        self.denied(conversation([LS_CALL, LS_CALL], results=("call_1", "call_1")))
        self.denied(conversation(results=("call_2",)))
        self.denied(conversation(results=("call_1", "call_1")))
        self.denied(conversation(results=()))  # unanswered at the end
        self.denied(conversation(results=("call_1",), between=[{"role": "user", "content": "interrupt"}]))
        self.denied(conversation(content=7))
        self.denied({**lite(), "messages": [{"role": "assistant", "content": None}]})
        self.denied({**lite(), "messages": [{"role": "tool", "tool_call_id": "call_1", "content": "x"}]})
        body = conversation()
        body["messages"][1]["tool_calls"] = {"0": LS_CALL}
        self.denied(body)

    def test_oversized_and_invalid_tools_are_rejected(self):
        tool = PI[0]["tools"][0]
        many = [{"type": "function", "function": {**tool["function"], "name": f"t{i}"}} for i in range(33)]
        self.denied({**lite(), "tools": many})
        payload(encode({**lite(), "tools": many[:32]}))
        big = {"type": "function", "function": {"name": "big", "description": "d" * MAX_TOOL_SCHEMA_BYTES}}
        self.denied({**lite(), "tools": [big]}, "tool_schema_too_large")
        self.denied({**lite(), "tools": [tool, tool]})
        self.denied({**lite(), "tools": [{"type": "function", "function": {"name": "x" * 65}}]})
        self.denied({**lite(), "tools": [{"type": "function", "function": {"name": "x", "parameters": []}}]})
        self.denied({**lite(), "tools": {"type": "function"}})
        self.denied({**lite(), "tool_choice": "auto"})  # tool_choice without tools
        self.denied({**lite(), "tools": [tool], "tool_choice": {"type": "function", "function": {"name": "read"}}})
        for choice in ("auto", "none", "required"):
            self.assertEqual(payload(encode({**lite(), "tools": [tool], "tool_choice": choice}))[0]["tool_choice"],
                             choice)
        self.assertNotIn("tools", payload(encode({**lite(), "tools": []}))[0])  # empty list dropped

    def test_thinking_on_and_output_limits(self):
        self.denied({**lite(), "thinking": {"type": "enabled"}}, "thinking_not_allowed")
        self.denied({**PI[0], "thinking": {"type": "enabled", "budget_tokens": 1}}, "thinking_not_allowed")
        self.denied({**lite(), "model": "deepseek-v4-pro"}, "model_not_allowed")
        self.denied({**lite(), "max_tokens": 8193})
        self.denied({**lite(), "max_tokens": True})
        self.denied({**lite(), "max_completion_tokens": 10})  # both fields
        self.denied({k: v for k, v in lite().items() if k != "max_tokens"})
        body = {k: v for k, v in PI[0].items() if k != "max_tokens"}
        upstream, reserve, _ = payload(encode({**body, "max_completion_tokens": 8192}))
        self.assertEqual((upstream["max_tokens"], "max_completion_tokens" in upstream), (8192, False))
        self.assertEqual(reserve, reserve_of(PI[0]))
        self.denied({**body, "max_completion_tokens": 9000})

    def test_reservation_covers_tools_arguments_and_rendered_prompt(self):
        plain = lite("go")
        tools = PI[0]["tools"]
        with_tools = {**plain, "tools": tools}
        self.assertGreaterEqual(reserve_of(with_tools) - reserve_of(plain), len(encode(tools)))
        args = json.dumps({"command": "seat run --all " + "x" * 5000})
        call = {"id": "c", "type": "function", "function": {"name": "bash", "arguments": args}}
        with_call = {**with_tools, "messages": [*plain["messages"],
                                                {"role": "assistant", "content": None, "tool_calls": [call]},
                                                {"role": "tool", "tool_call_id": "c", "content": "ok"}]}
        self.assertGreaterEqual(reserve_of(with_call) - reserve_of(with_tools), len(args) + 2 * 128 + len("ok"))
        # Adversarial argument shapes re-render longer than their JSON (DSML tags per
        # parameter, ", " separators); the bound still covers the full encoded prompt.
        tiny = json.dumps({f"k{i}": i for i in range(800)}, separators=(",", ":"))
        nested = json.dumps({"v": [[0]] * 3000}, separators=(",", ":"))
        double = json.dumps(json.dumps({"a": [1] * 2000}, separators=(",", ":")))
        for arguments in (tiny, nested, double, "not json", "[1,2,3]", "{}"):
            calls = [{"id": f"c{i}", "type": "function", "function": {"name": "bash", "arguments": arguments}}
                     for i in range(3)]
            body = {**with_tools, "messages": [
                {"role": "system", "content": "sys"}, *plain["messages"],
                {"role": "assistant", "content": "t", "tool_calls": calls},
                *({"role": "tool", "tool_call_id": c["id"], "content": "r"} for c in calls),
                {"role": "assistant", "content": "done"}, {"role": "user", "content": "more"}]}
            upstream, reserve, _ = payload(encode(body))
            rendered = len(render_v41(upstream).encode())
            self.assertGreaterEqual(reserve - 128 - REQUEST_FRAMING, rendered, arguments[:30])
        for body in PI:
            upstream, reserve, _ = payload(encode(body))
            self.assertGreaterEqual(reserve - body["max_tokens"] - REQUEST_FRAMING, len(render_v41(upstream).encode()))

    def test_lite_request_and_reservation_unchanged(self):
        for body in (lite(), lite(temperature=0, max_tokens=700),
                     {**lite(), "messages": [{"role": "system", "content": "图ﷺ🎓"}, {"role": "user", "content": "x"},
                                             {"role": "assistant", "content": "{}"}, {"role": "user", "content": "y"}]}):
            upstream, reserve, stream = payload(encode(body))
            # Byte-identical to the pre-P1 upstream request and the same reservation formula.
            self.assertEqual(encode(upstream), encode({**body, "thinking": {"type": "disabled"}}))
            self.assertEqual(reserve, body["max_tokens"] + 1024 + sum(128 + size(m["content"]) for m in body["messages"]))
            self.assertIsNone(stream)
            self.assertEqual(payload(encode({**body, "stream": False}))[2], None)


class PiGatewayHTTPTest(GatewayFixture):
    def gateway(self, upstream_handler):
        fake = ThreadingHTTPServer(("127.0.0.1", 0), upstream_handler)
        port = self.enter_server(fake)
        gw = GatewayServer(("127.0.0.1", 0), Handler)
        gw.gateway = Gateway(self.meter, Upstream(FAKE_KEY, f"http://127.0.0.1:{port}/v1/chat/completions"))
        self.gw_port = self.enter_server(gw)
        return fake

    def post(self, token, body, key=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.gw_port, timeout=5)
        try:
            headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
            if key:
                headers["Idempotency-Key"] = key
            conn.request("POST", "/v1/chat/completions", encode(body), headers=headers)
            reply = conn.getresponse()
            return reply.status, {k.lower(): v for k, v in reply.getheaders()}, reply.read()
        finally:
            conn.close()

    def fixture(self, reply):
        fake, _ = self.http_fixture()
        fake.reply = reply
        return fake

    def tool_reply(self, **message):
        return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [LS_CALL], **message},
                             "finish_reason": "tool_calls"}],
                "usage": {"prompt_tokens": 90, "completion_tokens": 10, "total_tokens": 100}}

    def test_sse_is_well_formed_with_and_without_usage(self):
        token = self.grant()
        fake = self.fixture(self.tool_reply(content="Let me look."))
        for include in (True, False):
            body = {**PI[0], "stream_options": {"include_usage": include}}
            status, headers, raw = self.post(token, body)
            self.assertEqual(status, 200)
            self.assertEqual(headers["content-type"], "text/event-stream; charset=utf-8")
            self.assertEqual(int(headers["content-length"]), len(raw))
            self.assertNotIn("transfer-encoding", headers)
            self.assertEqual(headers["cache-control"], "no-store")
            chunks = events(raw)
            self.assertEqual(len(chunks), 3 if include else 2)
            for c in chunks:
                self.assertEqual(c["object"], "chat.completion.chunk")
                self.assertEqual((c["model"], c["id"]), (MODEL, chunks[0]["id"]))
            first, finish = chunks[0]["choices"][0], chunks[1]["choices"][0]
            self.assertEqual(first, {"index": 0, "finish_reason": None, "delta": {
                "role": "assistant", "content": "Let me look.", "tool_calls": [{"index": 0, **LS_CALL}]}})
            self.assertEqual(finish, {"index": 0, "delta": {}, "finish_reason": "tool_calls"})
            if include:
                self.assertEqual(chunks[2]["choices"], [])
                self.assertEqual(chunks[2]["usage"], fake.reply["usage"])
            message, reason, usage = accumulate(chunks)
            self.assertEqual(message["content"], "Let me look.")
            self.assertEqual(message["tool_calls"], {0: {"id": "call_1", "name": "ls", "arguments": "{\"path\":\".\"}"}})
            self.assertEqual((reason, usage), ("tool_calls", fake.reply["usage"] if include else None))
            self.assertNotIn("stream", fake.received)
            self.assertNotIn("stream_options", fake.received)
        # A text turn: content only, null-free delta; JSON (non-streaming) for the same request without stream.
        fake.reply = {"choices": [{"message": {"role": "assistant", "content": "All done."}, "finish_reason": "stop"}],
                      "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}
        status, headers, raw = self.post(token, PI[1])
        chunks = events(raw)
        self.assertEqual(chunks[0]["choices"][0]["delta"], {"role": "assistant", "content": "All done."})
        self.assertEqual(accumulate(chunks)[1:], ("stop", fake.reply["usage"]))
        body = {k: v for k, v in PI[1].items() if k not in ("stream", "stream_options")}
        status, headers, raw = self.post(token, body)
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual(json.loads(raw)["choices"][0]["message"], {"role": "assistant", "content": "All done."})
        # Denials before admission stay plain JSON errors, also for streaming requests.
        status, headers, raw = self.post(token, {**PI[0], "thinking": {"type": "enabled"}})
        self.assertEqual((status, headers["content-type"], json.loads(raw)), (403, "application/json",
                                                                             {"error": {"code": "thinking_not_allowed"}}))

    def test_tool_call_round_trip_through_fake_upstream(self):
        token = self.grant(limit=1_500_000)
        turns = [{"tool_calls": [{"name": "ls", "arguments": {"path": "."}}]},
                 {"expect": {"last_role": "tool", "contains": "a.txt"}, "content": "There is a.txt."}]
        seen = []
        script = fake_model.scripted(turns)

        def policy(request):
            seen.append(request)
            return script(request)
        self.gateway(fake_model.make_handler("tools", policy))
        first = {**PI[0], "messages": PI[0]["messages"]}
        status, _, raw = self.post(token, first)
        self.assertEqual(status, 200)
        message, reason, usage = accumulate(events(raw))
        self.assertEqual(reason, "tool_calls")
        call = message["tool_calls"][0]
        self.assertEqual((call["name"], json.loads(call["arguments"])), ("ls", {"path": "."}))
        second = copy.deepcopy(PI[0])
        second["messages"] += [
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": call["id"], "type": "function", "function": {"name": "ls", "arguments": call["arguments"]}}]},
            {"role": "tool", "content": "a.txt", "tool_call_id": call["id"]}]
        status, _, raw = self.post(token, second)
        message, reason, usage2 = accumulate(events(raw))
        self.assertEqual((message["content"], message["tool_calls"], reason), ("There is a.txt.", {}, "stop"))
        # The upstream saw tools, the tool messages and no streaming request.
        self.assertEqual([t["function"]["name"] for t in seen[1]["tools"]],
                         [t["function"]["name"] for t in PI[0]["tools"]])
        self.assertEqual(seen[1]["messages"][-1], {"role": "tool", "tool_call_id": call["id"], "content": "a.txt"})
        self.assertTrue(all("stream" not in r for r in seen))
        report = self.meter.report()
        self.assertEqual([r["status"] for r in report["requests"]], ["reported", "reported"])
        self.assertEqual(report["total_tokens"], usage["total_tokens"] + usage2["total_tokens"])
        self.assertEqual(report["reserved_unconfirmed"], 0)
        # A scripted expectation that fails answers with a visible mismatch text.
        bad = copy.deepcopy(second)
        bad["messages"][-1]["content"] = "nothing"
        message, reason, _ = accumulate(events(self.post(token, bad)[2]))
        self.assertTrue(message["content"].startswith("fake-script-mismatch: turn 1"))

    def test_upstream_reply_validation_and_known_fields_only(self):
        token = self.grant()
        fake = self.fixture(self.tool_reply())
        extra = self.tool_reply(reasoning_content="hidden", refusal=None)
        extra["choices"][0].update(logprobs=None, index=0)
        extra["choices"][0]["message"]["tool_calls"] = [{**LS_CALL, "index": 0}]
        extra.update(system_fingerprint="fp_x", id="upstream-id", provider="deepseek")
        extra["usage"].update(prompt_cache_hit_tokens=3, prompt_cache_miss_tokens=87)
        fake.reply = extra
        status, _, raw = self.post(token, {k: v for k, v in PI[0].items() if k not in ("stream", "stream_options")})
        self.assertEqual(status, 200)
        reply = json.loads(raw)
        self.assertEqual(set(reply), {"id", "object", "created", "model", "usage", "choices"})
        self.assertEqual(reply["choices"], [{"index": 0, "finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None, "tool_calls": [LS_CALL]}}])
        self.assertEqual(reply["usage"], {"prompt_tokens": 90, "completion_tokens": 10, "total_tokens": 100})
        self.assertNotIn(b"hidden", raw)
        self.assertNotIn(b"upstream-id", raw)
        broken = [
            lambda r: r["choices"][0].update(finish_reason="function_call"),
            lambda r: r["choices"][0].update(finish_reason=None),
            lambda r: r["choices"][0]["message"].update(tool_calls=[{**LS_CALL, "type": "custom"}]),
            lambda r: r["choices"][0]["message"].update(tool_calls=[{**LS_CALL, "function": {"name": "ls", "arguments": {}}}]),
            lambda r: r["choices"][0]["message"].update(tool_calls=[{**LS_CALL, "id": "bad id"}]),
            lambda r: r["choices"][0]["message"].update(tool_calls=[LS_CALL, LS_CALL]),
            lambda r: r["choices"][0]["message"].update(tool_calls=[LS_CALL] * 33),
            lambda r: r["choices"][0]["message"].update(tool_calls=[]),  # finish tool_calls without calls
            lambda r: r["choices"][0]["message"].update(content=["x"]),
            lambda r: r["choices"][0]["message"].update(role="tool"),
            lambda r: r["choices"].append(r["choices"][0]),
        ]
        for i, change in enumerate(broken):
            fake.reply = self.tool_reply()
            change(fake.reply)
            status, _, raw = self.post(token, PI[0])
            self.assertEqual((status, json.loads(raw)), (502, {"error": {"code": "invalid_upstream_response"}}), i)
        # A plain-text (lite) request never receives tool calls.
        fake.reply = self.tool_reply(content="x")
        status, _, raw = self.post(token, lite())
        self.assertEqual((status, json.loads(raw)["error"]["code"]), (502, "invalid_upstream_response"))
        fake.reply = self.tool_reply()
        del fake.reply["usage"]
        self.assertEqual(json.loads(self.post(token, PI[0])[2])["error"]["code"], "upstream_usage_unconfirmed")
        self.assertGreater(self.meter.report()["reserved_unconfirmed"], 0)

    def test_provider_key_never_reaches_a_reply(self):
        token = self.grant()
        fake = self.fixture(self.tool_reply())
        key = FAKE_KEY.decode()
        escaped = "".join(f"\\u{ord(c):04x}" for c in key)
        cases = [
            ("content", lambda r: r["choices"][0]["message"].update(content="k=" + key)),
            ("arguments", lambda r: r["choices"][0]["message"].update(
                tool_calls=[{**LS_CALL, "function": {"name": "ls", "arguments": json.dumps({"path": key})}}])),
            ("call id", lambda r: r["choices"][0]["message"].update(tool_calls=[{**LS_CALL, "id": key[:40]}])),
        ]
        for label, change in cases:
            for streamed in (True, False):
                fake.reply = self.tool_reply()
                change(fake.reply)
                body = PI[0] if streamed else {k: v for k, v in PI[0].items() if k not in ("stream", "stream_options")}
                status, _, raw = self.post(token, body)
                self.assertNotIn(FAKE_KEY, raw, label)
                self.assertNotIn(FAKE_KEY[:20], raw, label)
                # The raw upstream body scan stops it before parsing (charged as unconfirmed).
                self.assertEqual((status, json.loads(raw)["error"]["code"]), (502, "upstream_unconfirmed"), label)

        # JSON \u escapes evade a raw byte scan of the upstream body; the decoded reply is checked too.
        class Escaped(fake_model.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                raw = ('{"choices":[{"message":{"role":"assistant","content":"' + escaped + '"},'
                       '"finish_reason":"stop"}],"usage":{"prompt_tokens":1,"completion_tokens":1,'
                       '"total_tokens":2},"note":"' + escaped + '"}').encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
        self.gateway(Escaped)
        for body in (PI[0], lite()):
            status, _, raw = self.post(token, body)
            self.assertEqual((status, json.loads(raw)["error"]["code"]), (502, "unsafe_upstream_response"))
            self.assertNotIn(FAKE_KEY, raw)

    def test_lite_agent_client_unchanged(self):
        from lab.agents.lite.agent import Gateway as LiteClient
        token = self.grant()
        fake, _ = self.http_fixture()
        client = LiteClient(f"http://127.0.0.1:{self.enter_server_port}/v1", token, MODEL)
        content, usage = client.ask([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}], "lite-1")
        self.assertEqual((content, usage), ("answer-marker", fake.reply["usage"]))
        self.assertEqual(fake.received, {"model": MODEL, "messages": [{"role": "system", "content": "s"},
                                                                      {"role": "user", "content": "u"}],
                                         "max_tokens": 700, "temperature": 0, "thinking": {"type": "disabled"}})

    def http_fixture(self):
        fake, post = super().http_fixture()
        # The parent's gateway is the most recently entered server.
        self.gw_port = self.enter_server_port
        return fake, post

    def enter_server(self, server):
        port = super().enter_server(server)
        self.enter_server_port = port
        return port


class FakeUpstreamCliTest(unittest.TestCase):
    """The documented process interface P2 uses: --scenario tools --script FILE (or --policy)."""

    def test_script_mode_over_the_command_line(self):
        import socket
        import sys
        import time
        root = Path(__file__).resolve().parents[3]
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "script.json"
            script.write_text(json.dumps({"turns": [
                {"tool_calls": [{"name": "bash", "arguments": {"command": "seat status"}}]},
                {"content": "done"}]}))
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
            bad = subprocess.run([sys.executable, "-B", "-m", "ops.seat.fake_model", "--port", str(port),
                                  "--script", str(script)], cwd=root, capture_output=True, timeout=30)
            self.assertNotEqual(bad.returncode, 0)  # --script needs --scenario tools
            proc = subprocess.Popen([sys.executable, "-B", "-m", "ops.seat.fake_model", "--port", str(port),
                                     "--scenario", "tools", "--script", str(script)], cwd=root,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(proc.wait, 5)
            self.addCleanup(proc.terminate)
            upstream = payload(encode(PI[0]))[0]
            for _ in range(100):
                try:
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    conn.request("POST", "/v1/chat/completions", encode(upstream),
                                 {"Content-Type": "application/json"})
                    break
                except OSError:
                    time.sleep(.05)
            reply = json.loads(conn.getresponse().read())
            conn.close()
            message = reply["choices"][0]["message"]
            self.assertEqual(reply["choices"][0]["finish_reason"], "tool_calls")
            self.assertEqual(message["tool_calls"], [{"id": "call_0_0", "type": "function", "function": {
                "name": "bash", "arguments": json.dumps({"command": "seat status"})}}])
            self.assertEqual(reply["usage"]["total_tokens"],
                             reply["usage"]["prompt_tokens"] + reply["usage"]["completion_tokens"])
            # Streaming must never reach the fake upstream.
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("POST", "/v1/chat/completions", encode({**upstream, "stream": True}))
            self.assertEqual(conn.getresponse().status, 400)
            conn.close()


@unittest.skipUnless(os.environ.get("PI_CLI"), "set PI_CLI to the pi 1.5.2 dist/bundle/cli.js to drive real pi")
class RealPiTest(GatewayFixture):
    """pi 1.5.2 parses the synthesized stream: a tool-call turn, then a text turn (offline, fake upstream)."""

    def test_pi_runs_a_tool_call_then_text_through_the_gateway(self):
        token = self.grant(limit=1_500_000)
        turns = [{"content": "Listing.", "tool_calls": [{"name": "ls", "arguments": {"path": "."}}]},
                 {"expect": {"last_role": "tool", "contains": "marker.txt"}, "content": "Found marker.txt."}]
        fake = ThreadingHTTPServer(("127.0.0.1", 0), fake_model.make_handler("tools", fake_model.scripted(turns)))
        up = self.enter_server(fake)
        gw = GatewayServer(("127.0.0.1", 0), Handler)
        gw.gateway = Gateway(self.meter, Upstream(FAKE_KEY, f"http://127.0.0.1:{up}/v1/chat/completions"))
        port = self.enter_server(gw)
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        (home / "agent").mkdir()
        (home / "ws").mkdir()
        (home / "ws" / "marker.txt").write_text("x\n")
        models = copy.deepcopy(CAPTURE["models_json"])
        models["providers"]["gateway"]["baseUrl"] = f"http://127.0.0.1:{port}/v1"
        (home / "agent" / "models.json").write_text(json.dumps(models))
        env = {"PATH": os.environ["PATH"], "HOME": str(home), "PI_CODING_AGENT_DIR": str(home / "agent"),
               "LAB_GATEWAY_TOKEN": token, "PI_OFFLINE": "1", "PI_TELEMETRY": "0", "PI_SKIP_VERSION_CHECK": "1"}
        argv = ["node", os.environ["PI_CLI"], "--provider", "gateway", "--model", MODEL, "--no-extensions",
                "--no-mcp", "--no-skills", "--no-context-files", "--no-prompt-templates", "--no-session",
                "--tools", "read,edit,write,bash,grep,find,ls", "--print", "--mode", "json", "List the files."]
        run = subprocess.run(argv, cwd=home / "ws", env=env, stdin=subprocess.DEVNULL, capture_output=True,
                             timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])
        lines = [json.loads(line) for line in run.stdout.splitlines() if line.strip()]
        kinds = [e["type"] for e in lines]
        self.assertIn("tool_execution_end", kinds)
        ends = [e for e in lines if e["type"] == "message_end" and e["message"]["role"] == "assistant"]
        self.assertEqual([e["message"]["stopReason"] for e in ends], ["toolUse", "stop"])
        texts = [b["text"] for b in ends[-1]["message"]["content"] if b["type"] == "text"]
        self.assertEqual(texts, ["Found marker.txt."])
        report = self.meter.report()
        self.assertEqual([r["status"] for r in report["requests"]], ["reported", "reported"])
        self.assertEqual(sum(e["message"]["usage"]["totalTokens"] for e in ends), report["total_tokens"])
        self.assertNotIn(FAKE_KEY, run.stdout + run.stderr)
