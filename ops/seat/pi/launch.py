#!/usr/bin/python3 -B
"""seat-pi: start one pi session in the seat container (docs/design/pi-seat.md section 3).

Reads one JSON object on stdin: {"card": {...}, "prompt": str, "cap_s": int, "base_run": bool}.

1. Writes pi's configuration into the private, tmpfs-backed seat HOME (never into /work): the agent
   directory (PI_CODING_AGENT_DIR) with models.json and settings.json, and the seat card file for `seat`.
2. Records the unmodified workspace as the base version (`seat init`) and, with base_run, dev.runs it on
   every case (`seat run --all`), so the model can compare its edit with base objectives.
3. Runs pi in its own session and process group, forwarding its JSONL events on stdout. Streaming deltas
   (message_update, tool_execution_update) are counted, not forwarded; every forwarded line is bounded and
   the whole stream is capped. At cap_s seconds the process group gets SIGTERM, then SIGKILL; after pi
   exits every other process of the seat user is killed. The host enforces the same cap independently.

The launcher's own records have {"type": "seat_harness", ...}. Exit status: pi's, or 124 at the cap.
"""
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
import time

CONFIG = Path("/opt/pi-seat")
TOOLS = "read,edit,write,bash,grep,find,ls"
LINE_BYTES = 256 * 1024
STREAM_BYTES = 16 * 1024 * 1024
STDERR_BYTES = 64 * 1024
DROPPED = ("message_update", "tool_execution_update")
GRACE_S = 3
SEAT_UID = 21001
# pi --print ends its run when the model answers with text instead of a tool call (mvp-real-3 stopped after
# 174 s that way, undelivered). The launcher then resumes the SAME session while time is left (D-018).
MAX_CONTINUATIONS = 6
MIN_CONTINUE_S = 45
SESSION_ID = "seat"
CONTINUE = ("The card is NOT delivered yet; you stopped without a tool call. seat status: {status}\n"
            "Continue now. Every reply must be a tool call until `seat done` succeeds. If the current version is "
            "valid on every case and not worse than base, run `seat freeze` and then `seat done` now; otherwise "
            "fix or revert your edit, `seat run --all`, `seat result --wait`, then freeze and finish.")


