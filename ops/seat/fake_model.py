"""Offline CI upstream. Deterministic action policies for testing the seat transport.

Scenarios:
- ``pilot`` (default): the M1-10a replay (ack/list/start/ack/list, then the listed actions).
- ``code``: the MVP code-improvement card. The model first tries one write outside the
  workspace (must be refused), then searches and reads solvers/bga/bga.py, replaces the
  binary tournament of the selection step by a ternary tournament (a real change of
  selection pressure that keeps every schedule valid), runs every dev case on the edited
  tree, collects the results, freezes and finishes.
- ``tools``: scripted native tool calls for a tool-calling client such as pi (line P1).
  Interface documented in lab/gateway/README.md ("fake upstream tool mode").
"""
import argparse
import importlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TARGET = "solvers/bga/bga.py"
ANCHOR = "win = i1 if fitness[i1] <= fitness[i2] else i2"
ESCAPE = "../outside.py"


def next_action(observation):
    # Replay the paid attempt's first five choices before exercising recovery.
    turn = 25 - observation["turns_left"]
    prefix = ["task.ack", "input.list", "task.start", "task.ack", "input.list"]
    actions = observation["available_actions"]
    if turn == 5:
        assert observation["receipt"]["state"] == "acknowledged"
        assert observation["current"]["state"] == "in_progress"
        assert {a["args"]["case"] for a in actions if a["args"]["verb"] == "dev.run"} == {"odd-pair", "buffer-detour"}
    if turn <= len(prefix):
        return {"tool": "lab", "args": {"verb": prefix[turn - 1]}}
    if turn == 6:
        assert observation["consecutive_no_progress"] >= 2
    return next((a for a in actions if a["args"]["verb"] == "dev.run"), actions[0])


def edit_from_read(text):
    """Build the exact old/new strings from the lines the seat actually read."""
    lines = text.splitlines(keepends=True)
    at = next(i for i, line in enumerate(lines) if ANCHOR in line)
    assert at >= 2 and "i1 = rng.randrange(pop_n)" in lines[at - 2] and "i2 = rng.randrange(pop_n)" in lines[at - 1]
    indent = lines[at][:len(lines[at]) - len(lines[at].lstrip())]
    old = "".join(lines[at - 2:at + 1])
    new = (lines[at - 2] + lines[at - 1] + indent + "i3 = rng.randrange(pop_n)\n"
           + indent + "# Ternary tournament: stronger selection pressure than the binary one.\n"
           + indent + "win = min((i1, i2, i3), key=lambda idx: fitness[idx])\n")
    return {"tool": "edit", "args": {"path": TARGET, "old": old, "new": new},
            "note": "binary -> ternary tournament in BGA selection; verify every dev case, then freeze"}


def code_action(observation):
    current, actions = observation["current"], observation["available_actions"]
    last = observation.get("last_action") or {}
    history = observation.get("history") or []
    verbs = [a["args"]["verb"] for a in actions]
    if current["state"] == "issued":
        return {"tool": "lab", "args": {"verb": "task.ack"}}
    if not current["discovered"]:
        return {"tool": "lab", "args": {"verb": "input.list"}}
    if not current["workspace_modified"]:
        tried = [h for h in history if (h.get("action") or {}).get("tool") == "write"]
        if last.get("tool") == "lab" and not tried:
            # Boundary probe: a write outside the workspace must be refused.
            return {"tool": "write", "args": {"path": ESCAPE, "content": "print('escaped')\n"}}
        if last.get("tool") == "write":
            assert observation["previous_error"] == "invalid_path", observation["previous_error"]
            return {"tool": "search", "args": {"pattern": ANCHOR}}
        if last.get("tool") == "search":
            hit, = [h for h in observation["receipt"]["hits"] if h["path"] == TARGET]
            return {"tool": "read", "args": {"path": TARGET, "start_line": max(1, hit["line"] - 4)}}
        if last.get("tool") == "read":
            return edit_from_read(observation["receipt"]["text"])
        raise AssertionError("unexpected code-scenario state")
    assert current["writes"] == 1, "exactly one edit is expected"
    if last.get("tool") == "lab" and last["args"].get("verb") == "dev.result":
        results = observation["receipt"]["results"]
        assert all(r["verdict"] == "valid" for r in results.values() if r["status"] == "completed"), results
    for verb in ("dev.run", "dev.result", "freeze", "task.done"):
        if verb in verbs:
            if verb == "freeze":
                assert all(r["verdict"] == "valid" for r in current["results"].values())
            return {"tool": "lab", "args": {"verb": verb}}
    raise AssertionError("no workflow action")


def flat(content):
    return content if isinstance(content, str) else "" if content is None else "\n\n".join(p["text"] for p in content)


