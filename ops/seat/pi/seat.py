#!/usr/bin/python3 -B
"""seat: the pi seat's D3 helper (docs/design/pi-seat.md section 3). Python 3 standard library only.

It wraps the single-file ``lab`` client (lab/daemon/client.py) with the coordinates of the one card this
seat works on, read from the private card file that the launcher writes into the seat HOME (never into
the workspace). Every write uses a request key that is replayable after a timeout and fresh for a new
operation:

  task.ack / task.start / task.done   pi-ack, pi-start, pi-done (a retry replays the original seq)
  dev.run                             pi-run-<workspace digest>-<case>: the same tree replays the same run
  freeze                              pi-freeze-<workspace digest>-<n>: a new key for every new freeze

Commands print one short JSON object: {"ok": true, ...} or {"ok": false, "error": code, "message": ...}.
Exit status is 0 on success, 1 when the seat or the daemon refuses, and 2 on a client or transport error.
The daemon stays the authority; the checks here only refuse early what it would refuse (or what the
operator's review would reject: freezing code that is not valid on every assigned case).
"""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import time

try:
    from lab.daemon.client import call
except ImportError:  # the seat image mounts the client under /app
    sys.path.insert(0, "/app")
    from lab.daemon.client import call

TERMINAL = ("completed", "failed")
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
MAX_TREE_FILES = 256
MAX_TREE_BYTES = 8 * 1024 * 1024  # the daemon's bundle limit
MAX_DEPTH = 8


class SeatError(Exception):
    def __init__(self, code, message, **extra):
        super().__init__(message)
        self.code, self.message, self.extra = code, message, extra


# ----------------------------------------------------------------------------- workspace
def walk_tree(root):
    """{relative path: bytes} exactly as a daemon snapshot captures it (lab/daemon/artifacts.walk).

    Dot entries and __pycache__ are skipped; links, devices and multi-link files are refused.
    """
    files, total = {}, 0

    def visit(fd, prefix, depth):
        nonlocal total
        with os.scandir(fd) as listing:
            names = sorted(item.name for item in listing)
        for name in names:
            if name.startswith(".") or name == "__pycache__":
                continue
            rel = prefix + name
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                if depth >= MAX_DEPTH:
                    raise SeatError("workspace_too_deep", f"{rel}: directories nest deeper than {MAX_DEPTH}")
                child = os.open(name, DIRECTORY, dir_fd=fd)
                try:
                    visit(child, rel + "/", depth + 1)
                finally:
                    os.close(child)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                if len(files) >= MAX_TREE_FILES:
                    raise SeatError("workspace_too_large", f"more than {MAX_TREE_FILES} files in the workspace")
                fdr = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                with os.fdopen(fdr, "rb") as stream:
                    raw = stream.read(MAX_TREE_BYTES + 1)
                total += len(raw)
                if total > MAX_TREE_BYTES:
                    raise SeatError("workspace_too_large", "workspace exceeds the 8 MiB bundle limit")
                files[rel] = raw
            else:
                raise SeatError("workspace_has_special_file",
                                f"{rel} is a link, device or hard-linked file; the daemon refuses to snapshot it")

    fd = os.open(root, DIRECTORY)
    try:
        visit(fd, "", 0)
    finally:
        os.close(fd)
    return files


def tree_digest(files):
    """The lab/runner-bundle@1 digest of this file map (sorted compact JSON equals JCS for these names)."""
    manifest = {"files": {k: "sha256:" + hashlib.sha256(v).hexdigest() for k, v in files.items()},
                "schema": "lab/runner-bundle@1"}
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def short(digest):
    return digest[7:23] if digest and digest.startswith("sha256:") else digest