def emit(record):
    sys.stdout.write(json.dumps({"type": "seat_harness", **record}, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def pi_argv(prompt, instructions=CONFIG / "instructions.md", session_dir=None):
    session = ["--no-session"] if session_dir is None else ["--session-dir", str(session_dir), "--session-id", SESSION_ID]
    return ["pi", "--no-extensions", "--no-mcp", "--no-skills", "--no-context-files", "--no-prompt-templates",
            "--no-themes", "--no-approve", *session, "--offline", "--provider", "gateway",
            "--model", "deepseek-flash", "--thinking", "off", "--tools", TOOLS, "--print", "--mode", "json",
            "--append-system-prompt", str(instructions), "--", prompt]


def write_private(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as out:
        out.write(data)


def configure(home, card, gateway_url):
    """Create the agent dir and card file in the private HOME; return the pi process environment."""
    if not re.fullmatch(r"http://[a-z0-9.-]+:[0-9]{1,5}/v1", gateway_url):
        raise ValueError("unexpected gateway URL")
    agent = home / ".pi" / "agent"
    seat_dir = home / ".seat"
    for d in (home / ".pi", agent, home / ".pi" / "sessions", seat_dir):
        d.mkdir(mode=0o700)
    models = json.loads((CONFIG / "models.json").read_text())
    models["providers"]["gateway"]["baseUrl"] = gateway_url
    write_private(agent / "models.json", json.dumps(models, indent=1))
    write_private(agent / "settings.json", (CONFIG / "settings.json").read_text())
    write_private(seat_dir / "card.json", json.dumps(card))
    token = Path(os.environ["LAB_GATEWAY_TOKEN_FILE"]).read_text().strip()
    if not token:
        raise ValueError("empty gateway credential")
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "USER": "seat", "SHELL": "/bin/bash",
           "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1", "TMPDIR": "/tmp",
           "PI_CODING_AGENT_DIR": str(agent), "PI_OFFLINE": "1", "PI_TELEMETRY": "0", "PI_SKIP_VERSION_CHECK": "1",
           "LAB_GATEWAY_TOKEN": token, "SEAT_CARD": str(seat_dir / "card.json"), "SEAT_WORKSPACE": "/work",
           "PYTHONPATH": "/app", "PYTHONDONTWRITEBYTECODE": "1", "NO_PROXY": "*", "no_proxy": "*"}
    for name in ("LAB_SEAT_SOCKET", "LAB_SEAT_ID", "LAB_SEAT_GENERATION", "LAB_SEAT_TOKEN_FILE", "LAB_GATEWAY_URL"):
        env[name] = os.environ[name]
    return env


def seat(env, *args):
    cp = subprocess.run(["seat", *args], env=env, cwd="/work", stdin=subprocess.DEVNULL,
                        capture_output=True, timeout=60)
    try:
        answer = json.loads(cp.stdout)
    except ValueError:
        answer = {"ok": False, "error": "unparsed_output"}
    return {k: answer.get(k) for k in ("ok", "error", "message", "workspace", "base", "started")
            if k in answer}


def seat_status(env):
    """The fields of `seat status` that tell the model where it stands (no paths, no credentials)."""
    cp = subprocess.run(["seat", "status"], env=env, cwd="/work", stdin=subprocess.DEVNULL,
                        capture_output=True, timeout=60)
    try:
        answer = json.loads(cp.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ok": False, "error": "unparsed_output"}
    return {k: answer[k] for k in ("ok", "state", "workspace", "modified", "frozen_current", "dev_runs_left",
                                   "deliver_in_s", "next", "error", "message") if k in answer}


def kill_group(pid, sig):
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):  # the group is gone (macOS reports EPERM for a zombie leader)
        pass


def run_pi(argv, env, cap_s, started, out=sys.stdout.buffer, cwd="/work"):
    """Forward bounded JSONL; return (pi exit code, "exit" or "cap", counters, stderr tail)."""
    proc = subprocess.Popen(argv, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, start_new_session=True)
    deadline = started + cap_s
    counts = {"forwarded": 0, "dropped": 0, "truncated": 0, "over_cap": 0}
    written, buf, err = 0, b"", b""
    reason = "exit"
    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ, "out")
    sel.register(proc.stderr, selectors.EVENT_READ, "err")
    killed_at = exited_at = None
    while sel.get_map():
        now = time.monotonic()
        if exited_at is None and proc.poll() is not None:
            exited_at = now
        if (exited_at is not None and now > exited_at + GRACE_S) or now > deadline + 3 * GRACE_S:
            # A descendant that escaped the group still holds a pipe: stop reading and kill it.
            kill_strays()
            break
        if killed_at is None and now >= deadline:
            reason = "cap"
            kill_group(proc.pid, signal.SIGTERM)
            killed_at = now
        elif killed_at is not None and now >= killed_at + GRACE_S:
            kill_group(proc.pid, signal.SIGKILL)
            killed_at = float("inf")
        for key, _ in sel.select(0.5):
            chunk = os.read(key.fileobj.fileno(), 65536)
            if not chunk:
                sel.unregister(key.fileobj)
                continue
            if key.data == "err":
                err = (err + chunk)[-STDERR_BYTES:]
                continue
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                written += forward(line, out, counts, written)
            if len(buf) > LINE_BYTES:  # an unterminated line beyond the bound: keep only its size
                counts["truncated"] += 1
                buf = b""
    if buf:
        written += forward(buf, out, counts, written)
    kill_group(proc.pid, signal.SIGKILL)
    code = proc.wait()
    proc.stdout.close()
    proc.stderr.close()
    sel.close()
    return code, reason, counts, err


def forward(line, out, counts, written):
    if not line.strip():
        return 0
    try:
        kind = json.loads(line).get("type")
    except (ValueError, AttributeError):
        kind = None
    if kind in DROPPED:
        counts["dropped"] += 1
        return 0
    if len(line) > LINE_BYTES:
        counts["truncated"] += 1
        line = json.dumps({"type": kind or "unparsed", "truncated_bytes": len(line)}).encode()
    if written + len(line) + 1 > STREAM_BYTES:
        counts["over_cap"] += 1
        return 0
    out.write(line + b"\n")
    out.flush()
    counts["forwarded"] += 1
    return len(line) + 1


def kill_strays():
    """Every other process of the seat user (PID 1 and this process are exempt from kill(-1)).

    Only ever as the container's seat user: anywhere else kill(-1) would hit unrelated processes."""
    if os.getuid() != SEAT_UID:
        return
    try:
        os.kill(-1, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def main():
    started = time.monotonic()
    os.umask(0o027)
    spec = json.loads(sys.stdin.read())
    cap_s = int(spec["cap_s"])
    if not 1 <= cap_s <= 780:
        raise ValueError("cap_s must be within the 780 s session cap")
    card = dict(spec["card"], session_start_ms=time.time_ns() // 1_000_000, cap_s=cap_s)
    env = configure(Path(os.environ.get("HOME", "/home/seat")), card, os.environ["LAB_GATEWAY_URL"])
    emit({"event": "start", "cap_s": cap_s, "argv": pi_argv("<task prompt>")[:-1]})
    emit({"event": "seat_init", **seat(env, "init")})
    if spec.get("base_run"):
        emit({"event": "base_run", **seat(env, "run", "--all")})
    sessions = Path(env["HOME"]) / ".pi" / "sessions"
    code, reason, counts, err = run_pi(pi_argv(spec["prompt"], session_dir=sessions), env, cap_s, started)
    continuations = 0
    while reason == "exit" and continuations < MAX_CONTINUATIONS:
        status = seat_status(env)
        left = cap_s - (time.monotonic() - started)
        if status.get("state") == "delivered" or left < MIN_CONTINUE_S:
            break
        continuations += 1
        emit({"event": "continue", "n": continuations, "state": status.get("state"), "left_s": round(left)})
        code, reason, more, err = run_pi(pi_argv(CONTINUE.format(status=json.dumps(status, separators=(",", ":"))),
                                                 session_dir=sessions), env, cap_s, started)
        counts = {k: counts[k] + more[k] for k in counts}
    kill_strays()
    emit({"event": "exit", "reason": reason, "pi_exit": code, "elapsed_s": round(time.monotonic() - started, 1),
          "continuations": continuations, "events": counts, "stderr_tail": err[-4096:].decode("utf-8", "replace")})
    return 124 if reason == "cap" else (code if code >= 0 else 128 - code)


if __name__ == "__main__":
    sys.exit(main())
