"""schema-v3.1 negative tests. Run after build_examples.py:  <python-with-jsonschema> -IB negative_tests.py
Includes the R7/R8 runtime and encoding attacks (converted to v3.1 shapes) plus v3.1-specific counterexamples."""
import copy, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import ding_m0_ref as ref
HERE = Path(__file__).resolve().parent; EX = HERE / "examples"; R7 = HERE / "vendor" / "r7"; R8 = HERE / "vendor" / "r8"
V = ref.load_validators(HERE / "schemas")
ld = lambda p: json.loads(Path(p).read_text())
S = ld(EX / "cases/g11-trip/schedule.json"); RL = ld(EX / "cases/g11-trip/rules.json"); I = ld(EX / "cases/g11-trip/instance.json")
CH = EX / "runtime/chain"
VI = ld(CH / "verdict-1.json"); VV = ld(CH / "verdict-3.json"); SEL = ld(CH / "selection.json"); CLOSE = ld(CH / "attempt-close.json")
REC = ld(CH / "receipt-3.json"); DUP = ld(CH / "receipt-2.json"); RS = ld(EX / "runtime/runspec.json")
def mut(d, f): d = copy.deepcopy(d); f(d); return d
def setp(path, val):
    def f(d):
        x = d
        for k in path[:-1]: x = x[k]
        x[path[-1]] = val
    return f
def delp(path):
    def f(d):
        x = d
        for k in path[:-1]: x = x[k]
        del x[path[-1]]
    return f
def r7r8_verdict(path):   # their verdict objects were made against older digests; keep their shape-level defect
    return ld(path)
CASES = [
  ("schedule: stale 'provenance' field", S, setp(["provenance"], "solver")),
  ("schedule: route transport without op", S, delp(["transports", 0, "op"])),
  ("schedule: negative tick", S, setp(["transports", 0, "start"], -1)),
  ("schedule: unknown purpose", S, setp(["transports", 0, "purpose"], "reroute")),
  ("schedule: duplicate batch member", S, setp(["batches", 0, "ops"], ["J1.1", "J1.1"])),
  ("schedule: id with trailing newline", S, setp(["transports", 0, "id"], "T1\n")),
  ("rules: legacy enum name", RL, setp(["transport_time"], "enter_exit_bpm_by_units")),
  ("rules: co_loading", RL, setp(["co_loading"], True)),
  ("rules: unknown unload", RL, setp(["batch", "virtual", "unload"], "maybe")),
  ("rules: terminal unblock switched off", RL, setp(["unblock", "after_last_op"], "forbidden")),
  ("instance: v1 'balance' field", I, setp(["machines", 2, "balance"], "even")),
  ("instance: buffer without capacity_lots", I, delp(["machines", 0, "capacity_lots"])),
  ("verdict: infeasible relabelled valid", VI, setp(["status"], "valid")),
  ("verdict: valid without candidate", VV, lambda d: d.update(candidate_seq=None, schedule_raw=None, schedule_canonical=None)),
  ("verdict: no_submission carrying a candidate", VV, lambda d: d.update(status="no_submission", objective=None, claimed_objective=None, objective_matches_claim=None)),
  ("verdict: invalid_format with a physical code", VI, setp(["status"], "invalid_format")),
  ("verdict: untyped string refs", VI, setp(["violations", 0, "refs"], ["T3", "T4"])),
  ("verdict: run_id with trailing newline", VI, setp(["run_id"], "r-demo\n")),
  ("selection: selected without seq", SEL, setp(["selected_seq"], None)),
  ("selection: no_submission with candidates", SEL, lambda d: d.update(outcome="no_submission", selected_seq=None)),
  ("selection: infra_failure with a selected seq", SEL, lambda d: d.update(outcome="infra_failure", candidates=[])),
  ("selection: missing close digest", SEL, delp(["close"])),
  ("receipt: accepted without digest", REC, setp(["raw_sha256"], None)),
  ("receipt: unreadable with a digest", REC, setp(["status"], "unreadable")),
  ("receipt: duplicate without duplicate_of_seq", DUP, setp(["duplicate_of_seq"], None)),
  ("receipt: v2 'eligible' field", REC, setp(["eligible"], True)),
  ("receipt: file name outside the candidates pattern", REC, setp(["file"], "../x.json")),
  ("attempt-close: unknown kind", CLOSE, setp(["kind"], "timeout")),
  ("attempt-close: tolerance above 10 s", CLOSE, setp(["tolerance_ms"], 60000)),
  ("runspec: empty counted_phases", RS, setp(["budget", "counted_phases"], [])),
  ("runspec: counted_phases without solve", RS, setp(["budget", "counted_phases"], ["load", "warmup"])),
  ("runspec: entry as a shell string", RS, setp(["artifact", "entry"], "python3 -m bga.solve && rm -rf /")),
  ("runspec: resource path with '..'", RS, setp(["artifact", "resources", 0, "path"], "../secrets/key")),
  ("runspec: absolute resource path", RS, setp(["artifact", "resources", 0, "path"], "/etc/passwd")),
  ("runspec: missing total_wall_seconds", RS, delp(["budget", "total_wall_seconds"])),
  ("runspec: missing close_tolerance_ms", RS, delp(["protocol", "close_tolerance_ms"])),
  ("runspec: lone surrogate in params", RS, setp(["params", "comment"], "\ud800")),
]
fail = 0
for name, doc, f in CASES:
    d = mut(doc, f); rej = any(True for _ in V[d["schema"]].iter_errors(d))
    fail += not rej; print(f"{'REJECTED' if rej else 'ACCEPTED (BAD)'}  {name}")
