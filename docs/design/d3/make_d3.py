"""Generate the D3 v0.5.2 draft schemas (seat@2, task-card@2, agent-adapter@2, task-event@1; drafts revised in place, the
v0.2 snapshot is commit 6f3dc03) and the verb table, write the examples, and self-check:
  * every positive example validates; every negative example is rejected (schema or cross-file rule);
  * the reference authorization function `authorize` admits the designated acceptor and refuses everyone else;
  * the reference event-chain checker `events_errors` accepts complete replayable chains and refuses the three
    histories R15 constructed (no origin, unblock without acknowledgement, reused request key) plus segment errors.
Run: <python-with-jsonschema> -IB make_d3.py"""
import hashlib, json, sys
from pathlib import Path
from jsonschema import Draft202012Validator

D = Path(__file__).resolve().parent
IDP = "^[A-Za-z][A-Za-z0-9_.-]{0,63}(?![\\s\\S])"
ID = {"type": "string", "pattern": IDP}
DIG = {"type": "string", "pattern": "^sha256:[0-9a-f]{64}(?![\\s\\S])"}
NAT = {"type": "integer", "minimum": 0}
POS = {"type": "integer", "minimum": 1}
ROLES = ["pi", "modeler", "algorithm", "baseline", "auditor", "scout", "writer"]
# Seat-scoped verbs need no task card (they act on the seat's own projection); every other verb is card-scoped.
SEAT_SCOPED = ["task.list", "task.show", "approval.request", "board"]
COMMON = ["task.show", "task.list", "task.ack", "task.start", "task.block", "task.unblock", "task.done", "input.list", "input.path"]
ACCEPT = ["deliverable.read", "task.accept", "task.reject"]
VERBS = {
    "pi": COMMON + ACCEPT + ["task.abandon", "hypothesis.new", "dispatch.variants", "prereg.draft", "prereg.submit", "report.submit", "approval.request", "board"],
    "modeler": COMMON + ["package.propose", "report.submit"],
    "algorithm": COMMON + ["dev.run", "dev.result", "dev.logs", "freeze", "report.submit"],
    "baseline": COMMON + ["dev.run", "dev.result", "dev.logs", "freeze", "report.submit"],
    "auditor": COMMON + ACCEPT + ["package.review", "prereg.review", "compare.sign", "board"],
    "scout": COMMON + ["report.submit"],
    "writer": COMMON + ["report.render", "board"],
}
ALL = sorted({v for vs in VERBS.values() for v in vs})
UNTRUSTED = ["algorithm", "baseline", "scout"]
STATES = ["issued", "acknowledged", "in_progress", "blocked", "delivered", "accepted", "rejected", "budget_exhausted", "abandoned"]
TERMINAL = {"accepted", "rejected", "abandoned"}
RECEIPT_VERBS = {"freeze_receipt": ["freeze"], "report": ["report.submit", "report.render"],
                 "review": ["package.review", "prereg.review"], "acceptance_decision": ["task.accept", "task.reject"]}


def obj(req, props, **kw):
    o = {"type": "object", "additionalProperties": False, "required": req, "properties": props}
    o.update(kw)
    return o


def schema(sid, title, body):
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": f"urn:sapper-lab:lab:{sid}", "title": title, **body}


def per_role(field):
    return [{"if": {"properties": {"role": {"const": r}}}, "then": {"properties": {field: {"items": {"enum": VERBS[r]}}}}} for r in ROLES]


TOKENS = obj(["limit", "enforcement"], {"limit": NAT, "enforcement": {"enum": ["hard", "advisory"]}})
BUDGET = obj(["dev_runs", "cpu_seconds", "wall_seconds", "max_turns", "tokens"],
             {"dev_runs": NAT, "cpu_seconds": NAT, "wall_seconds": NAT, "max_turns": NAT, "tokens": TOKENS})
VERBLIST = {"type": "array", "uniqueItems": True, "minItems": 1, "items": {"enum": ALL}}

seat = schema("seat:2", "Seat v2 (D3 v0.4 draft)", obj(
    ["schema", "seat_id", "role", "adapter", "model", "side", "generation", "endpoint", "workspace", "inbox", "budget",
     "allowed_verbs", "approval"], {
        "schema": {"const": "lab/seat@2"}, "seat_id": ID, "role": {"enum": ROLES}, "adapter": ID,
        "model": {"type": "string", "minLength": 1, "maxLength": 100},
        "side": {"enum": ["host", "container", "host_restricted"]}, "os_user": ID, "generation": POS,
        "endpoint": {"type": "string", "pattern": "^/[^\\s]{1,299}\\.sock(?![\\s\\S])"},
        "workspace": {"type": "string", "maxLength": 300}, "inbox": {"type": "string", "maxLength": 300},
        "budget": BUDGET, "allowed_verbs": VERBLIST, "approval": ID},
    allOf=[
        {"if": {"properties": {"role": {"enum": UNTRUSTED}}}, "then": {"properties": {"side": {"enum": ["container", "host_restricted"]}}}},
        {"if": {"properties": {"role": {"not": {"enum": UNTRUSTED}}}}, "then": {"properties": {"side": {"const": "host"}}}},
        {"if": {"properties": {"side": {"const": "host_restricted"}}}, "then": {"required": ["os_user"]}},
    ] + per_role("allowed_verbs")))

THRESHOLD = {"all_required_verdicts_valid": {"const": True}, "objective_at_most": {"type": "integer", "minimum": 0},
             "receipt_exists": {"type": "null"}, "review_signed_by_other_principal": {"type": "null"}}
CHECK = obj(["checker_id", "version", "object", "predicate", "threshold"], {
    "checker_id": ID, "version": {"type": "string", "maxLength": 64}, "object": {"enum": ["final_freeze", "report", "review"]},
    "predicate": {"enum": sorted(THRESHOLD)}, "threshold": {}},
    allOf=[{"if": {"properties": {"predicate": {"const": p}}}, "then": {"properties": {"threshold": t}}} for p, t in THRESHOLD.items()])