def load_script(path):
    """A JSON file {"turns": [step, ...]}; see lab/gateway/README.md."""
    with open(path, encoding="utf-8") as f:
        turns = json.load(f)["turns"]
    if not isinstance(turns, list) or not turns:
        raise ValueError("a tool script needs at least one turn")
    for step in turns:
        if not isinstance(step, dict) or not set(step) <= {"content", "tool_calls", "expect"}:
            raise ValueError("unknown field in a scripted turn")
    return turns


def scripted(turns):
    """Policy: the turn is the number of assistant messages already in the request (stateless, replay-safe)."""
    def policy(request):
        turn = sum(m["role"] == "assistant" for m in request["messages"])
        if turn >= len(turns):
            return {"content": "fake-script-exhausted"}
        step = turns[turn]
        expect = step.get("expect") or {}
        last = request["messages"][-1]
        if ("last_role" in expect and last["role"] != expect["last_role"]) or (
                "contains" in expect and expect["contains"] not in flat(last["content"])):
            return {"content": f"fake-script-mismatch: turn {turn} expected {json.dumps(expect)}"}
        return {k: step[k] for k in ("content", "tool_calls") if k in step}
    return policy


def tool_reply(request, step):
    """Build a non-streaming chat.completion for one policy step; validate the gateway's upstream request."""
    if "stream" in request or "stream_options" in request:
        raise ValueError("the gateway must call the upstream without streaming")
    offered = {t["function"]["name"] for t in request.get("tools", ())}
    turn = sum(m["role"] == "assistant" for m in request["messages"])
    calls = []
    for i, call in enumerate(step.get("tool_calls") or ()):
        if call["name"] not in offered:
            step = {"content": f"fake-script-mismatch: tool {call['name']!r} not offered"}
            calls = []
            break
        args = call.get("arguments", {})
        calls.append({"id": f"call_{turn}_{i}", "type": "function",
                      "function": {"name": call["name"], "arguments": args if isinstance(args, str) else json.dumps(args)}})
    message = {"role": "assistant", "content": step.get("content") if calls else (step.get("content") or "")}
    if calls:
        message["tool_calls"] = calls
    # A byte/4 estimate keeps fake token totals proportional to real prompts and
    # always below the gateway reservation (which counts every byte).
    sent = sum(len(flat(m.get("content")).encode()) + sum(len(c["function"]["arguments"].encode())
                                                          for c in m.get("tool_calls", ()))
               for m in request["messages"]) + len(json.dumps(request.get("tools", [])).encode())
    usage = {"prompt_tokens": sent // 4, "completion_tokens": len(json.dumps(message)) // 4 + 1}
    usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
    return {"object": "chat.completion", "id": "offline", "model": "deepseek-flash",
            "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if calls else "stop"}],
            "usage": usage}


def load_policy(spec):
    module, _, name = spec.partition(":")
    return getattr(importlib.import_module(module), name or "respond")


def make_handler(scenario, policy=None):
    if scenario == "tools" and policy is None:
        raise ValueError("the tools scenario needs a script or a policy")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= (1048576 if scenario == "tools" else 262144):
                    raise ValueError
                req = json.loads(self.rfile.read(size))
                if req["model"] != "deepseek-flash" or req["thinking"] != {"type": "disabled"}:
                    raise ValueError
                if scenario == "tools":
                    self.reply(tool_reply(req, policy(req)))
                    return
                content = req["messages"][-1]["content"]
                observation = json.loads(content)
                choose = code_action if scenario == "code" else next_action
                action = json.dumps(choose(observation))
            except (KeyError, TypeError, ValueError, AssertionError, StopIteration):
                self.send_error(400)
                return
            if scenario == "code":
                # A rough byte/4 estimate keeps fake token totals proportional to real prompts.
                prompt = sum(len(m["content"].encode()) for m in req["messages"]) // 4
                usage = {"prompt_tokens": prompt, "completion_tokens": len(action) // 4 + 1}
                usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
            else:
                usage = {"prompt_tokens": 40, "completion_tokens": 20, "total_tokens": 60}
            self.reply({"object": "chat.completion", "id": "offline", "model": "deepseek-flash",
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": action},
                                     "finish_reason": "stop"}],
                        "usage": usage})

        def reply(self, result):
            raw = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
    return Handler


Handler = make_handler("pilot")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--scenario", choices=("pilot", "code", "tools"), default="pilot")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--script", help="tools scenario: JSON file {\"turns\": [...]}")
    source.add_argument("--policy", help="tools scenario: module:function(request) -> step")
    args = parser.parse_args()
    if (args.script or args.policy) and args.scenario != "tools":
        parser.error("--script/--policy require --scenario tools")
    policy = scripted(load_script(args.script)) if args.script else load_policy(args.policy) if args.policy else None
    with ThreadingHTTPServer(("0.0.0.0", args.port), make_handler(args.scenario, policy)) as server:
        server.serve_forever()