# vendored R7/R8 verdict-level attacks, as published (shape defects must still be rejected by verdict@3)
for path, label in [(R7 / "valid-without-candidate.json", "R7 valid-without-candidate"), (R8 / "valid-without-submission.json", "R8 valid-without-submission"),
                    (R8 / "newline-id.json", "R8 newline-id")]:
    d = ld(path)
    if d.get("schema") != "lab/verdict@3": d["schema"] = "lab/verdict@3"
    rej = any(True for _ in V["lab/verdict@3"].iter_errors(d)); fail += not rej
    print(f"{'REJECTED' if rej else 'ACCEPTED (BAD)'}  {label}")
for path, label in [(R7 / "empty-counted-phases.json", "R7 empty-counted-phases"), (R8 / "empty-counted-phases.json", "R8 empty-counted-phases")]:
    d = ld(path); d["schema"] = "lab/runspec@4"; d["protocol"]["close_tolerance_ms"] = 50
    rej = any(True for _ in V["lab/runspec@4"].iter_errors(d)); fail += not rej
    print(f"{'REJECTED' if rej else 'ACCEPTED (BAD)'}  {label} (converted to runspec@4)")
raw = (R7 / "lone-surrogate.json").read_bytes()
try: ref.strict_loads(raw); print("ACCEPTED (BAD)  strict parser: R7 lone-surrogate.json"); fail += 1
except ref.Reject as e: print(f"REJECTED  strict parser: R7 lone-surrogate.json ({e})")
# cross-record checks a schema cannot express
for label, rec in [("R7/R8 live capture at the deadline", mut(REC, lambda d: d.update(basis="live_capture", captured_at_ms=CLOSE["requested_ms"]))),
                   ("snapshot receipt not at the confirmed freeze", mut(REC, lambda d: d.update(basis="snapshot", captured_at_ms=CLOSE["confirmed_ms"] - 1))),
                   ("accepted receipt with a partial read", mut(REC, lambda d: d.update(bytes_read=REC["bytes"] - 1)))]:
    ok_schema = not any(True for _ in V["lab/candidate-receipt@3"].iter_errors(rec)); prob = ref.receipt_semantics(rec, CLOSE)
    print(f"{'FLAGGED ' if (ok_schema and prob) else 'MISSED (BAD)'}  receipt semantics: {label} -> {prob}"); fail += not prob
print("\nRESULT:", "ALL OK" if not fail else f"{fail} FAILURES"); sys.exit(1 if fail else 0)
