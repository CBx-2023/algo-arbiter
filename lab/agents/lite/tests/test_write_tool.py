"""Bounded workspace writes and the code-improvement loop of lab-lite-agent (MVP §4A)."""
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import unittest

from lab.agents.lite.agent import CODE_INSTRUCTIONS, parse_action, play
from lab.agents.lite.tools import (MAX_FILE_BYTES, SeatTools, ToolError, read_workspace, search_workspace,
                                   tree_digest, walk_tree, write_workspace)
from lab.agents.lite.tests.test_lite import fake_gateway
from ops.seat import fake_model

REPO = Path(__file__).resolve().parents[4]
BGA = ("__init__.py", "__main__.py", "model.py", "decoder.py", "bga.py", "cli.py")
GEN = "sha256:" + "d" * 64
CASES = ("n6_m3_L1/s0", "n6_m6_L2/s0")


def seed(work):
    (work / "solvers/bga").mkdir(parents=True)
    for name in BGA:
        shutil.copyfile(REPO / "solvers/bga" / name, work / "solvers/bga" / name)


class CodeSeat:
    """An in-process D3 stand-in: per-request-key runs, all results valid."""

    def __init__(self):
        self.state, self.seq, self.events, self.transitions = "issued", 1, [], {}
        self.runs, self.freezes, self.calls = {}, {}, []

    def rpc(self, verb, params):
        self.calls.append((verb, params.get("request_key")))
        if verb == "task.show":
            return {"ok": True, "result": {
                "state": self.state, "seq": self.seq, "events": self.events[:],
                "card": {"task_id": "T1", "revision": 1, "attempt": 1, "goal": "Improve BGA",
                         "budget": {"max_turns": 40, "tokens": {"limit": 200000, "enforcement": "hard"}}}}}
        if verb in self.transitions:
            return {"ok": True, "result": self.transitions[verb]}
        if verb == "task.ack":
            self.state, self.seq = "acknowledged", self.seq + 1
            result = {"state": self.state, "seq": self.seq}
        elif verb == "input.list":
            result = {"catalogs": [{"catalog": GEN, "instances": [
                {"name": n, "instance": "sha256:" + str(i) * 64} for i, n in enumerate(CASES, 1)]}]}
        elif verb == "dev.run":
            assert params["params"] == {"pop_size": 10, "max_iter": 10, "decoder": "faithful"}
            if self.state == "acknowledged":
                self.state, self.seq = "in_progress", self.seq + 1
            result = self.runs.setdefault(params["request_key"], {"dev_run_id": "dev-" + str(len(self.runs))})
        elif verb == "dev.result":
            result = {"status": "completed", "verdict": "valid", "objective": 100, "selected_seq": 1}
        elif verb == "freeze":
            result = self.freezes.setdefault(params["request_key"], {"receipt": "freeze-" + params["request_key"]})
        elif verb == "task.done":
            self.state, self.seq = "delivered", self.seq + 1
            result = {"state": self.state, "seq": self.seq}
        else:
            raise AssertionError(verb)
        if verb in ("task.ack", "task.done"):
            result.update(task_id="T1", revision=1, attempt=1, event=f"event-{self.seq}")
            self.transitions[verb] = result
            self.events.append(dict(revision=1, attempt=1, seq=self.seq, request_key=params["request_key"]))
        return {"ok": True, "result": result}


