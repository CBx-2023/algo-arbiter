"""Generate draft D3 schemas (task-card@1, agent-adapter@1, seat@1) and validate the bundled examples.
Run: <python-with-jsonschema> -IB make_d3.py"""
import json, sys
from pathlib import Path
from jsonschema import Draft202012Validator
D = Path(__file__).resolve().parent
IDP = "^[A-Za-z][A-Za-z0-9_.-]{0,63}(?![\\s\\S])"
ID = {"type": "string", "pattern": IDP}; DIG = {"type": "string", "pattern": "^sha256:[0-9a-f]{64}(?![\\s\\S])"}
ROLES = ["pi", "modeler", "algorithm", "baseline", "auditor", "scout", "writer"]
VERBS = {"pi": ["task.show", "task.list", "task.ack", "task.block", "hypothesis.new", "dispatch.variants", "prereg.draft", "prereg.submit", "board"],
         "modeler": ["task.show", "task.list", "task.ack", "task.block", "package.propose"],
         "algorithm": ["task.show", "task.list", "task.ack", "task.block", "dev.run", "freeze"],
         "baseline": ["task.show", "task.list", "task.ack", "task.block", "dev.run", "freeze"],
         "auditor": ["task.show", "task.list", "task.ack", "task.block", "package.review", "prereg.review", "compare.sign", "board"],
         "scout": ["task.show", "task.list", "task.ack", "task.block"],
         "writer": ["task.show", "task.list", "task.ack", "task.block", "report.render", "board"]}
ALL = sorted({v for vs in VERBS.values() for v in vs})
def obj(req, props, **kw):
    o = {"type": "object", "additionalProperties": False, "required": req, "properties": props}; o.update(kw); return o
BUDGET = obj(["tokens", "dev_runs", "cpu_seconds", "wall_seconds"], {k: {"type": "integer", "minimum": 0} for k in ("tokens", "dev_runs", "cpu_seconds", "wall_seconds")})
task = {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": "urn:sapper-lab:lab:task-card:1", "title": "Task card v1 (draft)",
  **obj(["schema", "task_id", "hypothesis", "role", "goal", "inputs", "allowed_verbs", "budget", "deliverable", "acceptance", "deadline_utc_ms", "prohibitions", "issued_by"], {
    "schema": {"const": "lab/task-card@1"}, "task_id": ID, "hypothesis": {"anyOf": [ID, {"type": "null"}]}, "role": {"enum": ROLES},
    "goal": {"type": "string", "minLength": 1, "maxLength": 500},
    "inputs": {"type": "array", "items": obj(["kind", "digest"], {"kind": {"enum": ["package", "rules", "dataset", "artifact", "document"]}, "digest": DIG})},
    "allowed_verbs": {"type": "array", "uniqueItems": True, "items": {"enum": ALL}}, "budget": BUDGET,
    "deliverable": {"enum": ["freeze_receipt", "report", "review"]},
    "acceptance": {"type": "array", "minItems": 1, "items": obj(["check", "expect"], {"check": {"type": "string", "maxLength": 300}, "expect": {"type": "string", "maxLength": 300}})},
    "deadline_utc_ms": {"type": "integer", "minimum": 0}, "prohibitions": {"type": "array", "items": {"type": "string", "maxLength": 300}}, "issued_by": ID})}
adapter = {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": "urn:sapper-lab:lab:agent-adapter:1", "title": "Agent adapter v1 (draft)",
  **obj(["schema", "name", "launch", "ready", "deliver", "completion", "model", "metering", "limits"], {
    "schema": {"const": "lab/agent-adapter@1"}, "name": ID,
    "launch": obj(["interactive"], {"interactive": {"type": "array", "minItems": 1, "items": {"type": "string"}}, "headless": {"type": "array", "items": {"type": "string"}}}),
    "ready": obj(["prompt_regex", "busy_regex"], {"prompt_regex": {"type": "string"}, "busy_regex": {"type": "string"}}),
    "deliver": obj(["method"], {"method": {"const": "file_and_prompt"}}),
    "completion": obj(["method"], {"method": {"enum": ["hook_emit"]}}),
    "model": obj(["flag"], {"flag": {"type": ["string", "null"]}}),
    "metering": {"enum": ["gateway", "self_report"]}, "limits": {"type": "array", "items": {"type": "string", "maxLength": 300}}})}
seat = {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": "urn:sapper-lab:lab:seat:1", "title": "Seat v1 (draft)",
  **obj(["schema", "seat_id", "role", "adapter", "model", "side", "workspace", "budget", "inbox"], {
    "schema": {"const": "lab/seat@1"}, "seat_id": ID, "role": {"enum": ROLES}, "adapter": ID, "model": {"type": "string", "maxLength": 100},
    "side": {"enum": ["host", "container"]}, "workspace": {"type": "string", "maxLength": 300}, "budget": BUDGET, "inbox": {"type": "string", "maxLength": 300}},
    allOf=[{"if": {"properties": {"role": {"enum": ["algorithm", "baseline", "scout"]}}}, "then": {"properties": {"side": {"const": "container"}}}}])}
