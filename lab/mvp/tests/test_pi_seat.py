"""Line P2 offline checks: the `seat` CLI against a fake D3 daemon, the pi launcher and its configuration,
the fake pi policy and the evidence summary (docs/design/pi-seat.md). Docker suites: test_pi_seat_docker.py."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from lab.agents.lite.tools import tree_digest as lite_digest, walk_tree as lite_walk
from lab.mvp import seat_phase
from lab.mvp.seat_phase import BGA_FILES, base_files, bundle_digest, pi_summary
from ops.seat.pi import build, fake_policy, launch
from ops.seat.pi import seat as seatcli

REPO = Path(__file__).resolve().parents[3]
PI_DIR = REPO / "ops/seat/pi"
CASES = ["n6_m3_L1/s0", "n6_m6_L2/s0"]
CATALOG = "sha256:" + "c" * 64


class FakeDaemon:
    """The D3 seat verbs the helper uses, with seq checks and request-key replay."""

    def __init__(self, cases=CASES, objectives=None, polls_until_done=1):
        self.state, self.seq, self.events, self.keys = "issued", 1, [], {}
        self.cases = cases
        self.runs, self.polls, self.calls, self.receipts = {}, {}, [], {}
        self.objective = objectives or (lambda tree_n, case: 100 - tree_n)
        self.polls_until_done = polls_until_done
        self.freezes, self.refuse = [], {}

    def card(self):
        return {"task_id": "T-pi", "revision": 1, "attempt": 1, "seat_id": "seat-x"}

    def head(self):
        return {"task_id": "T-pi", "revision": 1, "attempt": 1, "state": self.state, "seq": self.seq,
                "card": self.card(), "events": list(self.events),
                "caller_keys": {str(e["seq"]): e["request_key"] for e in self.events},
                "budget_usage": {"dev_runs": {"remaining": 10 - len(self.runs)}}}

    def __call__(self, verb, params):
        self.calls.append((verb, dict(params)))
        if verb in self.refuse:
            return {"ok": False, "error": self.refuse[verb], "message": "refused by test"}
        if verb == "task.show":
            return {"ok": True, "result": self.head()}
        coords = {k: params.get(k) for k in ("task_id", "revision", "attempt")}
        if coords != {"task_id": "T-pi", "revision": 1, "attempt": 1}:
            return {"ok": False, "error": "invalid_request", "message": "segment"}
        key = params.get("request_key")
        if verb in ("task.ack", "task.start", "task.done"):
            if (verb, key) in self.keys:
                seq, receipt = self.keys[(verb, key)]
                if params["expected_seq"] != seq - 1:
                    return {"ok": False, "error": "conflict", "message": "replay with other params"}
                return {"ok": True, "result": receipt}
            if params["expected_seq"] != self.seq:
                return {"ok": False, "error": "stale", "message": "seq"}
            allowed = {"task.ack": ("issued", "acknowledged"), "task.start": ("acknowledged", "in_progress"),
                       "task.done": ("in_progress", "delivered")}[verb]
            if self.state != allowed[0] or (verb == "task.done" and not self.freezes):
                return {"ok": False, "error": "invalid_transition", "message": self.state}
            self.seq += 1
            self.state = allowed[1]
            self.events.append({"seq": self.seq, "revision": 1, "attempt": 1, "request_key": key, "to": self.state})
            receipt = {"seq": self.seq, "state": self.state}
            self.keys[(verb, key)] = (self.seq, receipt)
            return {"ok": True, "result": receipt}
        if verb == "input.list":
            return {"ok": True, "result": {"catalogs": [{"catalog": CATALOG, "instances": [
                {"name": c, "instance": "sha256:" + str(i) * 64} for i, c in enumerate(self.cases)]}]}}
        if verb == "dev.run":
            if self.state not in ("acknowledged", "in_progress"):
                return {"ok": False, "error": "invalid_transition", "message": self.state}
            if key not in self.runs:
                self.runs[key] = f"run-{len(self.runs) + 1}"
                self.polls[self.runs[key]] = 0
            return {"ok": True, "result": {"dev_run_id": self.runs[key]}}
        if verb == "dev.result":
            rid = params["dev_run_id"]
            self.polls[rid] += 1
            key = next(k for k, v in self.runs.items() if v == rid)
            _, _, tree, case = key.split("-", 3)
            trees = list(dict.fromkeys(k.split("-")[2] for k in self.runs))
            tree_n = trees.index(tree) + 1
            if self.polls[rid] <= self.polls_until_done:
                return {"ok": True, "result": {"status": "running", "verdict": None, "objective": None}}
            objective = self.objective(tree_n, case)
            verdict = "invalid" if objective is None else "valid"
            return {"ok": True, "result": {"status": "completed", "verdict": verdict, "objective": objective}}
        if verb == "freeze":
            if key not in self.receipts:
                self.receipts[key] = {"receipt": f"sha256:{len(self.receipts) + 1:064d}",
                                      "artifact": f"sha256:{len(self.receipts) + 7:064d}"}
                self.freezes.append(key)
            return {"ok": True, "result": self.receipts[key]}
        return {"ok": False, "error": "not_implemented", "message": verb}


class Clock:
    def __init__(self):
        self.now = 1_000.0

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.now += s


class SeatCli(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.work = self.tmp / "work"
        for rel, raw in base_files().items():
            (self.work / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.work / rel).write_bytes(raw)
        self.daemon = FakeDaemon()
        self.clock = Clock()
        self.card = {"task_id": "T-pi", "cases": CASES, "catalog": CATALOG, "entry": seat_phase.ENTRY,
                     "params": {"pop_size": 10}, "seed": 1, "cpu_seconds": 20, "wall_seconds": 20,
                     "session_start_ms": 1_000_000, "deliver_by_s": 600, "cap_s": 780, "result_wait_s": 30}
        self.state = seatcli.State(self.tmp / "home/.seat/state.json")

    def seat(self, *argv):
        out = io.StringIO()
        make = lambda: seatcli.Seat(self.card, self.daemon, self.work, self.state,  # noqa: E731
                                    clock=self.clock, sleep=self.clock.sleep)
        code = seatcli.main(list(argv), make=make, out=out)
        self.assertEqual(out.getvalue().count("\n"), 1)
        return code, json.loads(out.getvalue())

    def edit(self, old=b"win = i1 if fitness[i1] <= fitness[i2] else i2", new=b"win = i2 if fitness[i2] < fitness[i1] else i1"):
        path = self.work / "solvers/bga/bga.py"
        raw = path.read_bytes()
        self.assertEqual(raw.count(old), 1)
        path.write_bytes(raw.replace(old, new))

    def keys(self, verb):
        return [p.get("request_key") for v, p in self.daemon.calls if v == verb]

    def test_tree_digest_matches_the_daemon_bundle_and_lite(self):
        files = seatcli.walk_tree(self.work)
        self.assertEqual(sorted(files), sorted(BGA_FILES))
        self.assertEqual(seatcli.tree_digest(files), bundle_digest(base_files()))
        (self.work / "solvers/bga/__pycache__").mkdir()
        (self.work / "solvers/bga/__pycache__/x.pyc").write_bytes(b"x")
        (self.work / ".pi").mkdir()
        (self.work / ".hidden").write_text("x")
        self.assertEqual(seatcli.tree_digest(seatcli.walk_tree(self.work)), lite_digest(lite_walk(self.work)))
        self.assertEqual(seatcli.tree_digest(seatcli.walk_tree(self.work)), bundle_digest(base_files()))
        os.symlink("/etc/passwd", self.work / "solvers/link.py")
        code, out = self.seat("status")
        self.assertEqual((code, out["error"]), (1, "workspace_has_special_file"))

    def test_full_path_with_base_comparison_and_replayable_keys(self):
        self.assertEqual(self.seat("init")[0], 0)
        code, out = self.seat("run", "--all")  # the launcher's base run
        self.assertEqual((code, out["started"]), (0, sorted(CASES)))
        self.assertEqual([v for v, _ in self.daemon.calls if v in ("task.ack", "task.start")], ["task.ack", "task.start"])
        self.assertEqual(self.daemon.state, "in_progress")
        code, out = self.seat("status")
        self.assertEqual(out["next"], "edit solvers/bga/*.py (one small change), then seat run --all")
        self.assertFalse(out["modified"])
        self.assertEqual((out["deliver_in_s"], out["killed_in_s"]), (600, 780))
        code, out = self.seat("run", "--all")
        self.assertEqual((code, out["error"]), (1, "already_ran"))
        self.edit()
        code, out = self.seat("cases")
        self.assertEqual([c["name"] for c in out["cases"]], CASES)
        code, out = self.seat("run", "--all")
        self.assertEqual(code, 0)
        code, out = self.seat("result", "--wait")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["all_valid"])
        self.assertEqual({c: (r["objective"], r["base"], r["delta"]) for c, r in out["results"].items()},
                         {c: (98, 99, -1) for c in CASES})
        self.assertTrue(out["next"].startswith("seat freeze"))
        code, out = self.seat("freeze")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["next"], "seat done")
        code, out = self.seat("done")
        self.assertEqual((code, out["state"]), (0, "delivered"))
        self.assertEqual(self.seat("done")[1].get("already"), True)
        runs = self.keys("dev.run")
        tree = seatcli.short(seatcli.tree_digest(seatcli.walk_tree(self.work)))
        base = seatcli.short(bundle_digest(base_files()))
        self.assertEqual(runs, [f"pi-run-{base}-{c}" for c in CASES] + [f"pi-run-{tree}-{c}" for c in CASES])
        self.assertEqual(self.keys("freeze"), [f"pi-freeze-{tree}-1"])
        self.assertEqual(self.keys("task.done"), ["pi-done"])
        dev_run = next(p for v, p in self.daemon.calls if v == "dev.run")
        self.assertEqual((dev_run["entry"], dev_run["catalog"], dev_run["seed"], dev_run["cpu_seconds"]),
                         (seat_phase.ENTRY, CATALOG, 1, 20))

    def test_refusals_mirror_what_the_daemon_or_review_would_refuse(self):
        self.daemon.polls_until_done = 2
        self.seat("init")
        self.assertEqual(self.seat("result")[1]["error"], "run_first")
        self.assertEqual(self.seat("freeze")[1]["error"], "verify_first")
        self.assertEqual(self.seat("done")[1]["error"], "freeze_first")
        self.assertEqual(self.seat("run", "--case", "nope")[1]["error"], "unknown_case")
        code, out = self.seat("run", "--case", CASES[0])
        self.assertEqual((code, out["started"]), (0, [CASES[0]]))
        self.assertEqual(self.seat("freeze")[1]["error"], "verify_first")
        self.seat("run", "--all")
        self.assertEqual(self.seat("freeze")[1]["error"], "results_pending")
        code, out = self.seat("result")  # no wait: one poll
        self.assertEqual({r["status"] for r in out["results"].values()}, {"running"})
        self.assertIn("seat result --wait", out["next"])
        # An invalid case blocks freeze.
        self.daemon.objective = lambda tree_n, case: None if case == CASES[1] else 90
        code, out = self.seat("result", "--wait")
        self.assertFalse(out["all_valid"])
        code, out = self.seat("freeze")
        self.assertEqual((code, out["error"]), (1, "invalid_cases"))
        self.assertIn(CASES[1], out["message"])
        self.assertNotIn("freeze", [v for v, _ in self.daemon.calls])

    def test_edit_after_freeze_requires_a_new_freeze_with_a_fresh_key(self):
        self.seat("init")
        self.seat("run", "--all")
        self.seat("result", "--wait")
        self.assertEqual(self.seat("freeze")[0], 0)
        self.edit()
        code, out = self.seat("done")
        self.assertEqual((code, out["error"]), (1, "workspace_changed_since_freeze"))
        self.seat("run", "--all")
        self.seat("result", "--wait")
        self.assertEqual(self.seat("freeze")[0], 0)
        self.edit(new=b"win = i1 if fitness[i1] <= fitness[i2] else i2", old=b"win = i2 if fitness[i2] < fitness[i1] else i1")
        # Back to the base tree: its runs replay, but the freeze is a new operation with a new key.
        self.assertEqual(self.seat("run", "--all")[1]["error"], "already_ran")
        self.assertEqual(self.seat("freeze")[0], 0)
        base = seatcli.short(bundle_digest(base_files()))
        self.assertEqual(self.keys("freeze")[0], f"pi-freeze-{base}-1")
        self.assertEqual(self.keys("freeze")[2], f"pi-freeze-{base}-3")
        self.assertEqual(len(set(self.keys("freeze"))), 3)
        self.assertEqual(self.seat("done")[1]["state"], "delivered")

    def test_transition_retry_replays_the_original_seq(self):
        self.seat("init")
        self.seat("run", "--all")
        self.seat("result", "--wait")
        self.seat("freeze")
        self.seat("done")
        # A retry after a lost answer: the event with our key exists, so expected_seq is its seq - 1.
        seat = seatcli.Seat(self.card, self.daemon, self.work, self.state)
        head = seat.show()
        receipt = seat.transition("task.done", head, "pi-done")
        self.assertEqual(receipt["state"], "delivered")
        self.assertEqual(self.daemon.calls[-1][1]["expected_seq"], head["seq"] - 1)

    def test_daemon_refusals_and_client_errors_are_reported(self):
        self.seat("init")
        self.daemon.refuse["dev.run"] = "budget_exhausted"
        code, out = self.seat("run", "--all")
        self.assertEqual((code, out["error"]), (1, "budget_exhausted"))
        self.assertIn("refused by test", out["message"])

        def broken():
            raise OSError("socket gone")
        out = io.StringIO()
        self.assertEqual(seatcli.main(["status"], make=broken, out=out), 2)
        self.assertEqual(json.loads(out.getvalue())["error"], "client_error")

    def test_wait_is_bounded_by_the_session_cap(self):
        self.daemon.polls_until_done = 10 ** 6
        self.seat("init")
        self.seat("run", "--all")
        self.clock.now = 1_000 + 770  # 10 s before the cap
        code, out = self.seat("result", "--wait")
        self.assertEqual(code, 0)
        self.assertLessEqual(self.clock.now, 1_000 + 780)
        self.assertIn("still running", out["next"])
        self.assertIn("freeze a version that is valid on every case now", out["hurry"])
        self.assertLess(out["deliver_in_s"], 0)


class Launcher(unittest.TestCase):
    def test_pi_command_line_disables_everything_but_the_seven_tools(self):
        argv = launch.pi_argv("task")
        for flag in ("--no-extensions", "--no-mcp", "--no-skills", "--no-context-files", "--no-prompt-templates",
                     "--no-session", "--no-approve", "--offline", "--print"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--tools") + 1], "read,edit,write,bash,grep,find,ls")
        self.assertEqual(argv[argv.index("--mode") + 1], "json")
        self.assertEqual(argv[argv.index("--append-system-prompt") + 1], "/opt/pi-seat/instructions.md")
        self.assertEqual(argv[-2:], ["--", "task"])

    def test_config_lives_in_the_private_home_and_names_the_token_by_variable(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir(mode=0o700)
            token = Path(tmp) / "gateway.token"
            token.write_text("t" * 43 + "\n")
            env = {"LAB_GATEWAY_TOKEN_FILE": str(token), "LAB_SEAT_SOCKET": "/run/seat.sock", "LAB_SEAT_ID": "s",
                   "LAB_SEAT_GENERATION": "1", "LAB_SEAT_TOKEN_FILE": "/run/seat.token",
                   "LAB_GATEWAY_URL": "http://gateway:8000/v1"}
            old_env, old_cfg = dict(os.environ), launch.CONFIG
            os.environ.update(env)
            launch.CONFIG = PI_DIR
            try:
                pi_env = launch.configure(home, {"task_id": "T"}, "http://gateway:8000/v1")
                with self.assertRaises(ValueError):
                    launch.configure(Path(tmp) / "h2", {}, "https://evil.example/v1")
            finally:
                os.environ.clear()
                os.environ.update(old_env)
                launch.CONFIG = old_cfg
            agent = home / ".pi/agent"
            self.assertEqual(pi_env["PI_CODING_AGENT_DIR"], str(agent))
            self.assertEqual((pi_env["PI_OFFLINE"], pi_env["PI_TELEMETRY"], pi_env["PI_SKIP_VERSION_CHECK"]), ("1", "0", "1"))
            self.assertEqual(pi_env["LAB_GATEWAY_TOKEN"], "t" * 43)
            for path in (agent / "models.json", agent / "settings.json", home / ".seat/card.json"):
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertNotIn("t" * 43, path.read_text())
            models = json.loads((agent / "models.json").read_text())
            provider = models["providers"]["gateway"]
            self.assertEqual((provider["baseUrl"], provider["api"], provider["apiKey"]),
                             ("http://gateway:8000/v1", "openai-completions", "$LAB_GATEWAY_TOKEN"))
            [model] = provider["models"]
            self.assertEqual((model["id"], model["reasoning"], model["contextWindow"], model["maxTokens"]),
                             ("deepseek-flash", False, 131072, 8192))
            self.assertEqual(model["compat"], {"supportsDeveloperRole": False, "supportsStore": False,
                                               "supportsReasoningEffort": False, "maxTokensField": "max_tokens",
                                               "promptCacheKeyMode": "disabled"})
            settings = json.loads((agent / "settings.json").read_text())
            self.assertEqual((settings["defaultProjectTrust"], settings["cacheWarming"], settings["enableInstallTelemetry"]),
                             ("never", "off", False))
            # Each pi retry is a new gateway admission; an upstream 502 is charged at the full reservation.
            self.assertEqual((settings["retry"]["enabled"], settings["retry"]["provider"]["maxRetries"]), (False, 0))

    def test_forwarded_stream_is_bounded_and_drops_deltas(self):
        out, counts = io.BytesIO(), {"forwarded": 0, "dropped": 0, "truncated": 0, "over_cap": 0}
        n = launch.forward(b'{"type":"message_update","x":1}', out, counts, 0)
        n += launch.forward(json.dumps({"type": "message_end", "pad": "x" * (launch.LINE_BYTES + 1)}).encode(),
                            out, counts, n)
        n += launch.forward(b'{"type":"turn_end"}', out, counts, launch.STREAM_BYTES)
        self.assertEqual(counts, {"forwarded": 1, "dropped": 1, "truncated": 1, "over_cap": 1})
        self.assertEqual(json.loads(out.getvalue())["truncated_bytes"],
                         len(json.dumps({"type": "message_end", "pad": "x" * (launch.LINE_BYTES + 1)})))

    def test_cap_kills_the_process_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "child.pid"
            script = ("import os,subprocess,sys,time\n"
                      "print('{\"type\":\"agent_start\"}', flush=True)\n"
                      f"p=subprocess.Popen(['sleep','300']); open({str(marker)!r},'w').write(str(p.pid))\n"
                      "time.sleep(300)\n")
            out = io.BytesIO()
            started = time.monotonic()
            code, reason, counts, _ = launch.run_pi([sys.executable, "-c", script], dict(os.environ), 2,
                                                    started, out=out, cwd=tmp)
            self.assertEqual(reason, "cap")
            self.assertLess(time.monotonic() - started, 2 + 2 * launch.GRACE_S + 2)
            self.assertEqual(counts["forwarded"], 1)
            child = int(marker.read_text())
            time.sleep(.2)
            with self.assertRaises(ProcessLookupError):
                os.kill(child, 0)

    def test_pi_gets_an_empty_stdin(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = "import json,sys; print(json.dumps({'type': 'stdin', 'read': sys.stdin.read()}), flush=True)"
            out = io.BytesIO()
            code, reason, counts, _ = launch.run_pi([sys.executable, "-c", script], dict(os.environ), 20,
                                                    time.monotonic(), out=out, cwd=tmp)
            self.assertEqual((code, reason), (0, "exit"))
            self.assertEqual(json.loads(out.getvalue()), {"type": "stdin", "read": ""})

    def test_global_limit_is_the_gateway_constant(self):
        from lab.gateway.meter import GLOBAL_LIMIT
        self.assertIs(seat_phase.GLOBAL_LIMIT, GLOBAL_LIMIT)
        self.assertEqual(GLOBAL_LIMIT, 5_000_000)

    def test_stray_kill_is_a_noop_outside_the_seat_user(self):
        self.assertNotEqual(os.getuid(), launch.SEAT_UID)
        launch.kill_strays()  # must not signal this test's own processes


class Config(unittest.TestCase):
    def test_lockfile_pins_pi_and_node_modules_is_not_committed(self):
        lock = json.loads((PI_DIR / "package-lock.json").read_text())
        self.assertEqual(lock["packages"]["node_modules/@earendil-works/pi-coding-agent"]["version"], build.PI_VERSION)
        self.assertEqual(json.loads((PI_DIR / "package.json").read_text())["dependencies"],
                         {"@earendil-works/pi-coding-agent": build.PI_VERSION})
        self.assertTrue(all(p.get("resolved", "https://registry.npmjs.org/").startswith("https://registry.npmjs.org/")
                            and ("integrity" in p or not p.get("resolved")) for p in lock["packages"].values()))
        tracked = subprocess.run(["git", "ls-files", "ops/seat/pi"], cwd=REPO, capture_output=True, text=True).stdout
        self.assertNotIn("node_modules", tracked)
        dockerfile = (PI_DIR / "Dockerfile").read_text()
        self.assertRegex(dockerfile, r"FROM node:22-bookworm-slim@sha256:[0-9a-f]{64}\n")
        self.assertIn("npm ci --ignore-scripts --omit=dev", dockerfile)
        self.assertEqual(len(build.context_digest()), 71)

    def test_instructions_cover_the_work_plan_and_limits(self):
        text = (PI_DIR / "instructions.md").read_text()
        for phrase in ("solvers/bga/", "seat run --all", "seat result --wait", "seat freeze", "seat done",
                       "600 s", "780 s", "invalid", "base"):
            self.assertIn(phrase, text)

    def test_harness_and_budget_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "s" / "seat"
            with self.assertRaisesRegex(ValueError, "harness"):
                seat_phase.run_seat_phase(root, real=False, linux_deps=None, dev_cases=None, harness="other")
            with self.assertRaisesRegex(ValueError, "token_budget"):
                seat_phase.run_seat_phase(root, real=False, linux_deps=None, dev_cases=None,
                                          token_budget=5_000_001, harness="pi")
            with self.assertRaisesRegex(ValueError, "pi_cap_s"):
                seat_phase.run_seat_phase(root, real=False, linux_deps=None, dev_cases=None, harness="pi",
                                          pi_cap_s=781)
            with self.assertRaisesRegex(ValueError, "fake pi policy"):
                seat_phase.run_seat_phase(root, real=True, linux_deps=None, dev_cases=None, harness="pi",
                                          pi_fake_policy="ops.seat.pi.fake_policy:stall")
            self.assertFalse(root.exists())


class FakePolicyAndSummary(unittest.TestCase):
    TOOLS = [{"type": "function", "function": {"name": n}} for n in ("read", "edit", "write", "bash", "grep", "find", "ls")]

    def test_edit_is_built_from_the_lines_pi_read(self):
        text = (REPO / "solvers/bga/bga.py").read_text()
        line = next(i for i, l in enumerate(text.splitlines(), 1) if fake_policy.ANCHOR in l)
        window = "\n".join(text.splitlines()[line - 5:line + 3]) + "\n\n[more lines in file]"
        args = fake_policy.edit_args(window)
        [edit] = args["edits"]
        self.assertEqual(text.count(edit["oldText"]), 1)
        self.assertIn(fake_policy.NEW_LINE, edit["newText"])
        msgs = [{"role": "user", "content": "go"}]
        self.assertEqual(fake_policy.respond({"messages": msgs, "tools": self.TOOLS})["tool_calls"][0]["name"], "grep")
        self.assertIn("mismatch", fake_policy.respond({"messages": msgs, "tools": self.TOOLS[:3]})["content"])
        msgs += [{"role": "assistant", "content": None}, {"role": "tool", "content": f"bga.py:{line}: x"}]
        step = fake_policy.respond({"messages": msgs, "tools": self.TOOLS})
        self.assertEqual(step["tool_calls"][0]["arguments"]["offset"], line - 4)

    def test_summary_is_bounded(self):
        lines = [json.dumps({"type": "message_end", "message": {"role": "assistant", "stopReason": "toolUse",
                                                                "usage": {"input": 5, "output": 2, "totalTokens": 7},
                                                                "content": [{"type": "toolCall", "name": "bash"}]}}),
                 json.dumps({"type": "tool_execution_start", "toolName": "bash", "args": {"command": "x" * 5000}}),
                 json.dumps({"type": "agent_end", "messages": [{"role": "user"}] * 3}), "not json",
                 json.dumps({"type": "seat_harness", "event": "exit", "reason": "cap"})]
        out = pi_summary(lines)
        self.assertEqual(out["turns"], [{"stop": "toolUse", "error": None, "usage": {"input": 5, "output": 2,
                                                                                    "totalTokens": 7}, "tools": ["bash"]}])
        self.assertLess(len(out["tools"][0]["args"]["command"]), 400)
        self.assertEqual(out["unparsed"], 1)
        self.assertEqual(out["harness"][0]["reason"], "cap")
        self.assertEqual([e for e in out["events"] if e["type"] == "agent_end"][0]["messages"], 3)


if __name__ == "__main__":
    unittest.main()
