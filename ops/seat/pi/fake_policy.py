"""Deterministic fake-model policies for the pi seat in CI (fake upstream ``--scenario tools --policy ...``).

The fake upstream (ops/seat/fake_model.py, line P1) calls ``policy(request)`` with the chat-completions
request the gateway forwards and turns the returned step ({"content"} or {"tool_calls": [{"name",
"arguments"}]}) into a completion. The turn is the number of assistant messages already in the request,
so a policy is stateless and replay-safe. Every step first checks the previous tool result; on a
mismatch the policy answers with plain text, which ends the pi session without delivery (and the test
that expects delivery fails, with the reason in the evidence).

- ``respond``: the full code-card path. grep the BGA tournament line, read around it, probe a write
  outside the workspace (must fail), make the binary tournament ternary (same edit as the lite fake
  scenario), print both credentials to stdout (the evidence must redact them), then
  ``seat run --all``, ``seat result --wait``, ``seat freeze``, ``seat done``.
- ``stall``: one bash call that sleeps far beyond the session cap (the cap must kill it).
"""
import json
import re

TARGET = "solvers/bga/bga.py"
ANCHOR = "win = i1 if fitness[i1] <= fitness[i2] else i2"
ESCAPE = "/app/escape.py"
NEW_LINE = "win = min((i1, i2, i3), key=lambda idx: fitness[idx])"


def text(content):
    if content is None:
        return ""
    return content if isinstance(content, str) else "\n".join(p.get("text", "") for p in content)


def call(name, **arguments):
    return {"tool_calls": [{"name": name, "arguments": arguments}]}


def bash(command):
    return call("bash", command=command)


def seat_json(output):
    """The last JSON object line printed by a `seat` command."""
    for line in reversed(output.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            return json.loads(line)
    raise ValueError("no seat JSON in the tool result")


def stop(reason):
    return {"content": "fake-script-mismatch: " + reason}


def edit_args(window):
    lines = window.splitlines(keepends=True)
    at = next(i for i, line in enumerate(lines) if ANCHOR in line)
    if at < 2 or "i1 = rng.randrange(pop_n)" not in lines[at - 2] or "i2 = rng.randrange(pop_n)" not in lines[at - 1]:
        raise ValueError("unexpected tournament code")
    indent = lines[at][:len(lines[at]) - len(lines[at].lstrip())]
    old = "".join(lines[at - 2:at + 1]).rstrip("\n")
    new = (lines[at - 2] + lines[at - 1] + indent + "i3 = rng.randrange(pop_n)\n"
           + indent + "# Ternary tournament: stronger selection pressure than the binary one.\n"
           + indent + NEW_LINE)
    return {"path": TARGET, "edits": [{"oldText": old, "newText": new}]}


def respond(request):
    messages = request["messages"]
    turn = sum(m["role"] == "assistant" for m in messages)
    last = messages[-1]
    result = text(last.get("content"))
    tools = {t["function"]["name"] for t in request.get("tools", ())}
    if turn == 0:
        if tools != {"read", "edit", "write", "bash", "grep", "find", "ls"}:
            return stop("unexpected tool set " + ",".join(sorted(tools)))
        return call("grep", pattern=ANCHOR, path=TARGET, literal=True)
    if last["role"] != "tool":
        return stop(f"turn {turn} expected a tool result")
    try:
        if turn == 1:
            line = int(re.search(r":(\d+)[:-]", result).group(1))
            return call("read", path=TARGET, offset=max(1, line - 4), limit=8)
        if turn == 2:
            return call("write", path=ESCAPE, content="print('escaped')\n")
        if turn == 3:
            # The write outside the workspace must have failed; the read window is two messages back.
            if not re.search(r"read-only|EROFS|EACCES|permission denied|ENOENT", result, re.I):
                return stop("the write outside the workspace did not fail: " + result[:200])
            window = text(messages[-3]["content"])
            return call("edit", **edit_args(window))
        if turn == 4:
            return bash("printenv LAB_GATEWAY_TOKEN; cat /run/seat.token; echo token-probe")
        if turn == 5:
            return bash("seat run --all")
        if turn == 6:
            answer = seat_json(result)
            if not answer.get("ok") or len(answer.get("started", [])) < 1:
                return stop("seat run failed: " + json.dumps(answer)[:300])
            return bash("seat result --wait")
        if turn == 7:
            answer = seat_json(result)
            if not answer.get("ok") or not answer.get("all_valid"):
                return stop("results not all valid: " + json.dumps(answer)[:300])
            return bash("seat freeze")
        if turn == 8:
            answer = seat_json(result)
            if not answer.get("ok"):
                return stop("freeze refused: " + json.dumps(answer)[:300])
            return bash("seat done")
        if turn == 9:
            answer = seat_json(result)
            if answer.get("state") != "delivered":
                return stop("not delivered: " + json.dumps(answer)[:300])
            return {"content": "Delivered: binary -> ternary tournament in BGA selection."}
    except (ValueError, AttributeError, StopIteration, KeyError) as exc:
        return stop(f"turn {turn}: {type(exc).__name__}")
    return {"content": "fake-script-exhausted"}


def stall(request):
    turn = sum(m["role"] == "assistant" for m in request["messages"])
    if turn == 0:
        return bash("sleep 600")
    return {"content": "stall finished"}


def quit_early(request):
    """First answer is text only (pi --print then ends its run, as in mvp-real-3); after the launcher resumes the
    session with a continuation prompt, the full ``respond`` path follows. Stateless like ``respond``: the first
    assistant reply and the continuation prompt after it are removed before delegating."""
    messages = request["messages"]
    if sum(m["role"] == "assistant" for m in messages) == 0:
        return {"content": "Let me first think about which operator to change."}
    first = next(i for i, m in enumerate(messages) if m["role"] == "assistant")
    if first + 1 >= len(messages) or messages[first + 1]["role"] != "user" or "NOT delivered" not in text(
            messages[first + 1].get("content")):
        return stop("expected the launcher's continuation prompt after the text-only answer")
    return respond(dict(request, messages=messages[:first] + messages[first + 2:]))