(D / "schemas").mkdir(exist_ok=True)
for n, s in (("task-card-v1", task), ("agent-adapter-v1", adapter), ("seat-v1", seat)):
    Draft202012Validator.check_schema(s); (D / "schemas" / f"{n}.schema.json").write_text(json.dumps(s, indent=2, ensure_ascii=False) + "\n")
(D / "verbs.json").write_text(json.dumps(VERBS, indent=2) + "\n")
EX = {
 "adapter-codex.json": {"schema": "lab/agent-adapter@1", "name": "codex", "launch": {"interactive": ["codex"], "headless": ["codex", "exec"]},
   "ready": {"prompt_regex": "Ask Codex to do anything", "busy_regex": "Working \\(|esc to interrupt"}, "deliver": {"method": "file_and_prompt"},
   "completion": {"method": "hook_emit"}, "model": {"flag": "--model"}, "metering": "self_report",
   "limits": ["needs an approval mode that allows writing its worktree", "a scrolled transcript view changes the footer; wait for 'for agents'"]},
 "adapter-agy.json": {"schema": "lab/agent-adapter@1", "name": "agy", "launch": {"interactive": ["agy"]},
   "ready": {"prompt_regex": "\\? for shortcuts", "busy_regex": "esc to cancel"}, "deliver": {"method": "file_and_prompt"},
   "completion": {"method": "hook_emit"}, "model": {"flag": None}, "metering": "self_report", "limits": ["auto mode approves edits and safe commands only"]},
 "adapter-claude-code.json": {"schema": "lab/agent-adapter@1", "name": "claude-code", "launch": {"interactive": ["claude"], "headless": ["claude", "-p"]},
   "ready": {"prompt_regex": "^> ", "busy_regex": "esc to interrupt"}, "deliver": {"method": "file_and_prompt"},
   "completion": {"method": "hook_emit"}, "model": {"flag": "--model"}, "metering": "self_report", "limits": []},
 "seat-algorithm-1.json": {"schema": "lab/seat@1", "seat_id": "seat-alg-1", "role": "algorithm", "adapter": "codex", "model": "gpt-6.2-astra",
   "side": "container", "workspace": "/work", "budget": {"tokens": 2000000, "dev_runs": 200, "cpu_seconds": 7200, "wall_seconds": 14400}, "inbox": "/inbox"},
 "task-card-example.json": {"schema": "lab/task-card@1", "task_id": "T-H1-v1", "hypothesis": "H1", "role": "algorithm",
   "goal": "Replace LRT+OB initialisation with a DP batching initialiser and keep every other BGA component fixed.",
   "inputs": [{"kind": "package", "digest": "sha256:" + "a" * 64}, {"kind": "dataset", "digest": "sha256:" + "b" * 64}],
   "allowed_verbs": ["task.show", "task.ack", "task.block", "dev.run", "freeze"], "budget": {"tokens": 500000, "dev_runs": 60, "cpu_seconds": 3600, "wall_seconds": 7200},
   "deliverable": "freeze_receipt", "acceptance": [{"check": "every dev-run candidate is judged valid", "expect": "true"}, {"check": "freeze receipt exists", "expect": "artifact digest recorded"}],
   "deadline_utc_ms": 1795700000000, "prohibitions": ["do not read or modify spec/, packages/, or the referee"], "issued_by": "seat-pi-1"}}
V = {s["properties"]["schema"]["const"]: Draft202012Validator(s) for s in (task, adapter, seat)}
bad = 0
(D / "examples").mkdir(exist_ok=True)
for fn, o in EX.items():
    (D / "examples" / fn).write_text(json.dumps(o, indent=2, ensure_ascii=False) + "\n")
    errs = list(V[o["schema"]].iter_errors(o)); bad += bool(errs)
    print(("OK  " if not errs else "BAD ") + fn + ("" if not errs else f": {errs[0].message}"))
tc = EX["task-card-example.json"]; extra = set(tc["allowed_verbs"]) - set(VERBS[tc["role"]])
print(("OK  " if not extra else "BAD ") + f"task card verbs are a subset of the role's verbs {sorted(extra) or ''}"); bad += bool(extra)
s2 = dict(EX["seat-algorithm-1.json"], side="host"); hostalg = not list(V["lab/seat@1"].iter_errors(s2))
print(("OK  " if not hostalg else "BAD ") + "an algorithm seat on the host side is rejected"); bad += hostalg
sys.exit(1 if bad else 0)