TARGET = obj(["task_id", "revision", "attempt", "receipt", "deliverer_seat"],
             {"task_id": ID, "revision": POS, "attempt": POS, "receipt": DIG, "deliverer_seat": ID})
task = schema("task-card:2", "Task card v2 (D3 v0.4 draft)", obj(
    ["schema", "task_id", "revision", "attempt", "seat_id", "role", "hypothesis", "goal", "inputs", "allowed_verbs", "budget",
     "deliverable", "acceptance", "deadline_utc_ms", "prohibitions", "issued_by"], {
        "schema": {"const": "lab/task-card@2"}, "task_id": ID, "revision": POS, "attempt": POS, "seat_id": ID,
        "role": {"enum": ROLES}, "hypothesis": {"anyOf": [ID, {"type": "null"}]},
        "goal": {"type": "string", "minLength": 1, "maxLength": 500},
        "inputs": {"type": "array", "items": obj(["kind", "digest"], {"kind": {"enum": ["package", "rules", "dataset", "artifact", "document"]}, "digest": DIG})},
        "allowed_verbs": VERBLIST, "budget": BUDGET, "deliverable": {"enum": sorted(RECEIPT_VERBS)}, "target": TARGET,
        "acceptance": obj(["machine_checks", "human_criteria"], {
            "machine_checks": {"type": "array", "items": CHECK},
            "human_criteria": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 300}}},
            anyOf=[{"properties": {"machine_checks": {"minItems": 1}}}, {"properties": {"human_criteria": {"minItems": 1}}}]),
        "deadline_utc_ms": NAT, "prohibitions": {"type": "array", "items": {"type": "string", "maxLength": 300}}, "issued_by": ID},
    allOf=per_role("allowed_verbs") + [
        {"if": {"properties": {"deliverable": {"const": "acceptance_decision"}}},
         "then": {"required": ["target"], "properties": {"role": {"enum": ["pi", "auditor"]}}},
         "else": {"not": {"required": ["target"]}}}]))

ARGV = {"type": "array", "minItems": 1, "items": {"type": "string", "maxLength": 200}}
adapter = schema("agent-adapter:2", "Agent adapter v2 (D3 v0.4 draft)", obj(
    ["schema", "name", "runtime_compat", "auth_mode", "gateway_compatible", "modes", "model_flag", "metering", "unattended", "limits"], {
        "schema": {"const": "lab/agent-adapter@2"}, "name": ID,
        "runtime_compat": {"type": "array", "minItems": 1, "uniqueItems": True, "items": {"enum": ["linux_container", "macos_host"]}},
        "auth_mode": {"enum": ["api_key", "oauth_native"]}, "gateway_compatible": {"type": "boolean"},
        "modes": obj(["preferred"], {
            "preferred": {"enum": ["protocol", "tui_fallback"]},
            # argv is the COMPLETE template (placeholders {model}, {workdir}); flags are never appended mechanically.
            "protocol": obj(["kind", "argv", "turn_boundary", "verified"], {
                "kind": {"enum": ["stream_json", "acp", "headless_single_turn"]}, "argv": ARGV,
                "turn_boundary": {"type": "string", "maxLength": 600}, "verified": {"type": "string", "maxLength": 200}}),
            "tui_fallback": obj(["argv", "delivery"], {"argv": ARGV, "delivery": {"const": "inbox_only"}})}),
        "model_flag": {"type": ["string", "null"], "maxLength": 50}, "metering": {"enum": ["gateway", "self_report"]},
        "unattended": obj(["flags", "isolation_env", "home_policy", "disabled_capabilities", "preflight"], {
            "flags": {"type": "array", "items": {"type": "string", "maxLength": 100}},
            "isolation_env": {"type": "array", "items": {"type": "string", "pattern": "^[A-Z_][A-Z0-9_]*(?![\\s\\S])"}},
            # ephemeral: a fresh HOME per launch; persistent_dedicated: the seat OS user's own HOME, logged in once.
            "home_policy": {"enum": ["ephemeral", "persistent_dedicated"]},
            # A capability counts as disabled only through a mechanism that was verified to take effect.
            "disabled_capabilities": {"type": "array", "items": obj(["capability", "enforced_by"], {
                "capability": {"enum": ["web_search", "mcp_nonessential", "persistent_schedule", "subagents", "slash_commands"]},
                "enforced_by": {"enum": ["cli_flag", "settings", "hooks", "container_policy", "advisory"]}})},
            "settings_template": {"type": "object"},
            "preflight": {"type": "array", "items": {"type": "string", "maxLength": 300}}}),
        "limits": {"type": "array", "items": {"type": "string", "maxLength": 300}}},
    allOf=[{"if": {"properties": {"auth_mode": {"const": "oauth_native"}}},
            "then": {"properties": {"gateway_compatible": {"const": False},
                                    "unattended": {"properties": {"home_policy": {"const": "persistent_dedicated"}}}}}},
           {"if": {"properties": {"modes": {"properties": {"preferred": {"const": "protocol"}}}}}, "then": {"properties": {"modes": {"required": ["protocol"]}}}},
           {"if": {"properties": {"modes": {"properties": {"preferred": {"const": "tui_fallback"}}}}}, "then": {"properties": {"modes": {"required": ["tui_fallback"]}}}}]))

