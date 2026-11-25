"""Generate the D3 v0.2 draft schemas (seat@2, task-card@2, agent-adapter@2, task-event@1) and the verb table, write the
examples, and self-check: every positive example validates, every negative example is rejected (by schema or by the
cross-file rules below). Run: <python-with-jsonschema> -IB make_d3.py"""
import json, sys
from pathlib import Path
from jsonschema import Draft202012Validator

D = Path(__file__).resolve().parent
IDP = "^[A-Za-z][A-Za-z0-9_.-]{0,63}(?![\\s\\S])"
ID = {"type": "string", "pattern": IDP}
DIG = {"type": "string", "pattern": "^sha256:[0-9a-f]{64}(?![\\s\\S])"}
NAT = {"type": "integer", "minimum": 0}
POS = {"type": "integer", "minimum": 1}
ROLES = ["pi", "modeler", "algorithm", "baseline", "auditor", "scout", "writer"]
COMMON = ["task.show", "task.list", "task.ack", "task.start", "task.block", "task.unblock", "task.done", "input.list", "input.path"]
VERBS = {
    "pi": COMMON + ["task.accept", "task.reject", "hypothesis.new", "dispatch.variants", "prereg.draft", "prereg.submit",
                    "report.submit", "approval.request", "board"],
    "modeler": COMMON + ["package.propose", "report.submit"],
    "algorithm": COMMON + ["dev.run", "dev.result", "dev.logs", "freeze", "report.submit"],
    "baseline": COMMON + ["dev.run", "dev.result", "dev.logs", "freeze", "report.submit"],
    "auditor": COMMON + ["task.accept", "task.reject", "package.review", "prereg.review", "compare.sign", "board"],
    "scout": COMMON + ["report.submit"],
    "writer": COMMON + ["report.render", "board"],
}
ALL = sorted({v for vs in VERBS.values() for v in vs})
UNTRUSTED = ["algorithm", "baseline", "scout"]
STATES = ["issued", "acknowledged", "in_progress", "blocked", "delivered", "accepted", "rejected", "budget_exhausted", "abandoned"]


def obj(req, props, **kw):
    o = {"type": "object", "additionalProperties": False, "required": req, "properties": props}
    o.update(kw)
    return o


def schema(sid, title, body):
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": f"urn:sapper-lab:lab:{sid}", "title": title, **body}


TOKENS = obj(["limit", "enforcement"], {"limit": NAT, "enforcement": {"enum": ["hard", "advisory"]}})
BUDGET = obj(["dev_runs", "cpu_seconds", "wall_seconds", "max_turns", "tokens"],
             {"dev_runs": NAT, "cpu_seconds": NAT, "wall_seconds": NAT, "max_turns": NAT, "tokens": TOKENS})

seat = schema("seat:2", "Seat v2 (D3 v0.2 draft)", obj(
    ["schema", "seat_id", "role", "adapter", "model", "side", "generation", "endpoint", "workspace", "inbox", "budget", "approval"], {
        "schema": {"const": "lab/seat@2"}, "seat_id": ID, "role": {"enum": ROLES}, "adapter": ID,
        "model": {"type": "string", "minLength": 1, "maxLength": 100},
        "side": {"enum": ["host", "container", "host_restricted"]}, "os_user": ID, "generation": POS,
        "endpoint": {"type": "string", "pattern": "^/[^\\s]{1,299}\\.sock(?![\\s\\S])"},
        "workspace": {"type": "string", "maxLength": 300}, "inbox": {"type": "string", "maxLength": 300},
        "budget": BUDGET, "approval": ID},
    allOf=[
        {"if": {"properties": {"role": {"enum": UNTRUSTED}}}, "then": {"properties": {"side": {"enum": ["container", "host_restricted"]}}}},
        {"if": {"properties": {"role": {"not": {"enum": UNTRUSTED}}}}, "then": {"properties": {"side": {"const": "host"}}}},
        {"if": {"properties": {"side": {"const": "host_restricted"}}}, "then": {"required": ["os_user"]}},
    ]))

CHECK = obj(["checker_id", "version", "object", "predicate", "threshold"], {
    "checker_id": ID, "version": {"type": "string", "maxLength": 64}, "object": {"enum": ["final_freeze", "report", "review"]},
    "predicate": {"enum": ["all_required_verdicts_valid", "objective_at_most", "receipt_exists", "review_signed_by_other_principal"]},
    "threshold": {"type": ["integer", "boolean", "null"]}})
