"""Generate the schema-v3 JSON Schemas (Draft 2020-12).  python3 -I make_schemas.py"""
import json
from pathlib import Path

OUT = Path(__file__).resolve().parent / "schemas"
# (?![\s\S]) = true end of string in both ECMA-262 and Python re ('$' also matches before a trailing "\n" in Python)
IDP = "^[A-Za-z][A-Za-z0-9_.-]{0,63}(?![\\s\\S])"
ID = {"type": "string", "pattern": IDP}
TICK = {"type": "integer", "minimum": 0, "maximum": 2147483647}
DIG = {"type": "string", "pattern": "^sha256:[0-9a-f]{64}(?![\\s\\S])"}
NUL = {"type": "null"}
def ref(n): return {"$ref": f"#/$defs/{n}"}
def S(id_, title, body, defs):
    d = {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": id_, "title": title}
    d.update(body); d["$defs"] = defs; return d
def obj(req, props, **extra):
    o = {"type": "object", "additionalProperties": False, "required": req, "properties": props}; o.update(extra); return o
def const_tree(d):  # nested dict of constants -> schema
    if isinstance(d, dict): return obj(list(d), {k: const_tree(v) for k, v in d.items()})
    return {"const": d}

instance = S("urn:sapper-lab:fsp-bpm-lb-t:instance:3", "FSP-BPM&LB&T instance v3",
 obj(["schema", "time_unit", "machines", "robot", "transport", "jobs"], {
   "schema": {"const": "fsp-bpm-lb-t/instance@3"}, "time_unit": {"const": "0.1min"},
   "machines": {"type": "array", "minItems": 2, "maxItems": 64, "items": ref("machine")},
   "robot": obj(["id", "home"], {"id": ref("id"), "home": ref("id")}),
   "transport": obj(["order", "matrix"], {
      "order": {"type": "array", "minItems": 2, "maxItems": 64, "uniqueItems": True, "items": ref("id")},
      "matrix": {"type": "array", "minItems": 2, "maxItems": 64, "items": {"type": "array", "minItems": 2, "maxItems": 64, "items": ref("tick")}}}),
   "jobs": {"type": "array", "minItems": 1, "maxItems": 1000, "items": ref("job")}}),
 {"id": ID, "tick": TICK,
  "machine": {"oneOf": [
     obj(["id", "kind", "capacity_lots"], {"id": ref("id"), "kind": {"const": "buffer"}, "capacity_lots": {"type": "integer", "minimum": 1, "maximum": 100000}}),
     obj(["id", "kind"], {"id": ref("id"), "kind": {"const": "discrete"}}),
     obj(["id", "kind", "capacity", "layout"], {"id": ref("id"), "kind": {"const": "batch"}, "capacity": {"type": "integer", "minimum": 1, "maximum": 10000}, "layout": {"enum": ["cross", "circle"]}})]},
  "job": obj(["id", "qty", "route"], {"id": ref("id"), "qty": {"type": "integer", "minimum": 1, "maximum": 10000},
     "route": {"type": "array", "minItems": 1, "maxItems": 10000, "items": ref("op")}}),
  "op": obj(["id", "machine", "p"], {"id": ref("id"), "machine": ref("id"), "p": ref("tick")})})

RULES_CONST = {
  "co_loading": False, "empty_travel": "ignored",
  "buffer": {"occupancy_unit": "lot", "in_transit_occupies": False, "initial": "all_real_lots_at_buffer_t0"},
  "discrete": {"reservation": "inbound_start_to_outbound_end"},
  "route": {"transport_required": "iff_lot_not_at_op_machine", "self_transport": "forbidden"},
  "unblock": {"to": "buffer", "max_per_op": 1, "after_last_op": "allowed", "when_next_op_at_buffer": "forbidden"},
  "zero_duration": "buffer_ops_only",
  "process": {"start": "at_or_after_arrival", "duration": "exact_p"},
  "completion": "last_route_op_end",
  "objective": {"name": "makespan", "scope": "real_jobs", "unit": "tick", "direction": "min"}}
rules_props = {"schema": {"const": "fsp-bpm-lb-t/rules@3"}, "id": ref("id"), "profile": {"const": "ding-m0"},
               "transport_time": {"enum": ["per_trip", "per_unit_at_batch"]}}
rules_props.update({k: const_tree(v) for k, v in RULES_CONST.items()})
rules_props["batch"] = obj(["duration", "release", "capacity_applies_to", "balance_predicate", "virtual"], {
   "duration": {"const": "max_member_p"}, "release": {"const": "after_all_members_leave"},
   "capacity_applies_to": {"const": "loaded_qty"}, "balance_predicate": {"const": "ding2024_layout"},
   "virtual": obj(["qty", "supply_location", "occupies_buffer", "reuse", "unload", "missing_unload_release"], {
      "qty": {"const": 1}, "supply_location": {"const": "buffer"}, "occupies_buffer": {"const": False}, "reuse": {"const": False},
      "unload": {"enum": ["none", "trip_to_supply"]}, "missing_unload_release": {"const": "never"}})})
rules = S("urn:sapper-lab:fsp-bpm-lb-t:rules:3", "FSP-BPM&LB&T rules v3 (profile ding-m0)", obj(list(rules_props), rules_props), {"id": ID})

TC = {"id": ref("id"), "lot": ref("id"), "from": ref("id"), "to": ref("id"), "start": ref("tick"), "end": ref("tick")}
def T(purpose, link):
    p = dict(TC); p["purpose"] = {"const": purpose}; p[link] = ref("id")
    return obj(["id", "lot", "from", "to", "start", "end", "purpose", link], p)
schedule = S("urn:sapper-lab:fsp-bpm-lb-t:schedule:3", "FSP-BPM&LB&T schedule (solution) v3",
 obj(["schema", "instance", "rules", "transports", "processes", "batches", "virtual_units", "claimed_objective"], {
   "schema": {"const": "fsp-bpm-lb-t/schedule@3"}, "instance": ref("digest"), "rules": ref("digest"),
   "transports": {"type": "array", "maxItems": 1000000, "items": {"oneOf": [T("route", "op"), T("unblock", "after_op"), T("balance_in", "batch"), T("balance_out", "batch")]}},
   "processes": {"type": "array", "maxItems": 1000000, "items": obj(["op", "start", "end"], {"op": ref("id"), "start": ref("tick"), "end": ref("tick"), "batch": ref("id")})},
   "batches": {"type": "array", "maxItems": 1000000, "items": obj(["id", "machine", "ops", "virtual", "start", "end"], {
      "id": ref("id"), "machine": ref("id"), "ops": {"type": "array", "minItems": 1, "uniqueItems": True, "items": ref("id")},
      "virtual": {"type": "array", "uniqueItems": True, "items": ref("id")}, "start": ref("tick"), "end": ref("tick")})},
   "virtual_units": {"type": "array", "maxItems": 1000000, "items": obj(["id", "qty", "batch"], {"id": ref("id"), "qty": {"const": 1}, "batch": ref("id")})},
   "claimed_objective": ref("tick")}),
 {"id": ID, "tick": TICK, "digest": DIG})

REF = obj(["kind", "id"], {"kind": {"enum": ["job", "op", "transport", "batch", "virtual", "machine"]}, "id": ref("id")})
WIN = {"type": "array", "prefixItems": [TICK, {"anyOf": [TICK, NUL]}], "minItems": 2, "maxItems": 2, "items": False}
def viol(code_pat):
    return obj(["code", "refs", "message"], {"code": {"type": "string", "pattern": code_pat}, "resource": ref("id"), "window": WIN,
                                            "refs": {"type": "array", "items": ref("ref")}, "message": {"type": "string", "maxLength": 2000}})
CODE_S, CODE_R, CODE_P = "^S\\.[a-z0-9_]+(?![\\s\\S])", "^R\\.[a-z0-9_]+(?![\\s\\S])", "^(C[0-9]+|B|V)\\.[a-z0-9_]+(?![\\s\\S])"
DIGN = {"anyOf": [ref("digest"), NUL]}
def when(status, props):
    return {"if": {"properties": {"status": {"const": status}}, "required": ["status"]}, "then": {"properties": props}}
verdict = S("urn:sapper-lab:lab:verdict:3", "Referee verdict v3 (one per judged candidate)",
 obj(["schema", "run_id", "attempt", "candidate_seq", "manifest", "instance", "rules", "checker", "schedule_raw", "schedule_canonical",
      "status", "objective", "claimed_objective", "objective_matches_claim", "violations", "receipt"], {
   "schema": {"const": "lab/verdict@3"}, "run_id": ref("id"), "attempt": {"type": "integer", "minimum": 1},
   "candidate_seq": {"anyOf": [{"type": "integer", "minimum": 1}, NUL]},
   "manifest": ref("digest"), "instance": ref("digest"), "rules": ref("digest"), "checker": ref("digest"),
   "schedule_raw": DIGN, "schedule_canonical": DIGN,
   "status": {"enum": ["valid", "infeasible", "invalid_format", "resource_limit", "no_submission"]},
   "objective": {"anyOf": [TICK, NUL]}, "claimed_objective": {"anyOf": [TICK, NUL]}, "objective_matches_claim": {"anyOf": [{"type": "boolean"}, NUL]},
   "violations": {"type": "array", "items": ref("violation")},
   "receipt": obj(["alg", "key_id", "signer", "covers", "sig"], {"alg": {"const": "HMAC-SHA256"}, "key_id": ref("id"), "signer": ref("id"),
      "covers": {"const": "jcs(verdict with receipt.sig removed)"}, "sig": {"type": "string", "pattern": "^[0-9a-f]{64}(?![\\s\\S])"}})},
   allOf=[
     when("valid", {"candidate_seq": {"type": "integer"}, "schedule_raw": ref("digest"), "schedule_canonical": ref("digest"), "objective": TICK,
                    "claimed_objective": TICK, "objective_matches_claim": {"type": "boolean"}, "violations": {"maxItems": 0}}),
     when("infeasible", {"candidate_seq": {"type": "integer"}, "schedule_raw": ref("digest"), "schedule_canonical": ref("digest"), "objective": NUL,
                         "claimed_objective": TICK, "objective_matches_claim": NUL, "violations": {"minItems": 1, "items": viol(CODE_P)}}),
     when("invalid_format", {"candidate_seq": {"type": "integer"}, "schedule_raw": ref("digest"), "objective": NUL, "objective_matches_claim": NUL,
                             "violations": {"minItems": 1, "items": viol(CODE_S)}}),
     when("resource_limit", {"candidate_seq": {"type": "integer"}, "schedule_raw": ref("digest"), "schedule_canonical": NUL, "objective": NUL,
                             "claimed_objective": NUL, "objective_matches_claim": NUL, "violations": {"minItems": 1, "items": viol(CODE_R)}}),
     when("no_submission", {"candidate_seq": NUL, "schedule_raw": NUL, "schedule_canonical": NUL, "objective": NUL, "claimed_objective": NUL,
                            "objective_matches_claim": NUL, "violations": {"maxItems": 0}})]),
 {"id": ID, "tick": TICK, "digest": DIG, "ref": REF, "violation": viol("^(S|R|C[0-9]+|B|V)\\.[a-z0-9_]+(?![\\s\\S])")})

selection = S("urn:sapper-lab:lab:selection:2", "Run-level candidate selection v2",
 obj(["schema", "run_id", "attempt", "rule", "close", "candidates", "outcome", "selected_seq"], {
   "schema": {"const": "lab/selection@2"}, "run_id": ref("id"), "attempt": {"type": "integer", "minimum": 1},
   "rule": {"enum": ["best_valid_before_deadline", "last_valid_before_deadline"]}, "close": ref("digest"),
   "candidates": {"type": "array", "items": obj(["seq", "verdict", "status", "objective"], {"seq": {"type": "integer", "minimum": 1}, "verdict": ref("digest"),
      "status": {"enum": ["valid", "infeasible", "invalid_format", "resource_limit"]}, "objective": {"anyOf": [TICK, NUL]}})},
   "outcome": {"enum": ["selected", "no_valid_candidate", "no_submission", "infra_failure"]}, "selected_seq": {"anyOf": [{"type": "integer", "minimum": 1}, NUL]}},
   allOf=[{"if": {"properties": {"outcome": {"const": "selected"}}}, "then": {"properties": {"selected_seq": {"type": "integer"}, "candidates": {"minItems": 1}}}},
          {"if": {"properties": {"outcome": {"const": "no_valid_candidate"}}}, "then": {"properties": {"selected_seq": NUL, "candidates": {"minItems": 1}}}},
          {"if": {"properties": {"outcome": {"enum": ["no_submission", "infra_failure"]}}}, "then": {"properties": {"selected_seq": NUL, "candidates": {"maxItems": 0}}}}]),
 {"id": ID, "tick": TICK, "digest": DIG})

close = S("urn:sapper-lab:lab:attempt-close:1", "Attempt close record v1 (issued by the trusted runner)",
 obj(["schema", "run_id", "attempt", "kind", "deadline_ms", "requested_ms", "confirmed_ms", "tolerance_ms", "snapshot_id", "within_tolerance", "rejections_total", "rejections_recorded"], {
   "schema": {"const": "lab/attempt-close@1"}, "run_id": ref("id"), "attempt": {"type": "integer", "minimum": 1},
   "kind": {"enum": ["exit", "deadline"]}, "deadline_ms": {"type": "integer", "minimum": 0}, "requested_ms": {"type": "integer", "minimum": 0},
   "confirmed_ms": {"type": "integer", "minimum": 0}, "tolerance_ms": {"type": "integer", "minimum": 0, "maximum": 10000},
   "snapshot_id": ref("id"), "within_tolerance": {"type": "boolean"},
   "rejections_total": {"type": "integer", "minimum": 0}, "rejections_recorded": {"type": "integer", "minimum": 0}}),
 {"id": ID})

FILEP = "^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}[.]json(?![\\s\\S])"
receipt = S("urn:sapper-lab:lab:candidate-receipt:3", "Candidate receipt v3 (issued by the trusted runner's intake state machine)",
 obj(["schema", "run_id", "attempt", "capture_id", "seq", "basis", "file", "captured_at_ms", "status", "raw_sha256", "bytes", "bytes_read", "duplicate_of_seq"], {
   "schema": {"const": "lab/candidate-receipt@3"}, "run_id": ref("id"), "attempt": {"type": "integer", "minimum": 1},
   "capture_id": ref("id"), "seq": {"type": "integer", "minimum": 1}, "basis": {"enum": ["live_capture", "snapshot"]},
   "file": {"type": "string", "pattern": FILEP}, "captured_at_ms": {"type": "integer", "minimum": 0},
   "status": {"enum": ["accepted", "duplicate", "oversize", "rate_limited", "over_quota", "unreadable"]},
   "raw_sha256": DIGN, "bytes": {"anyOf": [{"type": "integer", "minimum": 0}, NUL]}, "bytes_read": {"type": "integer", "minimum": 0},
   "duplicate_of_seq": {"anyOf": [{"type": "integer", "minimum": 1}, NUL]}},
   allOf=[when("accepted", {"raw_sha256": ref("digest"), "bytes": {"type": "integer"}, "duplicate_of_seq": NUL}),
          when("duplicate", {"raw_sha256": ref("digest"), "bytes": {"type": "integer"}, "duplicate_of_seq": {"type": "integer"}}),
          when("rate_limited", {"raw_sha256": ref("digest"), "bytes": {"type": "integer"}, "duplicate_of_seq": NUL}),
          when("over_quota", {"raw_sha256": ref("digest"), "bytes": {"type": "integer"}, "duplicate_of_seq": NUL}),
          when("oversize", {"raw_sha256": NUL, "bytes": {"type": "integer"}, "duplicate_of_seq": NUL}),
          when("unreadable", {"raw_sha256": NUL, "bytes": NUL, "duplicate_of_seq": NUL})]),
 {"id": ID, "digest": DIG})

PATHP = "^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}(/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,99}){0,15}(?![\\s\\S])"
PARAM = {"oneOf": [{"type": "integer"}, {"type": "boolean"}, {"type": "string", "maxLength": 256, "pattern": "^[\\x20-\\x7e]*(?![\\s\\S])"}]}
runspec = S("urn:sapper-lab:lab:runspec:4", "Run specification v4 (parent job)",
 obj(["schema", "idempotency_key", "package", "rules", "instances", "artifact", "params", "seeds", "design", "protocol", "budget"], {
   "schema": {"const": "lab/runspec@4"}, "idempotency_key": {"type": "string", "pattern": "^[A-Za-z0-9_.:-]{8,128}(?![\\s\\S])"},
   "package": ref("digest"), "rules": ref("digest"),
   "instances": {"type": "array", "minItems": 1, "uniqueItems": True, "items": ref("digest")},
   "artifact": obj(["bundle", "entry", "resources"], {"bundle": ref("digest"),
      "entry": {"type": "array", "minItems": 1, "maxItems": 32, "items": {"type": "string", "minLength": 1, "maxLength": 256, "pattern": "^[\\x21-\\x7e]+(?![\\s\\S])"}},
      "resources": {"type": "array", "maxItems": 256, "items": obj(["path", "digest"], {"path": {"type": "string", "pattern": PATHP}, "digest": ref("digest")})}}),
   "params": {"type": "object", "maxProperties": 256, "propertyNames": {"pattern": "^[a-z][a-z0-9_]{0,63}(?![\\s\\S])"}, "additionalProperties": PARAM},
   "seeds": {"type": "array", "minItems": 1, "uniqueItems": True, "items": {"type": "integer", "minimum": 0, "maximum": 4294967295}},
   "design": {"const": "cross"},
   "protocol": obj(["mode", "selection", "max_candidates", "min_interval_ms", "max_candidate_bytes", "max_total_candidate_bytes", "max_rejections", "close_tolerance_ms"], {
      "close_tolerance_ms": {"type": "integer", "minimum": 0, "maximum": 10000},
      "mode": {"enum": ["oneshot", "anytime"]}, "selection": {"enum": ["best_valid_before_deadline", "last_valid_before_deadline"]},
      "max_candidates": {"type": "integer", "minimum": 1, "maximum": 1024}, "min_interval_ms": {"type": "integer", "minimum": 0, "maximum": 3600000},
      "max_candidate_bytes": {"type": "integer", "minimum": 1024, "maximum": 33554432},
      "max_total_candidate_bytes": {"type": "integer", "minimum": 1024, "maximum": 1073741824},
      "max_rejections": {"type": "integer", "minimum": 0, "maximum": 100000}}),
   "budget": obj(["scope", "cpu_seconds", "wall_seconds", "total_wall_seconds", "mem_mib", "threads", "counted_phases"], {
      "scope": {"const": "per_child_run"}, "cpu_seconds": {"type": "integer", "minimum": 1}, "wall_seconds": {"type": "integer", "minimum": 1},
      "total_wall_seconds": {"type": "integer", "minimum": 1}, "mem_mib": {"type": "integer", "minimum": 64}, "threads": {"type": "integer", "minimum": 1, "maximum": 256},
      "counted_phases": {"type": "array", "uniqueItems": True, "minItems": 1, "contains": {"const": "solve"}, "items": {"enum": ["load", "warmup", "solve"]}}})}),
 {"digest": DIG})

expect = S("urn:sapper-lab:lab:expect:2", "Golden expectation v2 (exact)",
 obj(["schema", "stage", "note"], {"schema": {"const": "lab/expect@2"}, "stage": {"enum": ["registration", "judge"]},
   "registration_errors": {"type": "array", "items": {"type": "string", "pattern": "^(I|U)\\.[a-z0-9_]+(?![\\s\\S])"}},
   "status": {"enum": ["valid", "infeasible", "invalid_format", "resource_limit", "no_submission"]},
   "objective": {"anyOf": [TICK, NUL]}, "objective_matches_claim": {"anyOf": [{"type": "boolean"}, NUL]},
   "violations_exact": {"type": "array", "items": obj(["code", "refs"], {"code": {"type": "string"}, "refs": {"type": "array", "items": ref("ref")},
      "resource": ref("id"), "window": WIN})},
   "note": {"type": "string"}},
   allOf=[{"if": {"properties": {"stage": {"const": "registration"}}}, "then": {"required": ["registration_errors"]}},
          {"if": {"properties": {"stage": {"const": "judge"}}}, "then": {"required": ["status", "objective", "objective_matches_claim", "violations_exact"]}}]),
 {"id": ID, "ref": REF, "tick": TICK})

prov = S("urn:sapper-lab:lab:provenance:2", "Provenance sidecar v2 (trusted fixtures only)",
 obj(["schema", "subject", "items"], {"schema": {"const": "lab/provenance@2"}, "subject": ref("digest"),
   "items": {"type": "array", "items": obj(["ref", "field", "tag", "source"], {"ref": ref("ref"), "field": {"enum": ["start", "end", "interval", "whole"]},
      "tag": {"enum": ["reported", "derived", "inferred", "constructed"]}, "source": {"type": "string", "maxLength": 300}})}}),
 {"id": ID, "ref": REF, "digest": DIG})

OUT.mkdir(exist_ok=True)
for name, doc in [("instance-v3", instance), ("rules-v3", rules), ("schedule-v3", schedule), ("verdict-v3", verdict), ("selection-v2", selection), ("attempt-close-v1", close),
                  ("candidate-receipt-v3", receipt), ("runspec-v4", runspec), ("expect-v2", expect), ("provenance-v2", prov)]:
    (OUT / f"{name}.schema.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
print("wrote", len(list(OUT.glob("*.json"))), "schemas")