event = schema("task-event:1", "Task event v1 (D3 v0.4 draft)", obj(
    ["schema", "task_id", "revision", "attempt", "card", "seq", "from", "to", "actor", "request_key", "params", "service_ms", "evidence"], {
        "schema": {"const": "lab/task-event@1"}, "task_id": ID, "revision": POS, "attempt": POS, "card": DIG, "seq": POS,
        "from": {"enum": [None] + STATES}, "to": {"enum": STATES},
        "actor": obj(["kind", "id", "generation"], {"kind": {"enum": ["seat", "service", "user"]}, "id": ID, "generation": NAT}),
        "request_key": {"type": "string", "minLength": 1, "maxLength": 128}, "params": DIG, "service_ms": NAT,
        "evidence": {"anyOf": [DIG, {"type": "null"}]}, "resume_to": {"enum": ["issued", "acknowledged", "in_progress"]},
        "reason": {"type": "string", "maxLength": 300}},
    allOf=[{"if": {"properties": {"to": {"const": "blocked"}}}, "then": {"required": ["resume_to"]}, "else": {"not": {"required": ["resume_to"]}}}]))

# ------------------------------------------------------------------------------------------------ reference rules
# (from, to): actor kinds allowed. Reissue (-> issued with a new attempt) is handled separately in events_errors.
TRANSITIONS = {(None, "issued"): {"service"}, ("issued", "acknowledged"): {"seat"}, ("acknowledged", "in_progress"): {"seat"},
               ("in_progress", "delivered"): {"service"}, ("delivered", "accepted"): {"seat"}, ("delivered", "rejected"): {"seat"}}
for s in ("issued", "acknowledged", "in_progress"):
    TRANSITIONS[(s, "blocked")] = {"seat"}
    TRANSITIONS[("blocked", s)] = {"seat"}                                   # only back to the recorded resume_to (checked below)
for s in ("issued", "acknowledged", "in_progress", "blocked", "delivered"):
    TRANSITIONS[(s, "budget_exhausted")] = {"service"}
for s in ("issued", "acknowledged", "in_progress", "blocked", "delivered", "budget_exhausted"):   # D3 §8: any non-terminal
    TRANSITIONS[(s, "abandoned")] = {"seat"}
REISSUE_FROM = {"issued", "acknowledged", "in_progress", "blocked", "delivered", "budget_exhausted"}


def reissue(e, last):
    """A reissue is the start of a new segment: "-> issued" with a new attempt. "blocked -> issued" inside the same
    attempt is an unblock back to an unacknowledged card (D3 §8), not a reissue (fixed in v0.4.1, found by Codex)."""
    return last is not None and e["to"] == "issued" and e["from"] is not None and e["attempt"] != last["attempt"]


def events_errors(events):
    """A task's event chain must be replayable from its first record on its own."""
    errs, last, resume, seen_requests = [], None, None, {}
    for e in events:
        tag = f"seq {e['seq']}"
        if last is None:
            if (e["seq"], e["from"], e["to"], e["actor"]["kind"]) != (1, None, "issued", "service"):
                errs.append(f"{tag}: a chain starts with seq 1, null -> issued, by the service")
        else:
            if e["task_id"] != last["task_id"] or e["seq"] != last["seq"] + 1:
                errs.append(f"{tag}: does not follow seq {last['seq']} of the same task")
            if e["from"] != last["to"]:
                errs.append(f"{tag}: starts from {e['from']}, the current state is {last['to']}")
            segment = (e["revision"], e["attempt"], e["card"]) == (last["revision"], last["attempt"], last["card"])
            if reissue(e, last):                                              # reissue: a new segment of the same chain
                if e["from"] not in REISSUE_FROM or e["actor"]["kind"] != "service":
                    errs.append(f"{tag}: reissue from {e['from']} by {e['actor']['kind']} is not allowed")
                if e["attempt"] != last["attempt"] + 1 or e["revision"] < last["revision"]:
                    errs.append(f"{tag}: a reissue increments attempt and never lowers revision")
                if (e["revision"] == last["revision"]) != (e["card"] == last["card"]):
                    errs.append(f"{tag}: the card digest changes exactly when the revision changes")
            elif not segment:
                errs.append(f"{tag}: revision/attempt/card differ from the current segment without a reissue")
        if not reissue(e, last):
            kinds = TRANSITIONS.get((e["from"], e["to"]))
            if kinds is None or e["actor"]["kind"] not in kinds:
                errs.append(f"{tag}: transition {e['from']} -> {e['to']} by {e['actor']['kind']} is not allowed")
        if e["to"] == "blocked":
            if e.get("resume_to") != e["from"]:
                errs.append(f"{tag}: resume_to must record the state blocked from ({e['from']})")
            resume = e.get("resume_to")
        if e["from"] == "blocked" and e["to"] in ("issued", "acknowledged", "in_progress") and not reissue(e, last):
            if e["to"] != resume:
                errs.append(f"{tag}: unblock must return to {resume}, not {e['to']}")
        key = (e["task_id"], e["revision"], e["attempt"], e["actor"]["id"], e["request_key"])
        if key in seen_requests:
            errs.append(f"{tag}: request key {e['request_key']!r} already produced seq {seen_requests[key]} (replay returns that receipt, it never appends)")
        seen_requests[key] = e["seq"]
        last = e
    return errs


def authorize(seat_rec, verb, card=None, target_task=None):
    """Reference decision for one call. `card` is the authoritative current card the call claims; `target_task` is the
    current authoritative record of the task being accepted/read: {task_id, revision, attempt, receipt, deliverer_seat}."""
    if verb not in VERBS[seat_rec["role"]] or verb not in seat_rec["allowed_verbs"]:
        return "deny: verb outside role/seat"
    if verb in SEAT_SCOPED:
        return "allow (own projection only)"
    if card is None:
        return "deny: card-scoped verb without a card"
    if verb == "task.abandon":                          # D3 §5: the issuer, not the assignee, abandons a card
        return "allow" if card["issued_by"] == seat_rec["seat_id"] else "deny: only the card's issuer can abandon it"
    if card["seat_id"] != seat_rec["seat_id"] or card["role"] != seat_rec["role"]:
        return "deny: the card is not assigned to this seat"
    if verb not in card["allowed_verbs"]:
        return "deny: verb outside the card"
    if verb in ACCEPT:
        if card["deliverable"] != "acceptance_decision" or target_task is None:
            return "deny: acceptance needs an acceptance card and its target"
        t = card["target"]
        if any(t[k] != target_task[k] for k in ("task_id", "revision", "attempt", "receipt", "deliverer_seat")):
            return "deny: the acceptance card targets another task, version or delivery"
        if seat_rec["seat_id"] == target_task["deliverer_seat"]:
            return "deny: the deliverer cannot accept its own delivery"
    return "allow"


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


