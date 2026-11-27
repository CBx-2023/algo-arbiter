"""Small, capability-bounded tools for a D3 algorithm seat.

Two surfaces share one state machine:
- the M1-10a pilot (read-only workspace, per-case actions), and
- the MVP code-improvement card (``writable=True``): the seat may list, search,
  read, write and edit files inside its own workspace, dev.run the edited tree,
  read the results and freeze a tree whose every assigned case is valid.

Every filesystem access walks from the workspace root with O_NOFOLLOW at each
level, accepts only regular single-link files and never follows a link.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import selectors
import stat
import subprocess
import time

from lab.daemon.client import call

TINY = "sha256:ca749306e6e4a59c689222bcd79a66086b88d35e0df767c0028b54c0a9009aea"
BGA_ENTRY = ["python3", "-B", "-m", "solvers.bga", "--mode", "oneshot"]
PILOT_PARAMS = {"decoder": "faithful", "pop_size": 12, "max_iter": 8}
OUTPUT_BYTES = 2048
READ_BYTES = 12 * 1024            # one code-mode read window
MAX_FILE_BYTES = 64 * 1024        # largest file the seat may write (and edit)
MAX_WRITE_TOTAL = 1024 * 1024     # bytes the seat may write per card (per agent process)
MAX_TREE_FILES = 256
MAX_TREE_BYTES = 8 * 1024 * 1024  # matches the daemon's bundle limit
MAX_SEARCH_HITS = 40
LAB_VERBS = ("task.show", "task.ack", "task.start", "input.list", "dev.run",
             "dev.result", "freeze", "task.done")
# One path component that a Runner bundle accepts: no dot files, no separators.
COMPONENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}\Z")
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
SKIP = ("__pycache__",)


class ToolError(ValueError):
    """Message is an adapter-defined error code suitable for metadata tracing."""


def fields(obj, required, optional=()):
    if not isinstance(obj, dict) or not set(required) <= set(obj) <= set(required) | set(optional):
        raise ToolError("invalid_arguments")


def split_path(path, *, strict=False):
    """Workspace-relative path components. ``strict`` is the rule for writes."""
    if not isinstance(path, str) or not path or len(path) > 512:
        raise ToolError("invalid_path")
    parts = path.split("/")
    if any(not p or p.startswith(".") or "\x00" in p for p in parts):
        raise ToolError("invalid_path")
    if strict and (len(parts) > 8 or any(not COMPONENT.fullmatch(p) or p in SKIP for p in parts)):
        raise ToolError("invalid_path")
    return parts


def _open_parent(root, parts):
    """Return a directory fd for parts[:-1], never following a link at any level."""
    fd = os.open(root, DIRECTORY)
    try:
        for part in parts[:-1]:
            try:
                child = os.open(part, DIRECTORY, dir_fd=fd)
            except OSError as exc:
                raise ToolError("invalid_path") from exc
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def _read_regular(parent, name, limit):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
    except FileNotFoundError as exc:
        raise ToolError("not_found") from exc
    except OSError as exc:
        raise ToolError("invalid_path") from exc
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ToolError("invalid_path")
        return file.read(limit + 1)


def read_workspace(root, path, start_line=None, limit=OUTPUT_BYTES):
    """Read one regular workspace file. With ``start_line`` return a line window."""
    parts = split_path(path)
    fd = os.open(root, DIRECTORY)
    try:
        for part in parts[:-1]:
            child = os.open(part, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        if start_line is None:
            with os.fdopen(os.open(parts[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd), "rb") as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ToolError("invalid_path")
                raw = file.read(limit + 1)
            return {"text": raw[:limit].decode("utf-8", "replace"), "truncated": len(raw) > limit}
        raw = _read_regular(fd, parts[-1], MAX_TREE_BYTES)
    finally:
        os.close(fd)
    if type(start_line) is not int or start_line < 1:
        raise ToolError("invalid_arguments")
    lines = raw.decode("utf-8", "replace").splitlines(keepends=True)
    out, size, line = [], 0, start_line
    while line <= len(lines):
        text = lines[line - 1]
        if out and size + len(text.encode()) > limit:
            break
        out.append(text if len(text.encode()) <= limit else text[:limit])
        size += len(out[-1].encode())
        line += 1
    return {"path": path, "text": "".join(out), "start_line": start_line, "end_line": line - 1,
            "total_lines": len(lines), "next_line": line if line <= len(lines) else None,
            "truncated": line <= len(lines)}


def walk_tree(root):
    """{relative path: bytes} for the files a daemon snapshot would capture.

    Mirrors lab/daemon/artifacts.walk: dot entries and __pycache__ are skipped;
    links, devices and multi-link files are refused instead of being followed.
    """
    files, total = {}, 0

    def visit(fd, prefix, depth):
        nonlocal total
        with os.scandir(fd) as listing:
            names = sorted(item.name for item in listing)
        for name in names:
            if name.startswith(".") or name in SKIP:
                continue
            rel = prefix + name
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                if depth >= 8:
                    raise ToolError("workspace_too_deep")
                child = os.open(name, DIRECTORY, dir_fd=fd)
                try:
                    visit(child, rel + "/", depth + 1)
                finally:
                    os.close(child)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                if len(files) >= MAX_TREE_FILES:
                    raise ToolError("workspace_too_large")
                raw = _read_regular(fd, name, MAX_TREE_BYTES)
                total += len(raw)
                if total > MAX_TREE_BYTES:
                    raise ToolError("workspace_too_large")
                files[rel] = raw
            else:
                raise ToolError("workspace_has_special_file")

    fd = os.open(root, DIRECTORY)
    try:
        visit(fd, "", 0)
    finally:
        os.close(fd)
    return files


def tree_digest(files):
    """The lab/runner-bundle@1 digest of this file map (JCS of ASCII names equals sorted compact JSON)."""
    manifest = {"files": {k: "sha256:" + hashlib.sha256(v).hexdigest() for k, v in files.items()},
                "schema": "lab/runner-bundle@1"}
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def list_workspace(root):
    return {"files": [{"path": k, "bytes": len(v)} for k, v in walk_tree(root).items()]}


def search_workspace(root, pattern):
    if not isinstance(pattern, str) or not 1 <= len(pattern) <= 200 or "\n" in pattern:
        raise ToolError("invalid_arguments")
    hits = []
    for path, raw in walk_tree(root).items():
        for number, line in enumerate(raw.decode("utf-8", "replace").splitlines(), 1):
            if pattern in line:
                hits.append({"path": path, "line": number, "text": line[:200]})
                if len(hits) >= MAX_SEARCH_HITS:
                    return {"hits": hits, "truncated": True}
    return {"hits": hits, "truncated": False}


def write_workspace(root, path, data):
    """Atomically replace or create one regular file inside the workspace.

    Every parent is opened with O_NOFOLLOW|O_DIRECTORY from the root and must
    already exist. An existing target must be a regular single-link file. The
    new content is written to a private dot-named temporary in the same
    directory (never captured by a snapshot) and renamed over the target, so a
    concurrently planted link is replaced, not followed.
    """
    parts = split_path(path, strict=True)
    if not isinstance(data, bytes) or len(data) > MAX_FILE_BYTES:
        raise ToolError("file_too_large")
    fd = _open_parent(root, parts)
    tmp = None
    try:
        name = parts[-1]
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            info = None
        if info is not None and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise ToolError("invalid_path")
        tmp = ".lite-write-" + secrets.token_hex(8)
        out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            os.fchmod(out, 0o640)  # the daemon reads through the seat's dedicated group
            view = memoryview(data)
            while view:
                view = view[os.write(out, view):]
            os.fsync(out)
        finally:
            os.close(out)
        os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
        tmp = None
        after = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if not stat.S_ISREG(after.st_mode) or after.st_nlink != 1 or after.st_size != len(data):
            raise ToolError("workspace_changed")
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp, dir_fd=fd)
            except OSError:
                pass
        os.close(fd)
    return len(data)


def work_command(root, argv):
    if argv not in (["pwd"], ["ls"]):
        raise ToolError("command_denied")
    # Neither command takes model-supplied arguments or starts descendants.
    with subprocess.Popen(["/bin/" + argv[0]], cwd=root, env={"LC_ALL": "C"}, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        deadline = time.monotonic() + 2
        try:
            raw = bytearray()
            with selectors.DefaultSelector() as sel:
                sel.register(proc.stdout, selectors.EVENT_READ)
                while len(raw) <= OUTPUT_BYTES:
                    if not sel.select(max(0, deadline - time.monotonic())):
                        raise ToolError("command_timeout")
                    chunk = os.read(proc.stdout.fileno(), OUTPUT_BYTES + 1 - len(raw))
                    if not chunk:
                        break
                    raw.extend(chunk)
        finally:
            if proc.poll() is None and (len(raw) > OUTPUT_BYTES or time.monotonic() >= deadline):
                proc.kill()
            try:
                proc.wait(timeout=max(.01, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                proc.kill()
                raise ToolError("command_timeout")
    return {"text": bytes(raw[:OUTPUT_BYTES]).decode("utf-8", "replace"), "truncated": len(raw) > OUTPUT_BYTES}


class SeatTools:
    def __init__(self, task_id, cases, root, rpc, *, catalog=TINY, params=None, cpu_seconds=5,
                 wall_seconds=5, writable=False, result_wait=8, write_limit=MAX_WRITE_TOTAL):
        self.task_id, self.cases, self.root, self.rpc = task_id, tuple(cases), root, rpc
        self.catalog_digest = catalog
        self.run_params = dict(PILOT_PARAMS if params is None else params)
        self.cpu_seconds, self.wall_seconds = cpu_seconds, wall_seconds
        self.writable, self.result_wait, self.write_limit = writable, result_wait, write_limit
        self.coords = {}
        self.catalog = None
        self.instances = {}
        # Runs and results are per workspace tree: an edit invalidates earlier evidence.
        self.tree_runs, self.tree_results = {}, {}
        self.frozen = None
        self.frozen_tree = None
        self.delivered = False
        self.state = None
        self.seq = None
        self.allowed = None
        self.bytes_written = 0
        self.writes = 0
        self.base_tree = None
        self._tree = None

    @classmethod
    def from_env(cls, task_id, cases, **options):
        seat, gen = os.environ["LAB_SEAT_ID"], int(os.environ["LAB_SEAT_GENERATION"])
        token = Path(os.environ["LAB_SEAT_TOKEN_FILE"]).read_text().strip()
        endpoint = os.environ["LAB_SEAT_SOCKET"]
        return cls(task_id, cases, Path("/work"),
                   lambda verb, params: call(endpoint, token, verb, seat_id=seat, generation=gen,
                                             include_context=True, **params), **options)

    # ------------------------------------------------------------- workspace
    def tree(self, refresh=False):
        if refresh or self._tree is None:
            try:
                self._tree = tree_digest(walk_tree(self.root))
            except ToolError as exc:
                # Reported in the observation; dev.run and freeze refuse it below.
                self._tree = "invalid:" + str(exc)
            except (OSError, UnicodeError):
                self._tree = "invalid:workspace_unreadable"
            if self.base_tree is None:
                self.base_tree = self._tree
        return self._tree

    def snapshot_tree(self):
        tree = self.tree(refresh=True)
        if tree.startswith("invalid:"):
            raise ToolError(tree[len("invalid:"):])
        return tree

    @property
    def runs(self):
        return self.tree_runs.setdefault(self.tree(), {})

    @property
    def results(self):
        return self.tree_results.setdefault(self.tree(), {})

    def _write(self, path, data):
        if len(data) > MAX_FILE_BYTES:
            raise ToolError("file_too_large")
        if self.bytes_written + len(data) > self.write_limit:
            raise ToolError("write_budget_exhausted")
        written = write_workspace(self.root, path, data)
        self.bytes_written += written
        self.writes += 1
        self.tree(refresh=True)
        return {"path": path, "bytes": written, "workspace": self.tree()[:19],
                "write_budget_left": self.write_limit - self.bytes_written}

    def edit(self, path, old, new):
        if not isinstance(old, str) or not isinstance(new, str) or not old or old == new:
            raise ToolError("invalid_arguments")
        parts = split_path(path, strict=True)
        fd = _open_parent(self.root, parts)
        try:
            raw = _read_regular(fd, parts[-1], MAX_FILE_BYTES)
        finally:
            os.close(fd)
        if len(raw) > MAX_FILE_BYTES:
            raise ToolError("file_too_large")
        text = raw.decode("utf-8")
        count = text.count(old)
        if count != 1:
            raise ToolError("edit_no_match" if count == 0 else "edit_ambiguous")
        return self._write(path, text.replace(old, new, 1).encode("utf-8"))

    # ------------------------------------------------------------- service
    def request(self, verb, **params):
        response = self.rpc(verb, params)
        if response.get("ok") is not True:
            code = response.get("error")
            allowed = {"denied", "expired", "unauthorized", "stale", "conflict", "closed", "runs_pending",
                       "budget_exhausted", "dev_budget_exhausted", "budget_reserved", "invalid_request", "invalid_transition",
                       "workspace_changed", "workspace_unreadable", "invalid_entry", "invalid_path", "bundle_limit"}
            raise ToolError(code if code in allowed else "daemon_error")
        context = response.get("context")
        if context is not None:
            current = context["current"]
            if current["task_id"] != self.task_id or (self.coords and any(
                    current[k] != value for k, value in self.coords.items())):
                raise ToolError("segment_changed")
            self.state, self.seq = current["state"], current["seq"]
            self.allowed = set(context["available_actions"])
        return response["result"]

    def show(self, *, turn_boundary=False):
        params = {"view": "turn_boundary"} if turn_boundary else {}
        head = self.request("task.show", task_id=self.task_id, **params)
        card = head["card"]
        coords = {k: card[k] for k in ("task_id", "revision", "attempt")}
        if coords["task_id"] != self.task_id or (self.coords and self.coords != coords):
            raise ToolError("segment_changed")
        self.coords = coords
        self.state, self.seq = head["state"], head["seq"]
        return head

    def status(self):
        self.tree(refresh=True)
        current = dict(**self.coords, state=self.state, seq=self.seq, cases=list(self.cases),
                       discovered=list(self.instances), runs=self.runs.copy(), results=self.results.copy(),
                       frozen=bool(self.frozen) and self.frozen_tree == self.tree())
        if self.writable:
            tree = self.tree()
            current.update(workspace=tree[:19], workspace_modified=tree != self.base_tree, writes=self.writes,
                           write_budget_left=self.write_limit - self.bytes_written,
                           evidence=self.evidence())
        return current

    def evidence(self):
        """Objectives per earlier workspace version, newest last, so edits can be compared."""
        rows = []
        for tree, results in self.tree_results.items():
            if results:
                rows.append({"workspace": tree[:19], "base": tree == self.base_tree, "current": tree == self.tree(),
                             "results": {c: {k: r.get(k) for k in ("status", "verdict", "objective")}
                                         for c, r in results.items()}})
        return rows[-6:]

    def completed_steps(self):
        steps = []
        if self.state in ("acknowledged", "in_progress", "delivered"):
            steps.append("task.ack")
        if self.state in ("in_progress", "delivered"):
            steps.append("task.start (explicit or implicit)")
        if len(self.instances) == len(self.cases):
            steps.append("input.list")
        for case in self.cases:
            if case in self.runs:
                steps.append("dev.run " + case)
            if self.results.get(case, {}).get("verdict") == "valid":
                steps.append("dev.result valid " + case)
        if self.frozen and self.frozen_tree == self.tree():
            steps.append("freeze")
        return steps

    def available_actions(self):
        """List phase-specific choices within any authoritative D3 verb projection."""
        choices = self._progress_actions()
        return [a for a in choices if self.allowed is None or a["args"]["verb"] in self.allowed]

    def _progress_actions(self):
        def action(verb, case=None):
            args = {"verb": verb}
            if case is not None:
                args["case"] = case
            return {"tool": "lab", "args": args}

        if self.state == "issued":
            return [action("task.ack")]
        if self.state not in ("acknowledged", "in_progress"):
            return []
        if not self.instances:
            choices = [action("input.list")]
            if self.state == "acknowledged":
                choices.append(action("task.start"))
            return choices
        if self.frozen and self.frozen_tree == self.tree():
            return [action("task.done")]
        unrun = [c for c in self.cases if c not in self.runs]
        pending = [c for c in self.cases if c in self.runs
                   and self.results.get(c, {}).get("status") not in ("completed", "failed")]
        if self.writable:
            # One action admits (or collects) every assigned case on the current tree.
            choices = ([action("dev.run")] if unrun else []) + ([action("dev.result")] if pending else [])
        else:
            choices = [action("dev.run" if c in unrun else "dev.result", c)
                       for c in self.cases if c in unrun or c in pending]
        if all(self.results.get(c, {}).get("verdict") == "valid" for c in self.cases):
            choices.append(action("freeze"))
        return choices

    def transition(self, verb, head, key):
        # Retries must carry the original sequence as well as the request key.
        for event in head.get("events", []):
            caller_key = (head["caller_keys"].get(str(event["seq"])) if "caller_keys" in head
                          else event["request_key"])
            if (caller_key == key and event["revision"] == self.coords["revision"]
                    and event["attempt"] == self.coords["attempt"]):
                return self.request(verb, **self.coords, expected_seq=event["seq"] - 1, request_key=key)
        return self.request(verb, **self.coords, expected_seq=head["seq"], request_key=key)

    def _run(self, case):
        # The key binds the content of the tree: replaying it after a crash returns
        # the same admission, and an edited tree always gets a new run.
        key = f"lite-run-{self.tree()[7:23]}-{case}"
        receipt = self.request("dev.run", **self.coords, request_key=key, instance=self.instances[case],
                               catalog=self.catalog, entry=BGA_ENTRY, seed=1, params=self.run_params,
                               cpu_seconds=self.cpu_seconds, wall_seconds=self.wall_seconds)
        self.runs[case] = receipt["dev_run_id"]
        return receipt

    def _collect(self, cases):
        until = time.monotonic() + self.result_wait
        out = {}
        while True:
            for case in cases:
                if out.get(case, {}).get("status") in ("completed", "failed"):
                    continue
                res = self.request("dev.result", **self.coords, dev_run_id=self.runs[case])
                out[case] = {k: res.get(k) for k in ("status", "verdict", "objective", "selected_seq")}
            if all(out[c]["status"] not in ("queued", "running") for c in cases) or time.monotonic() >= until:
                break
            time.sleep(.2)
        self.results.update(out)
        return out

    def use(self, action):
        fields(action, ("tool", "args"))
        tool, args = action["tool"], action["args"]
        if tool == "command":
            fields(args, ("argv",))
            return work_command(self.root, args["argv"])
        if tool == "read":
            if not self.writable:
                fields(args, ("path",))
                return read_workspace(self.root, args["path"])
            fields(args, ("path",), ("start_line",))
            return read_workspace(self.root, args["path"], args.get("start_line", 1), READ_BYTES)
        if tool in ("list", "search", "write", "edit"):
            if not self.writable:
                raise ToolError("tool_denied")
            if tool == "list":
                fields(args, ())
                return list_workspace(self.root)
            if tool == "search":
                fields(args, ("pattern",))
                return search_workspace(self.root, args["pattern"])
            if tool == "write":
                fields(args, ("path", "content"))
                if not isinstance(args["content"], str):
                    raise ToolError("invalid_arguments")
                return self._write(args["path"], args["content"].encode("utf-8"))
            fields(args, ("path", "old", "new"))
            return self.edit(args["path"], args["old"], args["new"])
        if tool != "lab" or not isinstance(args, dict) or args.get("verb") not in LAB_VERBS:
            raise ToolError("tool_denied")
        verb = args["verb"]
        batch = self.writable and verb in ("dev.run", "dev.result") and "case" not in args
        fields(args, ("verb", "case") if verb in ("dev.run", "dev.result") and not batch else ("verb",))
        head = self.show()
        if verb == "task.show":
            return {"state": self.state, "seq": head["seq"]}
        case = args.get("case")
        if verb in ("dev.run", "dev.result") and not batch and case not in self.cases:
            raise ToolError("unknown_case")
        if verb in ("task.ack", "task.start"):
            receipt = self.transition(verb, head, "lite-" + verb)
            self.show()
            return receipt
        if verb == "input.list":
            found = self.request(verb, **self.coords)["catalogs"]
            for cat in found:
                if cat["catalog"] == self.catalog_digest:
                    self.catalog = self.catalog_digest
                    self.instances = {row["name"]: row["instance"] for row in cat["instances"]
                                      if row["name"] in self.cases}
            if len(self.instances) != len(self.cases):
                raise ToolError("missing_assigned_cases")
            return {"instances": self.instances}
        if verb in ("dev.run", "freeze"):
            self.snapshot_tree()
        elif verb == "dev.result":
            self.tree(refresh=True)
        if verb == "dev.run":
            if not self.instances:
                raise ToolError("discover_inputs_first")
            if not batch:
                return self._run(case)
            todo = [c for c in self.cases if c not in self.runs]
            if not todo:
                raise ToolError("already_running_this_workspace")
            return {"workspace": self.tree()[:19], "dev_run_ids": {c: self._run(c)["dev_run_id"] for c in todo}}
        if verb == "dev.result":
            cases = [c for c in self.cases if c in self.runs] if batch else [case]
            if not cases or any(c not in self.runs for c in cases):
                raise ToolError("run_case_first")
            out = self._collect(cases)
            return {"workspace": self.tree()[:19], "results": out} if batch else out[case]
        if verb == "freeze":
            tree = self.tree()
            if any(self.results.get(c, {}).get("verdict") != "valid" for c in self.cases):
                raise ToolError("verify_all_results_first" if self.writable else "verify_both_results_first")
            result = self.request(verb, **self.coords, request_key=f"lite-freeze-{tree[7:23]}")
            self.frozen, self.frozen_tree = result["receipt"], tree
            return result
        if not self.frozen:
            raise ToolError("freeze_first")
        if self.writable and self.frozen_tree != self.tree(refresh=True):
            raise ToolError("workspace_changed_since_freeze")
        receipt = self.transition("task.done", head, "lite-done")
        self.delivered = self.show()["state"] == "delivered"
        return receipt
