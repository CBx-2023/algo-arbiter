"""Small, capability-bounded tools for the two-case BGA pilot."""
import json
import os
from pathlib import Path
import selectors
import stat
import subprocess
import time

from lab.daemon.client import call

TINY = "sha256:ca749306e6e4a59c689222bcd79a66086b88d35e0df767c0028b54c0a9009aea"
BGA_ENTRY = ["python3", "-B", "-m", "solvers.bga", "--mode", "oneshot"]
OUTPUT_BYTES = 2048
LAB_VERBS = ("task.show", "task.ack", "task.start", "input.list", "dev.run",
             "dev.result", "freeze", "task.done")


class ToolError(ValueError):
    """Message is an adapter-defined error code suitable for metadata tracing."""


def fields(obj, required):
    if not isinstance(obj, dict) or set(obj) != set(required):
        raise ToolError("invalid_arguments")


def read_workspace(root, path):
    if not isinstance(path, str) or not path or len(path) > 512:
        raise ToolError("invalid_path")
    parts = path.split("/")
    if any(not p or p.startswith(".") or "\x00" in p for p in parts):
        raise ToolError("invalid_path")
    directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, directory)
    try:
        for part in parts[:-1]:
            child = os.open(part, directory, dir_fd=fd)
            os.close(fd)
            fd = child
        with os.fdopen(os.open(parts[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd), "rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ToolError("invalid_path")
            raw = file.read(OUTPUT_BYTES + 1)
    finally:
        os.close(fd)
    return {"text": raw[:OUTPUT_BYTES].decode("utf-8", "replace"), "truncated": len(raw) > OUTPUT_BYTES}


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
    def __init__(self, task_id, cases, root, rpc):
        self.task_id, self.cases, self.root, self.rpc = task_id, tuple(cases), root, rpc
        self.coords = {}
        self.catalog = None
        self.instances, self.runs, self.results = {}, {}, {}
        self.frozen = None
        self.delivered = False
        self.state = None
        self.seq = None
        self.allowed = None

    @classmethod
    def from_env(cls, task_id, cases):
        seat, gen = os.environ["LAB_SEAT_ID"], int(os.environ["LAB_SEAT_GENERATION"])
        token = Path(os.environ["LAB_SEAT_TOKEN_FILE"]).read_text().strip()
        endpoint = os.environ["LAB_SEAT_SOCKET"]
        return cls(task_id, cases, Path("/work"),
                   lambda verb, params: call(endpoint, token, verb, seat_id=seat, generation=gen, include_context=True, **params))

    def request(self, verb, **params):
        response = self.rpc(verb, params)
        if response.get("ok") is not True:
            code = response.get("error")
            allowed = {"denied", "expired", "unauthorized", "stale", "conflict", "closed", "runs_pending",
                       "budget_exhausted", "dev_budget_exhausted", "budget_reserved", "invalid_request", "invalid_transition",
                       "workspace_changed", "workspace_unreadable", "invalid_entry", "invalid_path"}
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
        return dict(**self.coords, state=self.state, seq=self.seq, cases=list(self.cases), discovered=list(self.instances),
                    runs=self.runs.copy(), results=self.results.copy(), frozen=bool(self.frozen))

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
        if self.frozen:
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
        if self.frozen:
            return [action("task.done")]
        choices = []
        for case in self.cases:
            if case not in self.runs:
                choices.append(action("dev.run", case))
            elif self.results.get(case, {}).get("status") not in ("completed", "failed"):
                choices.append(action("dev.result", case))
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

    def use(self, action):
        fields(action, ("tool", "args"))
        tool, args = action["tool"], action["args"]
        if tool == "command":
            fields(args, ("argv",))
            return work_command(self.root, args["argv"])
        if tool == "read":
            fields(args, ("path",))
            return read_workspace(self.root, args["path"])
        if tool != "lab" or not isinstance(args, dict) or args.get("verb") not in LAB_VERBS:
            raise ToolError("tool_denied")
        verb = args["verb"]
        fields(args, ("verb", "case") if verb in ("dev.run", "dev.result") else ("verb",))
        head = self.show()
        if verb == "task.show":
            return {"state": self.state, "seq": head["seq"]}
        case = args.get("case")
        if verb in ("dev.run", "dev.result") and case not in self.cases:
            raise ToolError("unknown_case")
        if verb in ("task.ack", "task.start"):
            receipt = self.transition(verb, head, "lite-" + verb)
            self.show()
            return receipt
        if verb == "input.list":
            found = self.request(verb, **self.coords)["catalogs"]
            for cat in found:
                if cat["catalog"] == TINY:
                    self.catalog = TINY
                    self.instances = {row["name"]: row["instance"] for row in cat["instances"]
                                      if row["name"] in self.cases}
            if len(self.instances) != len(self.cases):
                raise ToolError("missing_assigned_cases")
            return {"instances": self.instances}
        if verb == "dev.run":
            if case not in self.instances:
                raise ToolError("discover_inputs_first")
            receipt = self.request(verb, **self.coords, request_key="lite-bga-" + case, instance=self.instances[case],
                                   catalog=self.catalog, entry=BGA_ENTRY, seed=1,
                                   params={"decoder": "faithful", "pop_size": 12, "max_iter": 8},
                                   cpu_seconds=5, wall_seconds=5)
            self.runs[case] = receipt["dev_run_id"]
            return receipt
        if verb == "dev.result":
            if case not in self.runs:
                raise ToolError("run_case_first")
            until = time.monotonic() + 8
            while True:
                res = self.request(verb, **self.coords, dev_run_id=self.runs[case])
                if res["status"] not in ("queued", "running") or time.monotonic() >= until:
                    break
                time.sleep(.2)
            result = {k: res.get(k) for k in ("status", "verdict", "objective", "selected_seq")}
            self.results[case] = result
            return result
        if verb == "freeze":
            if any(self.results.get(c, {}).get("verdict") != "valid" for c in self.cases):
                raise ToolError("verify_both_results_first")
            result = self.request(verb, **self.coords, request_key="lite-final-freeze")
            self.frozen = result["receipt"]
            return result
        if not self.frozen:
            raise ToolError("freeze_first")
        receipt = self.transition("task.done", head, "lite-done")
        self.delivered = self.show()["state"] == "delivered"
        return receipt