class Workspace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "work"
        self.outside = self.base / "outside"
        self.root.mkdir()
        self.outside.mkdir()
        (self.root / "pkg").mkdir()
        self.victim = self.outside / "victim.py"
        self.victim.write_bytes(b"original\n")

    def assert_untouched(self):
        self.assertEqual(self.victim.read_bytes(), b"original\n")
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), ["victim.py"])
        self.assertFalse((self.base / "escape.py").exists())

    def test_rejects_traversal_absolute_and_dot_paths(self):
        bad = ["../escape.py", "pkg/../../escape.py", "/tmp/escape.py", str(self.base / "escape.py"),
               ".bashrc", "pkg/.hidden", ".git/config", "pkg/./x.py", "pkg//x.py", "pkg/", "", "a\x00b",
               "__pycache__/x.pyc", "pkg/__pycache__/x.pyc", "pkg/sp ace.py", "pkg\\..\\x.py", "x" * 600]
        for path in bad:
            with self.subTest(path=path), self.assertRaisesRegex(ToolError, "invalid_path"):
                write_workspace(self.root, path, b"x")
        for path in (None, 3, ["a"]):
            with self.assertRaisesRegex(ToolError, "invalid_path"):
                write_workspace(self.root, path, b"x")
        self.assert_untouched()
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["pkg"])

    def test_missing_parent_is_not_created(self):
        with self.assertRaisesRegex(ToolError, "invalid_path"):
            write_workspace(self.root, "new/dir/x.py", b"x")
        self.assertFalse((self.root / "new").exists())

    def test_planted_symlink_target_and_directory_are_refused(self):
        (self.root / "pkg/link.py").symlink_to(self.victim)
        (self.root / "dirlink").symlink_to(self.outside, target_is_directory=True)
        (self.root / "dangling.py").symlink_to(self.base / "escape.py")
        for path in ("pkg/link.py", "dirlink/victim.py", "dirlink/new.py", "dangling.py"):
            with self.subTest(path=path), self.assertRaisesRegex(ToolError, "invalid_path"):
                write_workspace(self.root, path, b"pwned\n")
        self.assertTrue((self.root / "pkg/link.py").is_symlink())
        self.assert_untouched()

    def test_symlinked_workspace_root_is_refused(self):
        alias = self.base / "alias"
        alias.symlink_to(self.outside, target_is_directory=True)
        with self.assertRaises(OSError):
            write_workspace(alias, "victim.py", b"pwned\n")
        self.assert_untouched()

    def test_planted_hardlink_is_refused(self):
        os.link(self.victim, self.root / "pkg/hard.py")
        with self.assertRaisesRegex(ToolError, "invalid_path"):
            write_workspace(self.root, "pkg/hard.py", b"pwned\n")
        self.assert_untouched()

    def test_special_files_are_refused_without_blocking(self):
        os.mkfifo(self.root / "pkg/fifo.py")
        (self.root / "pkg/dir.py").mkdir()
        for path in ("pkg/fifo.py", "pkg/dir.py"):
            with self.subTest(path=path), self.assertRaisesRegex(ToolError, "invalid_path"):
                write_workspace(self.root, path, b"x")
        with self.assertRaisesRegex(ToolError, "special"):
            walk_tree(self.root)

    def test_size_caps_and_file_mode(self):
        self.assertEqual(write_workspace(self.root, "pkg/max.py", b"a" * MAX_FILE_BYTES), MAX_FILE_BYTES)
        with self.assertRaisesRegex(ToolError, "file_too_large"):
            write_workspace(self.root, "pkg/big.py", b"a" * (MAX_FILE_BYTES + 1))
        self.assertFalse((self.root / "pkg/big.py").exists())
        info = (self.root / "pkg/max.py").lstat()
        self.assertTrue(stat.S_ISREG(info.st_mode))
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o640)
        self.assertEqual(info.st_nlink, 1)
        # No temporary file is left behind, and a replace keeps one regular file.
        write_workspace(self.root, "pkg/max.py", b"short\n")
        self.assertEqual(sorted(p.name for p in (self.root / "pkg").iterdir()), ["max.py"])
        self.assertEqual((self.root / "pkg/max.py").read_bytes(), b"short\n")

    def test_total_write_budget_per_card(self):
        tools = SeatTools("T1", ["c"], self.root, None, writable=True, write_limit=100_000)
        chunk = "x" * 40_000
        tools.use({"tool": "write", "args": {"path": "pkg/a.py", "content": chunk}})
        tools.use({"tool": "write", "args": {"path": "pkg/a.py", "content": chunk}})
        with self.assertRaisesRegex(ToolError, "write_budget_exhausted"):
            tools.use({"tool": "write", "args": {"path": "pkg/b.py", "content": chunk}})
        self.assertFalse((self.root / "pkg/b.py").exists())
        self.assertEqual(tools.bytes_written, 80_000)
        default = SeatTools("T1", ["c"], self.root, None, writable=True)
        self.assertEqual(default.write_limit, 1024 * 1024)

    def test_edit_requires_one_exact_match(self):
        tools = SeatTools("T1", ["c"], self.root, None, writable=True)
        (self.root / "pkg/m.py").write_text("a = 1\nb = 1\n")
        for old, code in (("c = 1", "edit_no_match"), (" = 1", "edit_ambiguous")):
            with self.assertRaisesRegex(ToolError, code):
                tools.use({"tool": "edit", "args": {"path": "pkg/m.py", "old": old, "new": "z"}})
        out = tools.use({"tool": "edit", "args": {"path": "pkg/m.py", "old": "b = 1", "new": "b = 2"}})
        self.assertEqual((self.root / "pkg/m.py").read_text(), "a = 1\nb = 2\n")
        self.assertEqual(out["bytes"], 12)
        (self.root / "pkg/link.py").symlink_to(self.victim)
        with self.assertRaisesRegex(ToolError, "invalid_path"):
            tools.use({"tool": "edit", "args": {"path": "pkg/link.py", "old": "original", "new": "pwned"}})
        with self.assertRaisesRegex(ToolError, "invalid_path"):
            tools.use({"tool": "edit", "args": {"path": "../outside/victim.py", "old": "original", "new": "x"}})
        self.assert_untouched()

    def test_pilot_surface_stays_read_only(self):
        tools = SeatTools("T1", ["c"], self.root, None)
        for action in ({"tool": "write", "args": {"path": "pkg/a.py", "content": "x"}},
                       {"tool": "edit", "args": {"path": "pkg/a.py", "old": "x", "new": "y"}},
                       {"tool": "list", "args": {}}, {"tool": "search", "args": {"pattern": "x"}}):
            with self.assertRaisesRegex(ToolError, "tool_denied"):
                tools.use(action)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["pkg"])

    def test_read_windows_search_and_bundle_digest(self):
        seed(self.root)
        first = read_workspace(self.root, "solvers/bga/bga.py", 1, 4096)
        self.assertEqual(first["start_line"], 1)
        self.assertTrue(first["truncated"])
        self.assertLessEqual(len(first["text"].encode()), 4096)
        second = read_workspace(self.root, "solvers/bga/bga.py", first["next_line"], 4096)
        source = (self.root / "solvers/bga/bga.py").read_text().splitlines(keepends=True)
        self.assertEqual(first["text"] + second["text"], "".join(source[:second["end_line"]]))
        hits = search_workspace(self.root, fake_model.ANCHOR)["hits"]
        self.assertEqual([h["path"] for h in hits], ["solvers/bga/bga.py"])
        # The seat's local digest is the digest of the bundle the daemon will snapshot.
        from lab.daemon.artifacts import snapshot
        from lab.ledger import Ledger
        (self.root / "solvers/.notes").write_text("dot files are not captured")
        ledger = Ledger(self.base / "l0")
        bundle = snapshot(ledger, {"workspace": str(self.root)}, owner_uid=os.getuid())
        self.assertEqual(tree_digest(walk_tree(self.root)), bundle)

    def test_lenient_action_parsing(self):
        action = {"tool": "lab", "args": {"verb": "freeze"}}
        for text in (json.dumps(action), "```json\n" + json.dumps(action) + "\n```",
                     "Sure: " + json.dumps(action) + " done"):
            self.assertEqual(parse_action(text), action)
        self.assertIsNone(parse_action("no action"))