task = schema("task-card:2", "Task card v2 (D3 v0.2 draft)", obj(
    ["schema", "task_id", "revision", "attempt", "seat_id", "role", "hypothesis", "goal", "inputs", "allowed_verbs", "budget",
     "deliverable", "acceptance", "deadline_utc_ms", "prohibitions", "issued_by"], {
        "schema": {"const": "lab/task-card@2"}, "task_id": ID, "revision": POS, "attempt": POS, "seat_id": ID,
        "role": {"enum": ROLES}, "hypothesis": {"anyOf": [ID, {"type": "null"}]},
        "goal": {"type": "string", "minLength": 1, "maxLength": 500},
        "inputs": {"type": "array", "items": obj(["kind", "digest"], {"kind": {"enum": ["package", "rules", "dataset", "artifact", "document"]}, "digest": DIG})},
        "allowed_verbs": {"type": "array", "uniqueItems": True, "minItems": 1, "items": {"enum": ALL}},
        "budget": BUDGET, "deliverable": {"enum": ["freeze_receipt", "report", "review"]},
        "acceptance": obj(["machine_checks", "human_criteria"], {
            "machine_checks": {"type": "array", "items": CHECK},
            "human_criteria": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 300}}},
            anyOf=[{"properties": {"machine_checks": {"minItems": 1}}}, {"properties": {"human_criteria": {"minItems": 1}}}]),
        "deadline_utc_ms": NAT, "prohibitions": {"type": "array", "items": {"type": "string", "maxLength": 300}}, "issued_by": ID},
    allOf=[{"if": {"properties": {"role": {"const": r}}}, "then": {"properties": {"allowed_verbs": {"items": {"enum": VERBS[r]}}}}} for r in ROLES]))

ARGV = {"type": "array", "minItems": 1, "items": {"type": "string", "maxLength": 200}}
adapter = schema("agent-adapter:2", "Agent adapter v2 (D3 v0.2 draft)", obj(
    ["schema", "name", "runtime_compat", "auth_mode", "gateway_compatible", "modes", "model_flag", "metering", "unattended", "limits"], {
        "schema": {"const": "lab/agent-adapter@2"}, "name": ID,
        "runtime_compat": {"type": "array", "minItems": 1, "uniqueItems": True, "items": {"enum": ["linux_container", "macos_host"]}},
        "auth_mode": {"enum": ["api_key", "oauth_native"]}, "gateway_compatible": {"type": "boolean"},
        "modes": obj(["preferred"], {
            "preferred": {"enum": ["protocol", "tui_fallback"]},
            "protocol": obj(["kind", "argv", "turn_boundary"], {"kind": {"enum": ["stream_json", "acp", "headless_single_turn"]}, "argv": ARGV,
                                                                "turn_boundary": {"type": "string", "maxLength": 200}}),
            "tui_fallback": obj(["argv", "delivery"], {"argv": ARGV, "delivery": {"const": "inbox_only"}})}),
        "model_flag": {"type": ["string", "null"], "maxLength": 50}, "metering": {"enum": ["gateway", "self_report"]},
        "unattended": obj(["flags", "isolation_env", "disabled_capabilities"], {
            "flags": {"type": "array", "items": {"type": "string", "maxLength": 100}},
            "isolation_env": {"type": "array", "items": {"type": "string", "pattern": "^[A-Z_][A-Z0-9_]*(?![\\s\\S])"}},
            "disabled_capabilities": {"type": "array", "items": {"enum": ["web_search", "mcp_nonessential", "persistent_schedule", "subagents", "slash_commands"]}}}),
        "limits": {"type": "array", "items": {"type": "string", "maxLength": 300}}},
    allOf=[{"if": {"properties": {"auth_mode": {"const": "oauth_native"}}}, "then": {"properties": {"gateway_compatible": {"const": False}}}},
           {"if": {"properties": {"modes": {"properties": {"preferred": {"const": "protocol"}}}}}, "then": {"properties": {"modes": {"required": ["protocol"]}}}},
           {"if": {"properties": {"modes": {"properties": {"preferred": {"const": "tui_fallback"}}}}}, "then": {"properties": {"modes": {"required": ["tui_fallback"]}}}}]))