DEV_DIMENSIONS = ("dev_runs", "cpu_seconds", "wall_seconds")


def reservation(card):
    """What issuing this card reserves from its seat (D3 v0.5.1 §6): only the dimensions its verbs can consume.
    Development dimensions are reserved only when the card grants dev.run; max_turns and tokens always."""
    b = card["budget"]; has_dev = "dev.run" in card["allowed_verbs"]
    out = {k: (b[k] if has_dev else 0) for k in DEV_DIMENSIONS}
    out["max_turns"] = b["max_turns"]; out["tokens"] = b["tokens"]["limit"]
    return out


def fits(seat_rec, cards):
    """Can these cards be reserved together from the seat's totals?"""
    total = {k: sum(reservation(c)[k] for c in cards) for k in DEV_DIMENSIONS + ("max_turns", "tokens")}
    cap = dict(seat_rec["budget"]); cap["tokens"] = seat_rec["budget"]["tokens"]["limit"]
    return all(total[k] <= cap[k] for k in total), total


def card_cross_errors(card, seats):
    s = seats.get(card["seat_id"])
    if s is None:
        return ["the card names an unknown seat"]
    errs = []
    if s["role"] != card["role"]:
        errs.append("card role differs from the seat's role")
    if not set(card["allowed_verbs"]) <= set(s["allowed_verbs"]):
        errs.append("card grants verbs the seat does not hold")
    if card["budget"]["tokens"]["enforcement"] == "hard" and ADAPTERS[s["adapter"]]["metering"] != "gateway":
        errs.append("hard token budget on a seat without gateway metering")
    if not set(RECEIPT_VERBS[card["deliverable"]]) & set(card["allowed_verbs"]):
        errs.append(f"the card cannot produce its deliverable ({card['deliverable']}) receipt")
    return errs


# ------------------------------------------------------------------------------------------------ write + check
S = {"seat-v2": seat, "task-card-v2": task, "agent-adapter-v2": adapter, "task-event-v1": event}
(D / "schemas").mkdir(exist_ok=True)
for n, s in S.items():
    Draft202012Validator.check_schema(s)
    (D / "schemas" / f"{n}.schema.json").write_text(json.dumps(s, indent=2, ensure_ascii=False) + "\n")
(D / "verbs.json").write_text(json.dumps({"seat_scoped": SEAT_SCOPED, "by_role": VERBS, "receipt_verbs": RECEIPT_VERBS}, indent=2) + "\n")
V = {s["properties"]["schema"]["const"]: Draft202012Validator(s) for s in S.values()}