class CodeLoop(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "work"
        seed(self.root)
        self.original = (self.root / "solvers/bga/bga.py").read_bytes()
        self.service = CodeSeat()
        self.seat = SeatTools("T1", CASES, self.root, self.service.rpc, catalog=GEN, writable=True,
                              params={"pop_size": 10, "max_iter": 10, "decoder": "faithful"}, result_wait=1)

    def test_scripted_model_edits_runs_freezes_and_delivers(self):
        records = []
        with fake_gateway(lambda i, obs: fake_model.code_action(obs)) as (gateway, requests):
            self.assertTrue(play(self.seat, gateway, 40, records.append, code=True, max_tokens=6000))
        self.assertEqual(self.service.state, "delivered")
        edited = (self.root / "solvers/bga/bga.py").read_text()
        self.assertNotEqual(edited.encode(), self.original)
        self.assertIn("win = min((i1, i2, i3), key=lambda idx: fitness[idx])", edited)
        self.assertNotIn(fake_model.ANCHOR, edited)
        compile(edited, "bga.py", "exec")
        self.assertFalse((self.base / "outside.py").exists())
        tools = [r.get("verb", r.get("tool")) for r in records if r["event"] == "turn"]
        self.assertEqual(tools, ["task.ack", "input.list", "write", "search", "read", "edit",
                                 "dev.run", "dev.result", "freeze", "task.done"])
        self.assertEqual(records[2]["error"], "invalid_path")
        # Every run and the freeze are keyed by the edited tree, never the base tree.
        tree = tree_digest(walk_tree(self.root))
        self.assertEqual(sorted(self.service.runs), sorted(f"lite-run-{tree[7:23]}-{c}" for c in CASES))
        self.assertEqual(list(self.service.freezes), [f"lite-freeze-{tree[7:23]}"])
        for _, _, req in requests:
            self.assertEqual(req["max_tokens"], 6000)
            self.assertEqual(req["messages"][0]["content"], CODE_INSTRUCTIONS)
        last = json.loads(requests[-1][2]["messages"][-1]["content"])
        self.assertTrue(last["current"]["workspace_modified"])
        self.assertEqual(last["notes"], ["binary -> ternary tournament in BGA selection; verify every dev case, "
                                         "then freeze"])
        self.assertLessEqual(max(len(r[2]["messages"][-1]["content"]) for r in requests), 40_000)

    def test_edit_after_results_requires_new_runs_and_blocks_stale_done(self):
        def lab(verb):
            return {"tool": "lab", "args": {"verb": verb}}
        edit = {"tool": "edit", "args": {"path": "solvers/bga/bga.py", "old": "pop_size: int = 40",
                                         "new": "pop_size: int = 41"}}
        script = [lab("task.ack"), lab("input.list"), lab("dev.run"), lab("dev.result"), edit, lab("freeze"),
                  lab("dev.run"), lab("dev.result"), lab("freeze"),
                  {"tool": "edit", "args": {"path": "solvers/bga/bga.py", "old": "pop_size: int = 41",
                                            "new": "pop_size: int = 42"}},
                  lab("task.done")]
        observations, records = [], []

        def model(i, obs):
            observations.append(obs)
            return script[i]
        with fake_gateway(model) as (gateway, _):
            self.assertFalse(play(self.seat, gateway, len(script), records.append, code=True))
        errors = [(r.get("verb") or r.get("tool"), r.get("error")) for r in records if r.get("error")]
        self.assertEqual(errors, [("freeze", "verify_all_results_first"),
                                  ("task.done", "workspace_changed_since_freeze")])
        self.assertEqual(len(self.service.runs), 4)
        # The comparison history keeps the base objectives next to the edited ones.
        evidence = observations[6]["current"]["evidence"]
        self.assertEqual([row["base"] for row in evidence], [True])
        self.assertFalse(observations[6]["current"]["results"])
        self.assertEqual(self.service.state, "in_progress")

    def test_hurry_guidance_points_at_freeze(self):
        seen = []

        def model(i, obs):
            seen.append(obs)
            return fake_model.code_action(obs)
        with fake_gateway(model) as (gateway, _):
            self.assertTrue(play(self.seat, gateway, 40, lambda r: None, code=True, soft_seconds=0))
        freeze_obs = next(o for o in seen if any(a["args"]["verb"] == "freeze" for a in o["available_actions"]))
        self.assertIn('"freeze"', freeze_obs["guidance"])


if __name__ == "__main__":
    unittest.main()


class ReadWithoutEditNudge(unittest.TestCase):
    """MVP real-1: the model read 19 times and never edited; the loop must nudge it toward one concrete edit."""

    def test_instructions_carry_the_work_plan_and_threshold_is_small(self):
        from lab.agents.lite import agent
        self.assertIn("Work plan", agent.CODE_INSTRUCTIONS)
        self.assertLessEqual(agent.READS_BEFORE_EDIT, 6)