# ----------------------------------------------------------------------------- state
class State:
    """Private per-session record of runs and results per workspace version (in the seat HOME)."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock_path = self.path.with_name(self.path.name + ".lock")

    def load(self):
        try:
            data = json.loads(self.path.read_bytes())
        except FileNotFoundError:
            data = {}
        data.setdefault("runs", {})
        data.setdefault("results", {})
        data.setdefault("freezes", 0)
        return data

    @contextlib.contextmanager
    def update(self):
        fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            deadline = time.monotonic() + 30
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise SeatError("busy", "another seat command holds the state lock; retry") from None
                    time.sleep(.1)
            data = self.load()
            yield data
            tmp = self.path.with_name("." + self.path.name + ".tmp")
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "w") as out:
                json.dump(data, out, separators=(",", ":"))
            os.replace(tmp, self.path)
        finally:
            os.close(fd)


# ----------------------------------------------------------------------------- seat
class Seat:
    def __init__(self, card, rpc, root, state, clock=time.time, sleep=time.sleep):
        for key in ("task_id", "cases", "catalog", "entry", "params", "cpu_seconds", "wall_seconds"):
            if key not in card:
                raise SeatError("bad_card_file", f"card file lacks {key}")
        self.card, self.rpc, self.root, self.state = card, rpc, Path(root), state
        self.cases = list(card["cases"])
        self.clock, self.sleep = clock, sleep
        self.coords = None

    # -- service
    def request(self, verb, **params):
        response = self.rpc(verb, params)
        if response.get("ok") is not True:
            code = response.get("error") or "daemon_error"
            message = str(response.get("message") or "")[:300]
            raise SeatError(code, f"daemon refused {verb}: {message}" if message else f"daemon refused {verb}")
        return response["result"]

    def show(self):
        head = self.request("task.show", task_id=self.card["task_id"])
        card = head["card"]
        coords = {k: card[k] for k in ("task_id", "revision", "attempt")}
        if coords["task_id"] != self.card["task_id"]:
            raise SeatError("segment_changed", "the daemon returned another card")
        self.coords = coords
        return head

    def transition(self, verb, head, key):
        """A retry carries the original sequence as well as the request key (PROTOCOL.md)."""
        for event in head.get("events", []):
            caller = head.get("caller_keys", {}).get(str(event["seq"]))
            if (caller == key and event["revision"] == self.coords["revision"]
                    and event["attempt"] == self.coords["attempt"]):
                return self.request(verb, **self.coords, expected_seq=event["seq"] - 1, request_key=key)
        return self.request(verb, **self.coords, expected_seq=head["seq"], request_key=key)

    def started(self):
        """Claim and start the card if needed; return the fresh head."""
        head = self.show()
        if head["state"] == "issued":
            self.transition("task.ack", head, "pi-ack")
            head = self.show()
        if head["state"] == "acknowledged":
            self.transition("task.start", head, "pi-start")
            head = self.show()
        if head["state"] == "blocked":
            raise SeatError("blocked", "the card is blocked; nothing can run until the operator unblocks it")
        if head["state"] not in ("in_progress",):
            raise SeatError("not_workable", f"the card is {head['state']}; no new work is accepted")
        return head

    def instances(self):
        data = self.state.load()
        if data.get("instances") and set(data["instances"]) == set(self.cases):
            return data["instances"]
        found = self.request("input.list", **self.coords)["catalogs"]
        names = {}
        for cat in found:
            if cat["catalog"] == self.card["catalog"]:
                names = {row["name"]: row["instance"] for row in cat["instances"] if row["name"] in self.cases}
        missing = [c for c in self.cases if c not in names]
        if missing:
            raise SeatError("missing_assigned_cases", "the card's catalog lacks " + ", ".join(missing))
        with self.state.update() as data:
            data["instances"] = names
        return names

    # -- workspace
    def tree(self):
        try:
            digest = tree_digest(walk_tree(self.root))
        except OSError as exc:
            raise SeatError("workspace_unreadable", f"workspace walk failed: {type(exc).__name__}") from None
        with self.state.update() as data:
            data.setdefault("base_tree", digest)
        return digest

    def base_tree(self):
        return self.state.load().get("base_tree")

    # -- results
    def seconds_left(self):
        start = self.card.get("session_start_ms")
        if not start:
            return None
        return {"deliver_in_s": int(start / 1000 + self.card.get("deliver_by_s", 600) - self.clock()),
                "killed_in_s": int(start / 1000 + self.card.get("cap_s", 780) - self.clock())}

    def _collect(self, tree, cases, wait_s):
        data = self.state.load()
        runs = data["runs"].get(tree, {})
        known = dict(data["results"].get(tree, {}))
        until = self.clock() + wait_s
        while True:
            for case in cases:
                if known.get(case, {}).get("status") in TERMINAL:
                    continue
                res = self.request("dev.result", **self.coords, dev_run_id=runs[case])
                known[case] = {k: res.get(k) for k in ("status", "verdict", "objective")}
            pending = [c for c in cases if known[c]["status"] not in TERMINAL]
            if not pending or self.clock() >= until:
                break
            self.sleep(min(2.0, max(.1, until - self.clock())))
        with self.state.update() as data:
            data["results"].setdefault(tree, {}).update({c: known[c] for c in cases})
        return {c: known[c] for c in cases}

    def _base(self):
        """Results of the unmodified workspace (the launcher's base run), refreshed while still running."""
        data = self.state.load()
        tree = data.get("base_tree")
        runs = data["runs"].get(tree, {})
        known = data["results"].get(tree, {})
        if runs and self.coords and any(known.get(c, {}).get("status") not in TERMINAL for c in runs):
            return self._collect(tree, sorted(runs), 0)
        return known

    def _compare(self, results, tree):
        base = results if tree == self.base_tree() else self._base()
        out = {}
        for case in self.cases:
            row = dict(results.get(case) or {"status": "not_run"})
            b = base.get(case, {})
            if b.get("verdict") == "valid":
                row["base"] = b["objective"]
                if row.get("verdict") == "valid" and isinstance(row.get("objective"), (int, float)):
                    row["delta"] = row["objective"] - b["objective"]
            out[case] = row
        return out

    # -- commands
    def cmd_status(self):
        head = self.show()
        data = self.state.load()
        tree = self.tree()
        versions = []
        for digest, results in list(data["results"].items())[-6:]:
            versions.append({"workspace": short(digest), "base": digest == data.get("base_tree"),
                             "current": digest == tree,
                             "objectives": {c: (r.get("objective") if r.get("verdict") == "valid" else r.get("verdict")
                                                or r.get("status")) for c, r in results.items()}})
        frozen = data.get("frozen") or {}
        runs = head.get("budget_usage", {}).get("dev_runs", {})
        out = {"ok": True, "state": head["state"], "seq": head["seq"], "workspace": short(tree),
               "modified": tree != data.get("base_tree"), "frozen_current": frozen.get("tree") == tree,
               "dev_runs_left": runs.get("remaining"), "results": versions, **(self.seconds_left() or {})}
        out["next"] = self._next(head["state"], tree, data)
        return out

    def _next(self, state, tree, data):
        if state == "delivered":
            return "nothing: the card is delivered"
        if state not in ("issued", "acknowledged", "in_progress"):
            return "nothing: the card is " + state
        frozen = data.get("frozen") or {}
        if frozen.get("tree") == tree:
            return "seat done"
        results = data["results"].get(tree, {})
        if tree == data.get("base_tree") and not any(t != tree for t in data["results"]):
            return "edit solvers/bga/*.py (one small change), then seat run --all"
        if not data["runs"].get(tree):
            return "seat run --all"
        if any(results.get(c, {}).get("status") not in TERMINAL for c in self.cases):
            return "seat result --wait"
        if all(results[c].get("verdict") == "valid" for c in self.cases):
            return "seat freeze (or edit again and re-run if it is worse than base)"
        return "fix or revert the edit (an invalid case blocks freeze), then seat run --all"

    def cmd_init(self):
        """Launcher only: record the unmodified workspace as the base version before the model starts."""
        return {"ok": True, "workspace": short(self.tree()), "base": short(self.base_tree())}

    def cmd_cases(self):
        self.show()
        names = self.instances()
        base = self._base()
        return {"ok": True, "catalog": short(self.card["catalog"]),
                "cases": [{"name": c, "instance": short(names[c]),
                           "base": base.get(c, {}).get("objective") if base.get(c, {}).get("verdict") == "valid"
                           else base.get(c, {}).get("status", "not_run")} for c in self.cases],
                "entry": self.card["entry"], "params": self.card["params"]}

    def cmd_run(self, case=None):
        if case is not None and case not in self.cases:
            raise SeatError("unknown_case", f"{case} is not assigned; cases: " + ", ".join(self.cases))
        self.started()
        names = self.instances()
        tree = self.tree()
        data = self.state.load()
        runs = data["runs"].get(tree, {})
        todo = [c for c in ([case] if case else self.cases) if c not in runs]
        if not todo:
            raise SeatError("already_ran", "this workspace version already ran on "
                            + ("that case" if case else "every case") + "; use seat result --wait, or edit first")
        started = {}
        for c in todo:
            receipt = self.request("dev.run", **self.coords, request_key=f"pi-run-{short(tree)}-{c}",
                                   instance=names[c], catalog=self.card["catalog"], entry=self.card["entry"],
                                   seed=self.card.get("seed", 1), params=self.card["params"],
                                   cpu_seconds=self.card["cpu_seconds"], wall_seconds=self.card["wall_seconds"])
            started[c] = receipt["dev_run_id"]
            with self.state.update() as data:
                data["runs"].setdefault(tree, {})[c] = receipt["dev_run_id"]
        return {"ok": True, "workspace": short(tree), "started": sorted(started),
                "already_running": sorted(set(runs) & set([case] if case else self.cases)),
                "next": "seat result --wait"}

    def cmd_result(self, wait=False):
        self.show()
        tree = self.tree()
        runs = self.state.load()["runs"].get(tree, {})
        if not runs:
            raise SeatError("run_first", "no dev.run of the current workspace version yet; run seat run --all")
        wait_s = 0
        if wait:
            left = self.seconds_left()
            wait_s = self.card.get("result_wait_s", 240)
            if left:
                wait_s = max(1, min(wait_s, left["killed_in_s"] - 20))
        results = self._collect(tree, sorted(runs), wait_s)
        rows = self._compare(results, tree)
        valid = all(rows[c].get("verdict") == "valid" for c in self.cases)
        pending = [c for c in self.cases if rows[c]["status"] not in TERMINAL and rows[c]["status"] != "not_run"]
        out = {"ok": True, "workspace": short(tree), "results": rows, "all_valid": valid}
        if pending:
            out["next"] = "seat result --wait (still running: " + ", ".join(pending) + ")"
        elif valid:
            out["next"] = "seat freeze, then seat done (or edit again if worse than base)"
        elif any(rows[c]["status"] == "not_run" for c in self.cases):
            out["next"] = "seat run --all"
        else:
            out["next"] = "invalid or failed cases block freeze: fix or revert the edit, then seat run --all"
        return out

    def cmd_freeze(self):
        self.started()
        tree = self.tree()
        data = self.state.load()
        runs = data["runs"].get(tree, {})
        missing = [c for c in self.cases if c not in runs]
        if missing:
            raise SeatError("verify_first", "the current workspace version has not run on "
                            + ", ".join(missing) + "; run seat run --all and seat result --wait first")
        results = self._collect(tree, self.cases, 0)
        pending = [c for c in self.cases if results[c]["status"] not in TERMINAL]
        if pending:
            raise SeatError("results_pending", "still running: " + ", ".join(pending) + "; run seat result --wait")
        bad = [c for c in self.cases if results[c]["verdict"] != "valid"]
        if bad:
            raise SeatError("invalid_cases", "not valid on " + ", ".join(
                f"{c} ({results[c]['verdict'] or results[c]['status']})" for c in bad)
                + "; an invalid case blocks freeze: fix or revert, then re-run")
        pending_key = data.get("freeze_pending")
        if pending_key and pending_key["tree"] == tree:
            key = pending_key["key"]  # a timed-out freeze is retried with its original key
        else:
            key = f"pi-freeze-{short(tree)}-{data['freezes'] + 1}"
            with self.state.update() as data:
                data["freezes"] += 1
                data["freeze_pending"] = {"tree": tree, "key": key}
        receipt = self.request("freeze", **self.coords, request_key=key)
        with self.state.update() as data:
            data["frozen"] = {"tree": tree, "receipt": receipt.get("receipt"), "artifact": receipt.get("artifact")}
            data.pop("freeze_pending", None)
        return {"ok": True, "workspace": short(tree), "receipt": short(receipt.get("receipt")),
                "artifact": short(receipt.get("artifact")), "next": "seat done"}

    def cmd_done(self):
        head = self.show()
        if head["state"] == "delivered":
            return {"ok": True, "state": "delivered", "seq": head["seq"], "already": True}
        frozen = self.state.load().get("frozen")
        if not frozen:
            raise SeatError("freeze_first", "nothing is frozen yet; seat freeze first")
        tree = self.tree()
        if frozen["tree"] != tree:
            raise SeatError("workspace_changed_since_freeze",
                            "the workspace changed after seat freeze; freeze the current version (after a valid run) "
                            "or restore the frozen one")
        if head["state"] != "in_progress":
            raise SeatError("not_workable", f"the card is {head['state']}")
        self.transition("task.done", head, "pi-done")
        head = self.show()
        return {"ok": head["state"] == "delivered", "state": head["state"], "seq": head["seq"],
                "receipt": short(frozen["receipt"])}


def from_env():
    card_path = Path(os.environ.get("SEAT_CARD") or Path(os.environ.get("HOME", "/home/seat")) / ".seat/card.json")
    card = json.loads(card_path.read_bytes())
    seat_id, generation = os.environ["LAB_SEAT_ID"], int(os.environ["LAB_SEAT_GENERATION"])
    endpoint = os.environ["LAB_SEAT_SOCKET"]
    token_file = os.environ["LAB_SEAT_TOKEN_FILE"]

    def rpc(verb, params):
        token = Path(token_file).read_text().strip()
        return call(endpoint, token, verb, seat_id=seat_id, generation=generation, **params)

    root = os.environ.get("SEAT_WORKSPACE", "/work")
    return Seat(card, rpc, root, State(card_path.with_name("state.json")))


def main(argv=None, make=from_env, out=sys.stdout):
    p = argparse.ArgumentParser(prog="seat", description="D3 helper for this seat's single code card.")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="card state, time left, workspace version, results per version, next step")
    sub.add_parser("cases", help="assigned dev cases with base objectives")
    run = sub.add_parser("run", help="dev.run the CURRENT workspace")
    which = run.add_mutually_exclusive_group(required=True)
    which.add_argument("--all", action="store_true", help="every assigned case")
    which.add_argument("--case", help="one assigned case")
    res = sub.add_parser("result", help="results of the current workspace version, compared with base")
    res.add_argument("--wait", action="store_true", help="wait until every run of this version finished")
    sub.add_parser("freeze", help="freeze the current workspace (every case must be valid on it)")
    sub.add_parser("done", help="deliver the frozen workspace (task.done)")
    sub.add_parser("init", help=argparse.SUPPRESS)
    args = p.parse_args(argv)
    seat = None
    try:
        seat = make()
        if args.command == "run":
            answer = seat.cmd_run(None if args.all else args.case)
        elif args.command == "result":
            answer = seat.cmd_result(args.wait)
        else:
            answer = getattr(seat, "cmd_" + args.command)()
        code = 0 if answer.get("ok") else 1
    except SeatError as exc:
        answer, code = {"ok": False, "error": exc.code, "message": exc.message, **exc.extra}, 1
    except (OSError, ValueError, KeyError) as exc:
        answer, code = {"ok": False, "error": "client_error",
                        "message": f"{type(exc).__name__}: {str(exc)[:200]}; retry the same command"}, 2
    left = seat.seconds_left() if seat is not None else None
    if left and args.command != "init":
        answer.setdefault("deliver_in_s", left["deliver_in_s"])
        if left["deliver_in_s"] < 150 and answer.get("state") != "delivered":
            answer["hurry"] = ("Time is almost up: freeze a version that is valid on every case now "
                               "(seat freeze, then seat done); an undelivered card counts for nothing.")
    out.write(json.dumps(answer, ensure_ascii=False, separators=(",", ":")) + "\n")
    out.flush()
    return code


if __name__ == "__main__":
    sys.exit(main())