event = schema("task-event:1", "Task event v1 (D3 v0.2 draft)", obj(
    ["schema", "task_id", "revision", "seq", "from", "to", "actor", "request_key", "service_ms", "evidence"], {
        "schema": {"const": "lab/task-event@1"}, "task_id": ID, "revision": POS, "seq": POS,
        "from": {"enum": [None] + STATES}, "to": {"enum": STATES},
        "actor": obj(["kind", "id", "generation"], {"kind": {"enum": ["seat", "service", "user"]}, "id": ID, "generation": NAT}),
        "request_key": {"type": "string", "minLength": 1, "maxLength": 128}, "service_ms": NAT, "evidence": {"anyOf": [DIG, {"type": "null"}]},
        "reason": {"type": "string", "maxLength": 300}}))

# Allowed transitions (§8). (from, to): actor kinds.
TRANSITIONS = {(None, "issued"): {"service"}, ("issued", "acknowledged"): {"seat"}, ("acknowledged", "in_progress"): {"seat"},
               ("in_progress", "delivered"): {"service"}, ("delivered", "accepted"): {"seat"}, ("delivered", "rejected"): {"seat"},
               ("blocked", "in_progress"): {"seat"}}
for s in ("issued", "acknowledged", "in_progress"):
    TRANSITIONS[(s, "blocked")] = {"seat"}
for s in ("issued", "acknowledged", "in_progress", "blocked", "delivered"):
    TRANSITIONS[(s, "budget_exhausted")] = {"service"}
    TRANSITIONS[(s, "abandoned")] = {"seat"}

S = {"seat-v2": seat, "task-card-v2": task, "agent-adapter-v2": adapter, "task-event-v1": event}
(D / "schemas").mkdir(exist_ok=True)
for n, s in S.items():
    Draft202012Validator.check_schema(s)
    (D / "schemas" / f"{n}.schema.json").write_text(json.dumps(s, indent=2, ensure_ascii=False) + "\n")
(D / "verbs.json").write_text(json.dumps(VERBS, indent=2) + "\n")
V = {s["properties"]["schema"]["const"]: Draft202012Validator(s) for s in S.values()}

UNATT_AGY = {"flags": ["--disable-slash-commands", "--settings", "/seat/agy-settings.json"], "isolation_env": ["HOME", "XDG_CONFIG_HOME"],
             "disabled_capabilities": ["web_search", "mcp_nonessential", "persistent_schedule", "subagents", "slash_commands"]}