dig = lambda o: "sha256:" + hashlib.sha256(json.dumps(o, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
BUD = {"dev_runs": 60, "cpu_seconds": 3600, "wall_seconds": 7200, "max_turns": 200}
# Seats are totals that several concurrent cards reserve from (D3 v0.5.1 §6): room for at least two cards.
SEAT_BUD = {"dev_runs": 200, "cpu_seconds": 14400, "wall_seconds": 28800, "max_turns": 1000}
ALG_VERBS = [v for v in VERBS["algorithm"]]
AGY_SETTINGS = {"agentMode": "", "toolPermission": "request-review", "artifactReviewPolicy": "always-proceed",
                "allowNonWorkspaceAccess": False, "disableSlashCommands": True,
                "permissions": {"allow": ["command(lab)"], "deny": ["read_url(*)", "execute_url(*)", "mcp(*)"]}}
AGY_TURN = ("stdin frames {\"event\":\"user\",\"message\":{\"content\":...}}; stdout init -> step_update* -> one result per turn; "
            "success = result.status SUCCESS and no result.denied_actions (a denied tool still reports SUCCESS, rc 0); "
            "rc 1 frame/arg error, 2 flag error, 3 backend error, EOF = unknown; usage and num_turns are session-cumulative")
AGY_HOOKS = [{"capability": "web_search", "enforced_by": "hooks"}, {"capability": "subagents", "enforced_by": "hooks"},
             {"capability": "persistent_schedule", "enforced_by": "hooks"}, {"capability": "mcp_nonessential", "enforced_by": "settings"},
             {"capability": "slash_commands", "enforced_by": "cli_flag"}]
AGY_PREFLIGHT = ["$HOME/.gemini/config/hooks.json PreToolUse denies search_web, define_subagent, invoke_subagent, schedule (digest pinned)",
                 "$HOME/.gemini/config/mcp_config.json has no non-essential servers",
                 "one negative probe per disabled capability fails before the seat receives work"]
EX = {
    "adapter-agy.json": {"schema": "lab/agent-adapter@2", "name": "agy", "runtime_compat": ["macos_host"], "auth_mode": "oauth_native",
        "gateway_compatible": False, "model_flag": "--model", "metering": "self_report",
        "modes": {"preferred": "protocol",
                  "protocol": {"kind": "stream_json", "argv": ["agy", "--disable-slash-commands", "--settings", "{seat_settings}", "--model", "{model}",
                                                               "--input-format", "stream-json", "--output-format", "stream-json"],
                               "turn_boundary": AGY_TURN, "verified": "agy 1.5.16, Darwin arm64 (R17, agy)"},
                  "tui_fallback": {"argv": ["agy"], "delivery": "inbox_only"}},
        "unattended": {"flags": ["--disable-slash-commands", "--settings"], "isolation_env": ["HOME"], "home_policy": "persistent_dedicated",
                       "disabled_capabilities": AGY_HOOKS, "settings_template": AGY_SETTINGS, "preflight": AGY_PREFLIGHT},
        "limits": ["the installed binary is macOS arm64: it cannot be mounted into the linux/arm64 container",
                   "OAuth: an empty temporary HOME blocks forever on a login URL; the seat OS user logs in once, interactively",
                   "--settings silently ignores tool names it does not know: web_search, subagents and schedule are disabled only by hooks",
                   "reactive wakeup: an idle-looking TUI may be awaiting a background callback (hooks Stop fullyIdle can confirm)"]},
    "adapter-agy-gemini-api.json": {"schema": "lab/agent-adapter@2", "name": "agy-gemini-api", "runtime_compat": ["macos_host", "linux_container"],
        "auth_mode": "api_key", "gateway_compatible": True, "model_flag": "--model", "metering": "gateway",
        "modes": {"preferred": "protocol",
                  "protocol": {"kind": "stream_json", "argv": ["agy", "--disable-slash-commands", "--settings", "{seat_settings}", "--model", "{model}",
                                                               "--input-format", "stream-json", "--output-format", "stream-json"],
                               "turn_boundary": AGY_TURN, "verified": "agy 1.5.16 against a loopback Gemini SSE gateway (R17, agy); Linux install to verify"},
                  "tui_fallback": {"argv": ["agy"], "delivery": "inbox_only"}},
        "unattended": {"flags": ["--disable-slash-commands", "--settings"], "isolation_env": ["HOME", "GEMINI_API_KEY", "GOOGLE_GEMINI_BASE_URL"],
                       "home_policy": "ephemeral", "disabled_capabilities": AGY_HOOKS,
                       "settings_template": dict(AGY_SETTINGS, modelProvider="gemini"), "preflight": AGY_PREFLIGHT},
        "limits": ["Linux executability of the official installer still to be verified inside the solver-side image"]},
    "adapter-claude-code.json": {"schema": "lab/agent-adapter@2", "name": "claude-code", "runtime_compat": ["linux_container", "macos_host"],
        "auth_mode": "api_key", "gateway_compatible": True, "model_flag": "--model", "metering": "gateway",
        "modes": {"preferred": "protocol",
                  "protocol": {"kind": "stream_json", "argv": ["claude", "-p", "--disable-slash-commands", "--strict-mcp-config", "--settings", "{seat_settings}",
                                                               "--model", "{model}", "--input-format", "stream-json", "--output-format", "stream-json"],
                               "turn_boundary": "stream-json result event", "verified": "Claude Code 2.1.332 flags (Claude); runtime events to verify on the seat"},
                  "tui_fallback": {"argv": ["claude"], "delivery": "inbox_only"}},
        "unattended": {"flags": ["--disable-slash-commands", "--strict-mcp-config", "--settings"], "isolation_env": ["HOME", "CLAUDE_CONFIG_DIR"],
                       "home_policy": "ephemeral",
                       "disabled_capabilities": [{"capability": "web_search", "enforced_by": "settings"}, {"capability": "mcp_nonessential", "enforced_by": "cli_flag"},
                                                 {"capability": "slash_commands", "enforced_by": "cli_flag"}],
                       "preflight": ["one negative probe per disabled capability fails before the seat receives work"]},
        "limits": ["web tools are disabled through settings, not by the network (container seats also lose the network)"]},
    "adapter-codex.json": {"schema": "lab/agent-adapter@2", "name": "codex", "runtime_compat": ["linux_container", "macos_host"],
        "auth_mode": "api_key", "gateway_compatible": True, "model_flag": "--model", "metering": "gateway",
        "modes": {"preferred": "protocol",
                  "protocol": {"kind": "headless_single_turn",
                               "argv": ["codex", "--no-daemon", "-a", "never", "exec", "--strict-config", "--json", "--ephemeral",
                                        "--skip-git-repo-check", "--sandbox", "workspace-write", "--model", "{model}", "-C", "{workdir}", "-"],
                               "turn_boundary": "turn.completed and exit 0 = success; turn.failed and exit 1 = failure; anything else = unknown",
                               "verified": "codex-cli 0.171.0, Darwin arm64, loopback Responses gateway (R15, Codex)"},
                  "tui_fallback": {"argv": ["codex"], "delivery": "inbox_only"}},
        "unattended": {"flags": ["-a", "never", "--strict-config", "--ephemeral"], "isolation_env": ["HOME", "CODEX_HOME", "XDG_CONFIG_HOME"],
                       "home_policy": "ephemeral",
                       "disabled_capabilities": [{"capability": "web_search", "enforced_by": "settings"}, {"capability": "mcp_nonessential", "enforced_by": "settings"},
                                                 {"capability": "subagents", "enforced_by": "settings"}],
                       "preflight": ["CODEX_HOME config pins web_search=disabled, agents.enabled=false, no MCP; one negative probe per capability"]},
        "limits": ["-a is a top-level option and must precede exec", "--ephemeral still leaves logs/state in CODEX_HOME: clean per seat",
                   "Linux arm64 executability and gateway token metering still to be verified on the target seat"]},
}
SEATS = {
    "seat-algorithm-container.json": {"schema": "lab/seat@2", "seat_id": "seat-alg-1", "role": "algorithm", "adapter": "claude-code",
        "model": "claude-sonnet-5-5", "side": "container", "generation": 1, "endpoint": "/run/lab/seats/seat-alg-1.sock",
        "workspace": "/work", "inbox": "/inbox", "budget": dict(SEAT_BUD, tokens={"limit": 2000000, "enforcement": "hard"}),
        "allowed_verbs": ALG_VERBS, "approval": "A-0001"},
    "seat-algorithm-host-restricted.json": {"schema": "lab/seat@2", "seat_id": "seat-alg-2", "role": "algorithm", "adapter": "agy",
        "model": "gemini-4-neon", "side": "host_restricted", "os_user": "lab-seat-alg-2", "generation": 1,
        "endpoint": "/var/lab/seats/seat-alg-2.sock", "workspace": "/Users/lab-seat-alg-2/work", "inbox": "/Users/lab-seat-alg-2/inbox",
        "budget": dict(SEAT_BUD, tokens={"limit": 2000000, "enforcement": "advisory"}), "allowed_verbs": ALG_VERBS, "approval": "A-0002"},
    "seat-auditor-1.json": {"schema": "lab/seat@2", "seat_id": "seat-aud-1", "role": "auditor", "adapter": "codex", "model": "gpt-6.2-astra",
        "side": "host", "generation": 1, "endpoint": "/var/lab/seats/seat-aud-1.sock", "workspace": "/var/lab/seats/aud-1/work",
        "inbox": "/var/lab/seats/aud-1/inbox", "budget": dict(SEAT_BUD, dev_runs=0, tokens={"limit": 500000, "enforcement": "hard"}),
        "allowed_verbs": VERBS["auditor"], "approval": "A-0003"},
    "seat-auditor-2.json": {"schema": "lab/seat@2", "seat_id": "seat-aud-2", "role": "auditor", "adapter": "codex", "model": "gpt-6.2-astra",
        "side": "host", "generation": 1, "endpoint": "/var/lab/seats/seat-aud-2.sock", "workspace": "/var/lab/seats/aud-2/work",
        "inbox": "/var/lab/seats/aud-2/inbox", "budget": dict(SEAT_BUD, dev_runs=0, tokens={"limit": 500000, "enforcement": "hard"}),
        "allowed_verbs": VERBS["auditor"], "approval": "A-0004"},
    "seat-pi-1.json": {"schema": "lab/seat@2", "seat_id": "seat-pi-1", "role": "pi", "adapter": "claude-code", "model": "claude-opus-5-5",
        "side": "host", "generation": 1, "endpoint": "/var/lab/seats/seat-pi-1.sock", "workspace": "/var/lab/seats/pi-1/work",
        "inbox": "/var/lab/seats/pi-1/inbox", "budget": dict(SEAT_BUD, dev_runs=0, tokens={"limit": 500000, "enforcement": "hard"}),
        "allowed_verbs": VERBS["pi"], "approval": "A-0005"},
}
EX.update(SEATS)
WORK = {"schema": "lab/task-card@2", "task_id": "T-H1", "revision": 1, "attempt": 1, "seat_id": "seat-alg-1", "role": "algorithm", "hypothesis": "H1",
        "goal": "Replace LRT+OB initialisation with a DP batching initialiser and keep every other BGA component fixed.",
        "inputs": [{"kind": "package", "digest": "sha256:" + "a" * 64}, {"kind": "dataset", "digest": "sha256:" + "b" * 64}],
        "allowed_verbs": ["task.show", "task.ack", "task.start", "task.block", "task.unblock", "task.done", "input.list", "input.path",
                          "dev.run", "dev.result", "dev.logs", "freeze"],
        "budget": dict(BUD, tokens={"limit": 500000, "enforcement": "hard"}), "deliverable": "freeze_receipt",
        "acceptance": {"machine_checks": [{"checker_id": "ding-m0-ref", "version": "v3.1.1", "object": "final_freeze",
                                           "predicate": "all_required_verdicts_valid", "threshold": True}],
                       "human_criteria": ["only the initialiser differs from the baseline BGA (diff reviewed)"]},
        "deadline_utc_ms": 1795700000000, "prohibitions": ["do not read or modify spec/, packages/, or the referee"], "issued_by": "seat-pi-1"}
RECEIPT = "sha256:" + "c" * 64
REVIEW = {"schema": "lab/task-card@2", "task_id": "R-T-H1", "revision": 1, "attempt": 1, "seat_id": "seat-aud-1", "role": "auditor", "hypothesis": "H1",
          "goal": "Accept or reject the freeze delivered for T-H1 (revision 1, attempt 1).", "inputs": [],
          "allowed_verbs": ["task.show", "task.ack", "task.start", "task.done", "deliverable.read", "task.accept", "task.reject"],
          "budget": dict(BUD, dev_runs=0, tokens={"limit": 100000, "enforcement": "hard"}), "deliverable": "acceptance_decision",
          "target": {"task_id": "T-H1", "revision": 1, "attempt": 1, "receipt": RECEIPT, "deliverer_seat": "seat-alg-1"},
          "acceptance": {"machine_checks": [{"checker_id": "lab-receipt", "version": "1", "object": "review", "predicate": "review_signed_by_other_principal", "threshold": None}],
                         "human_criteria": []},
          "deadline_utc_ms": 1795700000000, "prohibitions": [], "issued_by": "seat-pi-1"}
EX["task-card-example.json"] = WORK
EX["task-card-acceptance-example.json"] = REVIEW


def ev(seq, frm, to, kind, actor, key, revision=1, attempt=1, card=None, evidence=None, **kw):
    e = {"schema": "lab/task-event@1", "task_id": "T-H1", "revision": revision, "attempt": attempt, "card": card or dig(WORK), "seq": seq,
         "from": frm, "to": to, "actor": {"kind": kind, "id": actor, "generation": 0 if kind == "service" else 1},
         "request_key": key, "params": dig({"k": key}), "service_ms": 1795600000000 + seq * 1000, "evidence": evidence}
    e.update(kw)
    return e


CARD2 = dig(dict(WORK, revision=2, goal=WORK["goal"] + " Use the extended decoder."))
CHAIN = [ev(1, None, "issued", "service", "lab-daemon", "issue/1"),
         ev(2, "issued", "acknowledged", "seat", "seat-alg-1", "ack-1"),
         ev(3, "acknowledged", "in_progress", "seat", "seat-alg-1", "start-1"),
         ev(4, "in_progress", "blocked", "seat", "seat-alg-1", "block-1", resume_to="in_progress", reason="dev catalog unreachable"),
         ev(5, "blocked", "in_progress", "seat", "seat-alg-1", "unblock-1"),
         ev(6, "in_progress", "budget_exhausted", "service", "lab-daemon", "budget/6"),
         ev(7, "budget_exhausted", "issued", "service", "lab-daemon", "reissue/2", revision=2, attempt=2, card=CARD2),
         ev(8, "issued", "acknowledged", "seat", "seat-alg-1", "ack-1", revision=2, attempt=2, card=CARD2),   # same key, new segment: fine
         ev(9, "acknowledged", "in_progress", "seat", "seat-alg-1", "start-2", revision=2, attempt=2, card=CARD2),
         ev(10, "in_progress", "delivered", "service", "lab-daemon", "deliver/10", revision=2, attempt=2, card=CARD2, evidence=RECEIPT),
         ev(11, "delivered", "accepted", "seat", "seat-aud-1", "accept-1", revision=2, attempt=2, card=CARD2, evidence="sha256:" + "d" * 64)]
EX["task-events-example.json"] = CHAIN
EX["task-events-abandon-after-exhaustion.json"] = CHAIN[:6] + [
    ev(7, "budget_exhausted", "abandoned", "seat", "seat-pi-1", "abandon-1", reason="hypothesis withdrawn")]
EX["task-events-unblock-unacknowledged.json"] = [
    CHAIN[0], ev(2, "issued", "blocked", "seat", "seat-alg-1", "b-1", resume_to="issued", reason="inputs not mounted yet"),
    ev(3, "blocked", "issued", "seat", "seat-alg-1", "u-1"), ev(4, "issued", "acknowledged", "seat", "seat-alg-1", "ack-1")]

ADAPTERS = {o["name"]: o for o in EX.values() if isinstance(o, dict) and o.get("schema") == "lab/agent-adapter@2"}
SEAT_BY_ID = {o["seat_id"]: o for o in SEATS.values()}
CARDS = {c["task_id"]: c for c in (WORK, REVIEW)}

NEG = {  # each must be rejected, by schema or by a cross-file rule
    "algorithm seat on the trusted host side": ("schema", dict(SEATS["seat-algorithm-container.json"], side="host")),
    "pi seat in a container": ("schema", dict(SEATS["seat-pi-1.json"], side="container")),
    "host_restricted seat without os_user": ("schema", {k: v for k, v in SEATS["seat-algorithm-host-restricted.json"].items() if k != "os_user"}),
    "seat holding a verb outside its role": ("schema", dict(SEATS["seat-algorithm-container.json"], allowed_verbs=["task.show", "task.accept"])),
    "task card granting a verb outside the role": ("schema", dict(WORK, allowed_verbs=["task.show", "compare.sign"])),
    "task card without seat_id": ("schema", {k: v for k, v in WORK.items() if k != "seat_id"}),
    "acceptance with no criteria at all": ("schema", dict(WORK, acceptance={"machine_checks": [], "human_criteria": []})),
    "objective_at_most with a boolean threshold (R15)": ("schema", dict(WORK, acceptance={"machine_checks": [dict(WORK["acceptance"]["machine_checks"][0], predicate="objective_at_most", threshold=True)], "human_criteria": []})),
    "acceptance card without a target": ("schema", {k: v for k, v in REVIEW.items() if k != "target"}),
    "acceptance card for an algorithm seat": ("schema", dict(REVIEW, role="algorithm", allowed_verbs=["task.show"])),
    "work card carrying a target": ("schema", dict(WORK, target=REVIEW["target"])),
    "blocked event without resume_to": ("schema", {k: v for k, v in CHAIN[3].items() if k != "resume_to"}),
    "oauth_native adapter claiming gateway compatibility": ("schema", dict(EX["adapter-agy.json"], gateway_compatible=True)),
    "oauth_native adapter with an ephemeral HOME (hangs on login, R17)": ("schema", dict(EX["adapter-agy.json"], unattended=dict(EX["adapter-agy.json"]["unattended"], home_policy="ephemeral"))),
    "disabled capability without an enforcement mechanism (R17)": ("schema", dict(EX["adapter-agy.json"], unattended=dict(EX["adapter-agy.json"]["unattended"], disabled_capabilities=["web_search"]))),
    "adapter preferring protocol mode without describing it": ("schema", dict(EX["adapter-agy.json"], modes={"preferred": "protocol", "tui_fallback": {"argv": ["agy"], "delivery": "inbox_only"}})),
    "container seat on an adapter that cannot run in Linux": ("cross", dict(SEATS["seat-algorithm-container.json"], adapter="agy")),
    "hard token budget on a self_report seat": ("cross", dict(SEATS["seat-algorithm-host-restricted.json"], budget=dict(BUD, tokens={"limit": 1, "enforcement": "hard"}))),
    "card whose role differs from its seat (R15)": ("card", dict(WORK, seat_id="seat-aud-1")),
    "card with a hard token budget on a self_report seat (R15)": ("card", dict(WORK, seat_id="seat-alg-2")),
    "card that cannot produce its deliverable receipt": ("card", dict(WORK, allowed_verbs=["task.show", "task.ack", "dev.run"])),
}
EVNEG = {  # R15's three histories + segment rules
    "chain starting mid-way at seq 9 delivered -> accepted (R15)": [dict(CHAIN[10], seq=9)],
    "unblock to issued claiming a new attempt without the service (not a reissue)": [CHAIN[0], ev(2, "issued", "blocked", "seat", "seat-alg-1", "b", resume_to="issued"),
                                                                     ev(3, "blocked", "issued", "seat", "seat-alg-1", "u", attempt=2)],
    "issued -> blocked -> in_progress without acknowledgement (R15)": [CHAIN[0], ev(2, "issued", "blocked", "seat", "seat-alg-1", "b", resume_to="issued"),
                                                                     ev(3, "blocked", "in_progress", "seat", "seat-alg-1", "u")],
    "start reusing the ack's request key (R15)": [CHAIN[0], CHAIN[1], ev(3, "acknowledged", "in_progress", "seat", "seat-alg-1", "ack-1")],
    "revision changed without a reissue": CHAIN[:3] + [ev(4, "in_progress", "delivered", "service", "lab-daemon", "d", revision=2, card=CARD2)],
    "reissue by a seat instead of the service": CHAIN[:6] + [ev(7, "budget_exhausted", "issued", "seat", "seat-alg-1", "r", revision=2, attempt=2, card=CARD2)],
    "reissue from a terminal state": CHAIN + [ev(12, "accepted", "issued", "service", "lab-daemon", "r", revision=3, attempt=3, card="sha256:" + "e" * 64)],
    "new revision keeping the old card digest": CHAIN[:6] + [ev(7, "budget_exhausted", "issued", "service", "lab-daemon", "r", revision=2, attempt=2)],
}
TARGET_NOW = {"task_id": "T-H1", "revision": 1, "attempt": 1, "receipt": RECEIPT, "deliverer_seat": "seat-alg-1"}
AUTHZ = [  # (case, seat, verb, card, target, expected prefix)
    ("designated auditor accepts the targeted delivery", "seat-aud-1", "task.accept", REVIEW, TARGET_NOW, "allow"),
    ("designated auditor reads the targeted delivery", "seat-aud-1", "deliverable.read", REVIEW, TARGET_NOW, "allow"),
    ("another auditor cannot use the card of seat-aud-1", "seat-aud-2", "task.accept", REVIEW, TARGET_NOW, "deny"),
    ("another auditor cannot read it by role alone", "seat-aud-2", "deliverable.read", None, TARGET_NOW, "deny"),
    ("the deliverer has no acceptance verb", "seat-alg-1", "task.accept", WORK, TARGET_NOW, "deny"),
    ("a pi cannot accept its own delivery even with an acceptance card", "seat-pi-1", "task.accept",
     dict(REVIEW, seat_id="seat-pi-1", role="pi", target=dict(TARGET_NOW, deliverer_seat="seat-pi-1")), dict(TARGET_NOW, deliverer_seat="seat-pi-1"), "deny"),
    ("a stale acceptance card does not cover a newer delivery", "seat-aud-1", "task.accept", REVIEW, dict(TARGET_NOW, revision=2, attempt=2), "deny"),
    ("the assignee works inside its card", "seat-alg-1", "dev.run", WORK, None, "allow"),
    ("a card-scoped verb without a card is refused", "seat-alg-1", "dev.run", None, None, "deny"),
    ("seat-scoped listing needs no card", "seat-alg-2", "task.list", None, None, "allow"),
    ("the issuing pi abandons its card", "seat-pi-1", "task.abandon", WORK, None, "allow"),
    ("an auditor cannot abandon (verb outside role)", "seat-aud-1", "task.abandon", WORK, None, "deny"),
    ("the assignee cannot abandon its own card", "seat-alg-1", "task.abandon", WORK, None, "deny"),
]

bad = 0
(D / "examples").mkdir(exist_ok=True)
for old in (D / "examples").glob("*.json"):
    if old.name not in EX:
        old.unlink()
for fn, o in EX.items():
    (D / "examples" / fn).write_text(json.dumps(o, indent=2, ensure_ascii=False) + "\n")
    recs = o if isinstance(o, list) else [o]
    errs = [e.message for r in recs for e in V[r["schema"]].iter_errors(r)]
    if not errs and isinstance(o, dict) and o["schema"] == "lab/seat@2":
        errs = cross_errors(o)
    if not errs and isinstance(o, dict) and o["schema"] == "lab/task-card@2":
        errs = card_cross_errors(o, SEAT_BY_ID)
    if not errs and isinstance(o, list):
        errs = events_errors(o)
    bad += bool(errs)
    print(("OK  " if not errs else "BAD ") + fn + ("" if not errs else f": {errs[0]}"))
for name, (how, o) in NEG.items():
    if how == "schema":
        rejected = bool(list(V[o["schema"]].iter_errors(o)))
    elif how == "cross":
        rejected = bool(cross_errors(o))
    else:
        rejected = bool(list(V[o["schema"]].iter_errors(o))) or bool(card_cross_errors(o, SEAT_BY_ID))
    bad += not rejected
    print(("OK  " if rejected else "BAD ") + f"rejected ({how}): {name}")
for name, chain in EVNEG.items():
    errs = [e.message for r in chain for e in V["lab/task-event@1"].iter_errors(r)] or events_errors(chain)
    bad += not errs
    print(("OK  " if errs else "BAD ") + f"rejected (events): {name}")
for label, sid, cards, want in [
        ("two concurrent work cards fit in the example algorithm seat", "seat-alg-1", [WORK, dict(WORK, task_id="T-H1b")], True),
        ("two concurrent acceptance cards fit in the example auditor seat", "seat-aud-1", [REVIEW, dict(REVIEW, task_id="R-T-H1b")], True),
        ("a pi report card without dev.run reserves no dev budget even if it declares some", "seat-pi-1",
         [dict(WORK, seat_id="seat-pi-1", role="pi", deliverable="report", allowed_verbs=["task.show", "report.submit", "task.done"])], True),
        ("six concurrent work cards exceed the example seat's turns", "seat-alg-1", [dict(WORK, task_id=f"T{i}") for i in range(6)], False)]:
    ok_fit, total = fits(SEAT_BY_ID[sid], cards)
    good = ok_fit == want; bad += not good
    print(("OK  " if good else "BAD ") + f"reservation: {label} -> {'fits' if ok_fit else 'does not fit'} {total}")
for case, sid, verb, card, tgt, want in AUTHZ:
    got = authorize(SEAT_BY_ID[sid], verb, card, tgt)
    ok = got.startswith(want)
    bad += not ok
    print(("OK  " if ok else "BAD ") + f"authorize: {case} -> {got}")
sys.exit(1 if bad else 0)