BUD = {"dev_runs": 60, "cpu_seconds": 3600, "wall_seconds": 7200, "max_turns": 200}
EX = {
    "adapter-agy.json": {"schema": "lab/agent-adapter@2", "name": "agy", "runtime_compat": ["macos_host"], "auth_mode": "oauth_native",
        "gateway_compatible": False, "model_flag": "--model", "metering": "self_report",
        "modes": {"preferred": "protocol",
                  "protocol": {"kind": "stream_json", "argv": ["agy", "--input-format", "stream-json", "--output-format", "stream-json"],
                               "turn_boundary": "stream-json turn end event (verified on agy 1.5.16 in R12)"},
                  "tui_fallback": {"argv": ["agy"], "delivery": "inbox_only"}},
        "unattended": UNATT_AGY, "limits": ["macOS arm64 native binary: cannot run in the linux/arm64 container",
                                            "reactive wakeup: an idle-looking TUI may be awaiting a background callback"]},
    "adapter-claude-code.json": {"schema": "lab/agent-adapter@2", "name": "claude-code", "runtime_compat": ["linux_container", "macos_host"],
        "auth_mode": "api_key", "gateway_compatible": True, "model_flag": "--model", "metering": "gateway",
        "modes": {"preferred": "protocol",
                  "protocol": {"kind": "stream_json", "argv": ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json"],
                               "turn_boundary": "stream-json result event (flags verified on Claude Code 2.1.332)"},
                  "tui_fallback": {"argv": ["claude"], "delivery": "inbox_only"}},
        "unattended": {"flags": ["--disable-slash-commands", "--strict-mcp-config", "--settings", "/seat/claude-settings.json"],
                       "isolation_env": ["HOME", "CLAUDE_CONFIG_DIR"], "disabled_capabilities": ["web_search", "mcp_nonessential", "slash_commands"]},
        "limits": ["web tools are disabled through --disallowedTools / settings, not by the network (container seats also lose the network)"]},
    "adapter-codex.json": {"schema": "lab/agent-adapter@2", "name": "codex", "runtime_compat": ["linux_container", "macos_host"],
        "auth_mode": "api_key", "gateway_compatible": True, "model_flag": "--model", "metering": "gateway",
        "modes": {"preferred": "protocol",
                  "protocol": {"kind": "headless_single_turn", "argv": ["codex", "exec", "--json"],
                               "turn_boundary": "process exit + final JSONL event (TO VERIFY on the target build)"},
                  "tui_fallback": {"argv": ["codex"], "delivery": "inbox_only"}},
        "unattended": {"flags": [], "isolation_env": ["HOME", "CODEX_HOME"], "disabled_capabilities": ["web_search", "mcp_nonessential"]},
        "limits": ["argv and event names to be verified by the Codex seat on the target build"]},
    "seat-algorithm-container.json": {"schema": "lab/seat@2", "seat_id": "seat-alg-1", "role": "algorithm", "adapter": "claude-code",
        "model": "claude-sonnet-5-5", "side": "container", "generation": 1, "endpoint": "/run/lab/seats/seat-alg-1.sock",
        "workspace": "/work", "inbox": "/inbox", "budget": dict(BUD, dev_runs=200, tokens={"limit": 2000000, "enforcement": "hard"}), "approval": "A-0001"},
    "seat-algorithm-host-restricted.json": {"schema": "lab/seat@2", "seat_id": "seat-alg-2", "role": "algorithm", "adapter": "agy",
        "model": "gemini-4-neon", "side": "host_restricted", "os_user": "lab-seat-alg-2", "generation": 1,
        "endpoint": "/var/lab/seats/seat-alg-2.sock", "workspace": "/Users/lab-seat-alg-2/work", "inbox": "/Users/lab-seat-alg-2/inbox",
        "budget": dict(BUD, dev_runs=200, tokens={"limit": 2000000, "enforcement": "advisory"}), "approval": "A-0002"},
    "task-card-example.json": {"schema": "lab/task-card@2", "task_id": "T-H1-v1", "revision": 1, "attempt": 1, "seat_id": "seat-alg-1",
        "role": "algorithm", "hypothesis": "H1",
        "goal": "Replace LRT+OB initialisation with a DP batching initialiser and keep every other BGA component fixed.",
        "inputs": [{"kind": "package", "digest": "sha256:" + "a" * 64}, {"kind": "dataset", "digest": "sha256:" + "b" * 64}],
        "allowed_verbs": ["task.show", "task.ack", "task.start", "task.block", "task.done", "input.list", "input.path",
                          "dev.run", "dev.result", "dev.logs", "freeze"],
        "budget": dict(BUD, tokens={"limit": 500000, "enforcement": "hard"}), "deliverable": "freeze_receipt",
        "acceptance": {"machine_checks": [{"checker_id": "ding-m0-ref", "version": "v3.1.1", "object": "final_freeze",
                                           "predicate": "all_required_verdicts_valid", "threshold": True}],
                       "human_criteria": ["only the initialiser differs from the baseline BGA (diff reviewed)"]},
        "deadline_utc_ms": 1795700000000, "prohibitions": ["do not read or modify spec/, packages/, or the referee"], "issued_by": "seat-pi-1"},
    "task-events-example.json": [
        {"schema": "lab/task-event@1", "task_id": "T-H1-v1", "revision": 1, "seq": 1, "from": None, "to": "issued",
         "actor": {"kind": "service", "id": "lab-daemon", "generation": 0}, "request_key": "issue/T-H1-v1/1", "service_ms": 1795600000000, "evidence": None},
        {"schema": "lab/task-event@1", "task_id": "T-H1-v1", "revision": 1, "seq": 2, "from": "issued", "to": "acknowledged",
         "actor": {"kind": "seat", "id": "seat-alg-1", "generation": 1}, "request_key": "ack/T-H1-v1/1", "service_ms": 1795600005000, "evidence": None}],
}
NEG = {  # each must be rejected, by schema or by a cross-file rule
    "algorithm seat on the trusted host side": ("schema", dict(EX["seat-algorithm-container.json"], side="host")),
    "pi seat in a container": ("schema", dict(EX["seat-algorithm-container.json"], role="pi")),
    "host_restricted seat without os_user": ("schema", {k: v for k, v in EX["seat-algorithm-host-restricted.json"].items() if k != "os_user"}),
    "task card granting a verb outside the role": ("schema", dict(EX["task-card-example.json"], allowed_verbs=["task.show", "compare.sign"])),
    "task card without seat_id": ("schema", {k: v for k, v in EX["task-card-example.json"].items() if k != "seat_id"}),
    "free-text-only acceptance with no criteria": ("schema", dict(EX["task-card-example.json"], acceptance={"machine_checks": [], "human_criteria": []})),
    "oauth_native adapter claiming gateway compatibility": ("schema", dict(EX["adapter-agy.json"], gateway_compatible=True)),
    "adapter preferring protocol mode without describing it": ("schema", dict(EX["adapter-agy.json"], modes={"preferred": "protocol", "tui_fallback": {"argv": ["agy"], "delivery": "inbox_only"}})),
    "container seat on an adapter that cannot run in Linux": ("cross", dict(EX["seat-algorithm-container.json"], adapter="agy")),
    "hard token budget on a self_report adapter": ("cross", dict(EX["seat-algorithm-host-restricted.json"], budget=dict(BUD, tokens={"limit": 1, "enforcement": "hard"}))),
}
ADAPTERS = {o["name"]: o for o in EX.values() if isinstance(o, dict) and o.get("schema") == "lab/agent-adapter@2"}


def cross_errors(seat_rec):
    a = ADAPTERS.get(seat_rec["adapter"])
    if a is None:
        return ["unknown adapter"]
    errs = []
    if seat_rec["side"] == "container" and not ("linux_container" in a["runtime_compat"] and a["gateway_compatible"]):
        errs.append("container seat needs a linux_container, gateway-compatible adapter")
    if seat_rec["side"] == "host_restricted" and "macos_host" not in a["runtime_compat"]:
        errs.append("host_restricted seat needs a macos_host adapter")
    if seat_rec["budget"]["tokens"]["enforcement"] == "hard" and a["metering"] != "gateway":
        errs.append("hard token budget requires gateway metering")
    return errs


def events_errors(events):
    errs, last = [], None
    for e in events:
        if last is not None and (e["task_id"], e["revision"], e["seq"]) != (last["task_id"], last["revision"], last["seq"] + 1):
            errs.append(f"seq {e['seq']} does not follow {last['seq']}")
        if last is not None and e["from"] != last["to"]:
            errs.append(f"seq {e['seq']} starts from {e['from']}, last state is {last['to']}")
        kinds = TRANSITIONS.get((e["from"], e["to"]))
        if kinds is None or e["actor"]["kind"] not in kinds:
            errs.append(f"transition {e['from']} -> {e['to']} by {e['actor']['kind']} is not allowed")
        last = e
    return errs


bad = 0
(D / "examples").mkdir(exist_ok=True)
for fn, o in EX.items():
    (D / "examples" / fn).write_text(json.dumps(o, indent=2, ensure_ascii=False) + "\n")
    recs = o if isinstance(o, list) else [o]
    errs = [e.message for r in recs for e in V[r["schema"]].iter_errors(r)]
    if not errs and isinstance(o, dict) and o["schema"] == "lab/seat@2":
        errs = cross_errors(o)
    if not errs and isinstance(o, list):
        errs = events_errors(o)
    bad += bool(errs)
    print(("OK  " if not errs else "BAD ") + fn + ("" if not errs else f": {errs[0]}"))
for name, (how, o) in NEG.items():
    rejected = bool(list(V[o["schema"]].iter_errors(o))) if how == "schema" else bool(cross_errors(o))
    bad += not rejected
    print(("OK  " if rejected else "BAD ") + f"rejected ({how}): {name}")
skip = [dict(EX["task-events-example.json"][0])] + [dict(EX["task-events-example.json"][1], seq=2, to="delivered", **{"from": "issued"})]
r = bool(events_errors(skip)); bad += not r
print(("OK  " if r else "BAD ") + "rejected (events): issued -> delivered skips acknowledgement")
sys.exit(1 if bad else 0)
