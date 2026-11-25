"""Build + verify schema-v3 fixtures.   <python-with-jsonschema> -I build_examples.py
1. regenerates examples/ (goldens, ported R7 attacks, runtime samples, canonicalization vectors)
2. every judge case carries a HAND-WRITTEN expectation; the reference judge must reproduce it exactly
3. validates every file against its schema; registration checks; run-identity and receipt checks
Exit code 0 only if everything agrees.
"""
import copy, hashlib, hmac, json, shutil, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))   # -I does not add the script directory
import ding_m0_ref as ref

HERE = Path(__file__).resolve().parent
EX = HERE / "examples"
R7 = HERE / "vendor" / "r7"   # vendored copies of codex-scratch/r7/attacks
R8 = HERE / "vendor" / "r8"   # vendored copies of codex-scratch/r8/attacks
R9 = HERE / "vendor" / "r9"   # vendored copies of codex-scratch/r9/attacks/*.json
V = ref.load_validators(HERE / "schemas")
FAIL = []

def rules(id_, tt, unload):
    r = {"schema": "fsp-bpm-lb-t/rules@3", "id": id_, "profile": "ding-m0", "transport_time": tt, "co_loading": False, "empty_travel": "ignored",
         "buffer": {"occupancy_unit": "lot", "in_transit_occupies": False, "initial": "all_real_lots_at_buffer_t0"},
         "discrete": {"reservation": "inbound_start_to_outbound_end"},
         "route": {"transport_required": "iff_lot_not_at_op_machine", "self_transport": "forbidden"},
         "unblock": {"to": "buffer", "max_per_op": 1, "after_last_op": "allowed", "when_next_op_at_buffer": "forbidden"},
         "zero_duration": "buffer_ops_only",
         "batch": {"duration": "max_member_p", "release": "after_all_members_leave", "capacity_applies_to": "loaded_qty",
                   "balance_predicate": "ding2024_layout",
                   "virtual": {"qty": 1, "supply_location": "buffer", "occupies_buffer": False, "reuse": False, "unload": unload, "missing_unload_release": "never"}},
         "process": {"start": "at_or_after_arrival", "duration": "exact_p"},
         "completion": "last_route_op_end",
         "objective": {"name": "makespan", "scope": "real_jobs", "unit": "tick", "direction": "min"}}
    return r

def tiny_instance(machines, jobs, cap_lots):
    ms = [{"id": "M0", "kind": "buffer", "capacity_lots": cap_lots}] + machines
    n = len(ms)
    return {"schema": "fsp-bpm-lb-t/instance@3", "time_unit": "0.1min", "machines": ms, "robot": {"id": "R1", "home": "M0"},
            "transport": {"order": [m["id"] for m in ms], "matrix": [[0 if i == j else 1 for j in range(n)] for i in range(n)]}, "jobs": jobs}

def sched(inst, rl, transports, processes, batches=(), virtual=(), claimed=0):
    return {"schema": "fsp-bpm-lb-t/schedule@3", "instance": ref.digest(inst), "rules": ref.digest(rl), "transports": list(transports),
            "processes": list(processes), "batches": list(batches), "virtual_units": list(virtual), "claimed_objective": claimed}
def tr(id_, lot, frm, to, s, e, purpose, link):
    key = {"route": "op", "unblock": "after_op", "balance_in": "batch", "balance_out": "batch"}[purpose]
    return {"id": id_, "lot": lot, "from": frm, "to": to, "start": s, "end": e, "purpose": purpose, key: link}
def pr(op, s, e, batch=None):
    d = {"op": op, "start": s, "end": e}
    if batch: d["batch"] = batch
    return d
def Rf(k, i): return {"kind": k, "id": i}
def X(code, refs, resource=None, window=None):
    d = {"code": code, "refs": refs}
    if resource: d["resource"] = resource
    if window: d["window"] = window
    return d
def expect_judge(status, objective=None, matches=None, viol=(), note=""):
    return {"schema": "lab/expect@2", "stage": "judge", "status": status, "objective": objective, "objective_matches_claim": matches,
            "violations_exact": list(viol), "note": note}
def expect_reg(errs, note=""):
    return {"schema": "lab/expect@2", "stage": "registration", "registration_errors": errs, "note": note}

CASES = {}   # name -> dict(instance, rules, schedule_obj or raw bytes, expect, provenance?)
def case(name, inst, rl, s, exp, raw=None, prov=None):
    CASES[name] = dict(instance=inst, rules=rl, schedule=s, raw=raw, expect=exp, provenance=prov)

# ---------------------------------------------------------------- Appendix A (Ding 2024)
TT = [[0,3,6,6,6,4,6,5,7],[3,0,7,5,4,3,4,4,3],[6,7,0,3,6,3,5,6,3],[6,5,3,0,3,4,4,4,3],[6,4,6,3,0,7,5,3,3],
      [4,3,3,4,7,0,5,5,3],[6,4,5,4,5,5,0,6,3],[5,4,6,4,3,5,6,0,7],[7,3,3,3,3,3,3,7,0]]
OPS = [[1,1,18,21],[2,2,33,61],[3,0,0,67],[4,3,1,74],[5,0,0,80],[6,3,1,87],[7,0,0,93],[8,3,1,100],[9,0,0,106],[10,2,5,117],
       [11,1,30,154],[12,0,0,157],[13,8,150,335],[14,0,0,356],[15,1,18,377],[16,0,0,380],[17,4,2,388],[18,0,0,394],[19,4,2,402],
       [20,0,0,408],[21,4,2,416],[22,0,0,422],[23,2,11,439],[24,0,0,445],[25,5,32,481],[26,4,2,490],[27,5,32,529],[28,4,2,538],
       [29,5,32,577],[30,0,0,581],[31,6,50,637],[32,1,12,653],[33,0,0,656],[34,7,50,711],[35,0,0,716],[36,1,6,725],[37,0,0,728],
       [38,4,2,736],[39,0,0,742],[40,1,12,757],[41,0,0,760]]
appA = {"schema": "fsp-bpm-lb-t/instance@3", "time_unit": "0.1min",
        "machines": [{"id": "M0", "kind": "buffer", "capacity_lots": 1}] + [{"id": f"M{k}", "kind": "discrete"} for k in range(1, 8)]
                    + [{"id": "M8", "kind": "batch", "capacity": 12, "layout": "cross"}],
        "robot": {"id": "R1", "home": "M0"}, "transport": {"order": [f"M{k}" for k in range(9)], "matrix": TT},
        "jobs": [{"id": "J1", "qty": 3, "route": [{"id": f"J1.{j}", "machine": f"M{k}", "p": p} for j, k, p, _ in OPS]}]}
def appA_case(tag, rl, per_unit):
    T, P, prov = [], [], []; robot = prev_end = prev = n = 0
    mult = lambda a, b, q: q if (per_unit and 8 in (a, b)) else 1
    for j, k, p, cp in OPS:
        if k == 8:
            s1 = max(prev_end, robot); e1 = s1 + TT[prev][8] * mult(prev, 8, 3); n += 1; t1 = f"T{n}"
            T.append(tr(t1, "J1", f"M{prev}", "M8", s1, e1, "route", f"J1.{j}"))
            e2 = e1 + TT[0][8]; n += 1; t2 = f"T{n}"
            T.append(tr(t2, "V1", "SUPPLY", "M8", e1, e2, "balance_in", "B1")); robot = e2
            bs = max(e1, e2); P.append(pr(f"J1.{j}", bs, bs + p, "B1")); batch = {"id": "B1", "machine": "M8", "ops": [f"J1.{j}"], "virtual": ["V1"], "start": bs, "end": bs + p}
            prov += [{"ref": Rf("transport", t1), "field": "interval", "tag": "inferred" if per_unit else "derived", "source": "TT x 3 tubes (not stated in paper)" if per_unit else "Table A.1 TT"},
                     {"ref": Rf("transport", t2), "field": "interval", "tag": "constructed", "source": "balancing tube route not reported; Fig.1(b) red J2 robot segment"},
                     {"ref": Rf("batch", "B1"), "field": "interval", "tag": "derived", "source": "start = last member arrival; p = 15 min"}]
            prev_end = bs + p; prev = 8
        else:
            s = max(prev_end, robot); e = s + TT[prev][k] * mult(prev, k, 3); n += 1; t = f"T{n}"
            T.append(tr(t, "J1", f"M{prev}", f"M{k}", s, e, "route", f"J1.{j}")); robot = e
            P.append(pr(f"J1.{j}", e, e + p))
            prov.append({"ref": Rf("transport", t), "field": "interval", "tag": "inferred" if (per_unit and prev == 8) else "derived",
                         "source": "TT x 3 tubes (not stated in paper)" if (per_unit and prev == 8) else "Table A.1 TT; start = previous CP"})
            prev_end = e + p; prev = k
        prov.append({"ref": Rf("op", f"J1.{j}"), "field": "end", "tag": "reported" if P[-1]["end"] == cp else "constructed",
                     "source": f"Table A.2 j={j} CP={cp/10:g} min" + ("" if P[-1]["end"] == cp else f"; this rule gives {P[-1]['end']/10:g}")})
    s = sched(appA, rl, T, P, [batch], [{"id": "V1", "qty": 1, "batch": "B1"}], prev_end)
    return s, prov
for tag, rl, per_unit, obj in [("units", rules("appendix-a-units", "per_unit_at_batch", "none"), True, 760),
                               ("trip", rules("appendix-a-trip", "per_trip", "none"), False, 732)]:
    s, prov = appA_case(tag, rl, per_unit)
    case(f"appendix-a-{tag}", appA, rl, s, expect_judge("valid", obj, True, note="Ding 2024 Appendix A; " +
         ("all 41 completion times equal Table A.2" if per_unit else "j=1..12 equal Table A.2, later shift by -2.8 min")),
         prov={"schema": "lab/provenance@2", "subject": ref.digest(ref.canonical_schedule(s)), "items": prov})

# ---------------------------------------------------------------- G11 pair + rebind
g11 = tiny_instance([{"id": "M1", "kind": "discrete"}, {"id": "M2", "kind": "batch", "capacity": 2, "layout": "cross"}],
                    [{"id": "J1", "qty": 1, "route": [{"id": "J1.1", "machine": "M2", "p": 10}, {"id": "J1.2", "machine": "M1", "p": 2}]},
                     {"id": "J2", "qty": 2, "route": [{"id": "J2.1", "machine": "M2", "p": 10}]}], 2)
def g11_sched(rl, trip, claimed=None):
    T = [tr("T1", "J1", "M0", "M2", 0, 1, "route", "J1.1"), tr("T2", "V1", "SUPPLY", "M2", 1, 2, "balance_in", "B1"),
         tr("T3", "J1", "M2", "M1", 12, 13, "route", "J1.2")]
    o = 1 if trip else 0
    if trip: T.append(tr("T4", "V1", "M2", "SUPPLY", 13, 14, "balance_out", "B1"))
    T.append(tr(f"T{4 + o}", "J2", "M0", "M2", 13 + o, 14 + o, "route", "J2.1"))
    return sched(g11, rl, T, [pr("J1.1", 2, 12, "B1"), pr("J1.2", 13, 15), pr("J2.1", 14 + o, 24 + o, "B2")],
                 [{"id": "B1", "machine": "M2", "ops": ["J1.1"], "virtual": ["V1"], "start": 2, "end": 12},
                  {"id": "B2", "machine": "M2", "ops": ["J2.1"], "virtual": [], "start": 14 + o, "end": 24 + o}],
                 [{"id": "V1", "qty": 1, "batch": "B1"}], claimed if claimed is not None else 24 + o)
Rn, Rt = rules("g11-none", "per_trip", "none"), rules("g11-trip", "per_trip", "trip_to_supply")
case("g11-none", g11, Rn, g11_sched(Rn, False), expect_judge("valid", 24, True))
case("g11-trip", g11, Rt, g11_sched(Rt, True), expect_judge("valid", 25, True))
case("g11-rebind", g11, Rt, g11_sched(Rt, False), expect_judge("infeasible", viol=[
     X("V.unload_missing", [Rf("virtual", "V1"), Rf("batch", "B1")]),
     X("C5.batch_release", [Rf("batch", "B1"), Rf("batch", "B2"), Rf("transport", "T4")], "M2", [13, None])],
     note="required unload missing => B1 never released (rules.batch.virtual.missing_unload_release = never)"))
case("wrong-claim-v3", g11, Rn, g11_sched(Rn, False, claimed=0), expect_judge("valid", 24, False, note="a wrong self-reported objective does not void a feasible schedule"))

# ---------------------------------------------------------------- zero-buffer blocking
blk = tiny_instance([{"id": "M1", "kind": "discrete"}, {"id": "M2", "kind": "batch", "capacity": 2, "layout": "cross"}],
                    [{"id": "J1", "qty": 1, "route": [{"id": "J1.1", "machine": "M1", "p": 4}, {"id": "J1.2", "machine": "M0", "p": 0}]},
                     {"id": "J2", "qty": 1, "route": [{"id": "J2.1", "machine": "M1", "p": 2}]}], 2)
Rb = rules("blocked", "per_trip", "none")
case("zero-buffer-blocked", blk, Rb, sched(blk, Rb, [tr("T1", "J1", "M0", "M1", 0, 1, "route", "J1.1"), tr("T2", "J2", "M0", "M1", 5, 6, "route", "J2.1"),
                                                     tr("T3", "J1", "M1", "M0", 8, 9, "route", "J1.2")],
                                              [pr("J1.1", 1, 5), pr("J2.1", 6, 8), pr("J1.2", 9, 9)], claimed=9),
     expect_judge("infeasible", viol=[X("C4.zero_buffer", [Rf("transport", "T2"), Rf("transport", "T3")], "M1", [5, 9])],
                  note="refs = [incoming inbound, previous outbound]; processing intervals do not overlap"))

# ---------------------------------------------------------------- new v3 goldens
one_batch = lambda cap, layout: tiny_instance([{"id": "M1", "kind": "batch", "capacity": cap, "layout": layout}],
                                              [{"id": "J1", "qty": 3, "route": [{"id": "J1.1", "machine": "M1", "p": 10}]}], 1)
cb = one_batch(4, "circle"); Rc = rules("circle", "per_trip", "none")
case("circle-boundary", cb, Rc, sched(cb, Rc, [tr("T1", "J1", "M0", "M1", 0, 1, "route", "J1.1"), tr("T2", "V1", "SUPPLY", "M1", 1, 2, "balance_in", "B1")],
                                      [pr("J1.1", 2, 12, "B1")], [{"id": "B1", "machine": "M1", "ops": ["J1.1"], "virtual": ["V1"], "start": 2, "end": 12}],
                                      [{"id": "V1", "qty": 1, "batch": "B1"}], 12),
     expect_judge("valid", 12, True, note="circle, c=4: r=3=c-1 is not balanced, r+1=4 is; exactly one virtual unit required"))
ub = one_batch(3, "cross")
case("unbalanceable", ub, Rc, sched(ub, Rc, [tr("T1", "J1", "M0", "M1", 0, 1, "route", "J1.1")], [pr("J1.1", 1, 11, "B1")],
                                    [{"id": "B1", "machine": "M1", "ops": ["J1.1"], "virtual": [], "start": 1, "end": 11}], [], 11),
     expect_judge("infeasible", viol=[X("B.balance", [Rf("batch", "B1")])], note="cross, c=3, r=3: odd and r+1 > c"))
up = tiny_instance([{"id": "M1", "kind": "batch", "capacity": 4, "layout": "cross"}],
                   [{"id": "J1", "qty": 1, "route": [{"id": "J1.1", "machine": "M1", "p": 10}]},
                    {"id": "J2", "qty": 1, "route": [{"id": "J2.1", "machine": "M1", "p": 15}]}], 2)
case("unequal-p", up, Rc, sched(up, Rc, [tr("T1", "J1", "M0", "M1", 0, 1, "route", "J1.1"), tr("T2", "J2", "M0", "M1", 1, 2, "route", "J2.1")],
                                [pr("J1.1", 2, 17, "B1"), pr("J2.1", 2, 17, "B1")],
                                [{"id": "B1", "machine": "M1", "ops": ["J1.1", "J2.1"], "virtual": [], "start": 2, "end": 17}], [], 17),
     expect_judge("valid", 17, True, note="batch lasts max(p)=15; both members share the batch interval"))
tu = tiny_instance([{"id": "M1", "kind": "discrete"}],
                   [{"id": "J1", "qty": 1, "route": [{"id": "J1.1", "machine": "M1", "p": 2}]},
                    {"id": "J2", "qty": 1, "route": [{"id": "J2.1", "machine": "M1", "p": 2}]}], 2)
case("terminal-unblock-needed", tu, Rc, sched(tu, Rc, [tr("T1", "J1", "M0", "M1", 0, 1, "route", "J1.1"), tr("T2", "J1", "M1", "M0", 3, 4, "unblock", "J1.1"),
                                                       tr("T3", "J2", "M0", "M1", 4, 5, "route", "J2.1")],
                                              [pr("J1.1", 1, 3), pr("J2.1", 5, 7)], claimed=7),
     expect_judge("valid", 7, True, note="both routes end on M1; only a terminal unblock makes the instance feasible; it does not change J1's completion (3)"))
nt = tiny_instance([{"id": "M1", "kind": "discrete"}],
                   [{"id": "J1", "qty": 1, "route": [{"id": "J1.1", "machine": "M0", "p": 0}, {"id": "J1.2", "machine": "M1", "p": 2}, {"id": "J1.3", "machine": "M1", "p": 3}]}], 1)
case("no-transport-needed", nt, Rc, sched(nt, Rc, [tr("T1", "J1", "M0", "M1", 0, 1, "route", "J1.2")],
                                          [pr("J1.1", 0, 0), pr("J1.2", 1, 3), pr("J1.3", 3, 6)], claimed=6),
     expect_judge("valid", 6, True, note="first op at the buffer and consecutive ops on M1 need no transport"))
case("too-many-events", blk, Rb, sched(blk, Rb, [tr(f"X{i}", "J1", "M1", "M0", 10 + i, 11 + i, "unblock", "J1.1") for i in range(7)],
                                       [pr("J1.1", 1, 5), pr("J2.1", 6, 8), pr("J1.2", 9, 9)], claimed=9),
     expect_judge("resource_limit", viol=[X("R.events", [])], note="instance bound: transports <= 2L+2B = 6"))
case("parse-float", blk, Rb, None, expect_judge("invalid_format", viol=[X("S.parse", [])]),
     raw=json.dumps(sched(blk, Rb, [], [], claimed=9)).replace('"claimed_objective": 9', '"claimed_objective": 9.0').encode())

# ---------------------------------------------------------------- R7 attacks, ported to v3 (expectations under v3 rules)
def port(name):
    d = R7 / name
    I = json.loads((d / "instance.json").read_text()); Rv2 = json.loads((d / "rules.json").read_text()); S = json.loads((d / "schedule.json").read_text())
    I["schema"] = "fsp-bpm-lb-t/instance@3"
    rl = rules(Rv2["id"], Rv2["transport_time"], Rv2["batch"]["virtual"]["unload"])
    S["schema"] = "fsp-bpm-lb-t/schedule@3"; S["instance"] = ref.digest(I); S["rules"] = ref.digest(rl)
    return I, rl, S
ATT = {
  "touching-real-reservations": expect_judge("valid", 9, True),
  "same-tick-unblock-return": expect_judge("valid", 7, True, note="legal but wasteful; M0 has no 'necessity' predicate"),
  "zero-self-route": expect_judge("invalid_format", viol=[X("S.route_extra", [Rf("transport", "C"), Rf("op", "O2")]), X("S.self_transport", [Rf("transport", "C")])],
                                  note="v3: consecutive ops on one machine need no transport; a self transport is forbidden"),
  "terminal-unblock": expect_judge("valid", 3, True, note="v3 allows one unblock after the last op; completion stays at the op end"),
  "batch-too-early": expect_judge("infeasible", viol=[X("C9.batch_sync", [Rf("batch", "B1"), Rf("transport", "T2")])]),
  "virtual-in-two-batches": expect_judge("invalid_format", viol=[X("S.virtual_membership", [Rf("virtual", "V1"), Rf("batch", "B2")])]),
  "borrowed-route": expect_judge("invalid_format", viol=[X("S.owner", [Rf("transport", "T1"), Rf("op", "J1.1")]), X("S.owner", [Rf("transport", "T3"), Rf("op", "J1.2")]),
                                                        X("S.owner", [Rf("transport", "T4"), Rf("op", "J2.1")])]),
  "missing-route": expect_judge("invalid_format", viol=[X("S.route_missing", [Rf("op", "J2.1")])]),
  "ambiguous-lot-id": expect_judge("invalid_format", viol=[X("S.dup_id", [Rf("job", "J1"), Rf("virtual", "J1")])], note="one namespace for all ids"),
  "wrong-claim": expect_judge("valid", 24, False),
  "initial-overflow": expect_reg(["I.initial_buffer"], note="rejected at registration; never reaches a run"),
}
for name, exp in ATT.items():
    I, rl, S = port(name)
    case(f"r7-{name}", I, rl, S, exp)

# ---------------------------------------------------------------- R8 attacks (already v3-shaped; loaded verbatim, digests NOT recomputed)
def port8(name):
    d = R8 / name
    return [json.loads((d / f).read_text()) for f in ("instance.json", "rules.json", "schedule.json")]
ATT8 = {
  "unblock-between-batches": expect_judge("valid", 23, True, note="v3.1: B1 is released by J1's mid-route unblock at 12, not by J1's later route; reference fixed after R8"),
  "terminal-unblock-batch": expect_judge("valid", 23, True),
  "batch-no-inbound": expect_judge("infeasible", viol=[X("C5.batch_release", [Rf("batch", "B1"), Rf("batch", "B2")], "M2", [3, None])],
                                   note="no in-place hand-over between batches in M0: B1 is never released; B2 has no inbound so refs are [holder, current]"),
  "triple-holder": expect_judge("infeasible", viol=[X("C3.robot_overlap", [Rf("transport", "T1"), Rf("transport", "T2")], "R1", [0, 1]),
                                                    X("C3.robot_overlap", [Rf("transport", "T1"), Rf("transport", "T3")], "R1", [0, 1]),
                                                    X("C4.zero_buffer", [Rf("transport", "T2"), Rf("op", "O1")], "M1", [0, None]),
                                                    X("C4.zero_buffer", [Rf("transport", "T3"), Rf("op", "O1")], "M1", [0, None])]),
  "same-machine-unblock-shuffled": expect_judge("valid", 7, True),
  "wrong-digest-and-overlaps": expect_judge("invalid_format", viol=[X("S.ref", [])], note="stage 4a stops before physics; digest mismatches are one S.ref with refs []"),
}
ATT8["triple-holder-permuted"] = ATT8["triple-holder"]
for name, exp in ATT8.items():
    I, rl, S = port8(name)
    case(f"r8-{name}", I, rl, S, exp)

sj = tiny_instance([{"id": "M2", "kind": "batch", "capacity": 4, "layout": "cross"}],
                   [{"id": "J1", "qty": 2, "route": [{"id": "J1.1", "machine": "M2", "p": 5}, {"id": "J1.2", "machine": "M2", "p": 5}]}], 1)
case("same-job-twice-in-batch", sj, Rc, sched(sj, Rc, [tr("T1", "J1", "M0", "M2", 0, 1, "route", "J1.1")], [pr("J1.1", 1, 6, "B1"), pr("J1.2", 1, 6, "B1")],
                                               [{"id": "B1", "machine": "M2", "ops": ["J1.1", "J1.2"], "virtual": [], "start": 1, "end": 6}], [], 6),
     expect_judge("invalid_format", viol=[X("S.batch_membership", [Rf("op", "J1.2"), Rf("batch", "B1")])], note="a batch holds at most one op of each job"))

# ---------------------------------------------------------------- write + verify judge cases
if EX.exists(): shutil.rmtree(EX)
def norm(vs):
    return sorted(json.dumps({"code": v["code"], "refs": v["refs"], "resource": v.get("resource"), "window": v.get("window")}, sort_keys=True) for v in vs)
for name, c in CASES.items():
    d = EX / "cases" / name; d.mkdir(parents=True)
    (d / "instance.json").write_bytes(ref.jcs(c["instance"])); (d / "rules.json").write_bytes(ref.jcs(c["rules"]))
    raw = c["raw"] if c["raw"] is not None else ref.jcs(c["schedule"])
    (d / "schedule.json").write_bytes(raw); (d / "expect.json").write_bytes(ref.jcs(c["expect"]))
    if c["provenance"]: (d / "provenance.json").write_bytes(ref.jcs(c["provenance"]))
    exp = c["expect"]
    reg = ref.register(c["instance"], c["rules"], V)
    if exp["stage"] == "registration":
        ok = reg == exp["registration_errors"]; got = f"registration {reg}"
    elif reg:
        ok, got = False, f"unexpected registration errors {reg}"
    else:
        out = ref.judge(c["instance"], c["rules"], raw, V)
        ok = (out["status"] == exp["status"] and out["objective"] == exp["objective"] and out["objective_matches_claim"] == exp["objective_matches_claim"]
              and norm(out["violations"]) == norm(exp["violations_exact"]))
        got = f"{out['status']:<14} obj={out['objective']} match={out['objective_matches_claim']} " + ",".join(v["code"] for v in out["violations"])
        if not ok: got += "\n      got  " + json.dumps(norm(out["violations"])) + "\n      want " + json.dumps(norm(exp["violations_exact"]))
    print(f"{'OK ' if ok else 'BAD'} case {name:<32} {got}")
    if not ok: FAIL.append(name)
    for fn in ("instance", "rules", "expect", "provenance") + (("schedule",) if c["raw"] is None else ()):
        p = d / f"{fn}.json"
        if not p.exists(): continue
        o = ref.strict_loads(p.read_bytes()); errs = list(V[o["schema"]].iter_errors(o))
        if fn == "instance" and exp.get("stage") == "registration": continue
        if errs and not (fn == "schedule" and exp.get("status") in ("invalid_format", "resource_limit")):
            print(f"BAD schema {name}/{fn}: {errs[0].message}"); FAIL.append(f"{name}/{fn}")

# ---------------------------------------------------------------- runtime chain: capture events -> receipts -> verdicts -> selection (one attempt)
RT = EX / "runtime"; CH = RT / "chain"; CH.mkdir(parents=True)
KEY = b"demo-key-not-secret"
CHECKER = "sha256:" + hashlib.sha256((HERE / "ding_m0_ref.py").read_bytes()).hexdigest()
def vcheck(o, label):
    errs = list(V[o["schema"]].iter_errors(o))
    print(f"{'OK ' if not errs else 'BAD'} {label}" + ("" if not errs else f": {errs[0].message}"))
    if errs: FAIL.append(label)
def signed_verdict(inst, rl, raw, run_id, attempt, seq, manifest):
    out = ref.judge(inst, rl, raw, V)
    s = ref.strict_loads(raw)
    v = {"schema": "lab/verdict@3", "run_id": run_id, "attempt": attempt, "candidate_seq": seq, "manifest": manifest,
         "instance": ref.digest(inst), "rules": ref.digest(rl), "checker": CHECKER,
         "schedule_raw": ref.raw_digest(raw), "schedule_canonical": ref.digest(ref.canonical_schedule(s)) if out["status"] not in ("resource_limit",) else None,
         "status": out["status"], "objective": out["objective"], "claimed_objective": out["claimed_objective"],
         "objective_matches_claim": out["objective_matches_claim"], "violations": out["violations"],
         "receipt": {"alg": "HMAC-SHA256", "key_id": "demo-key-not-secret", "signer": "referee-demo", "covers": "jcs(verdict with receipt.sig removed)", "sig": ""}}
    v["receipt"]["sig"] = hmac.new(KEY, ref.signing_bytes(v), hashlib.sha256).hexdigest()
    return v

G = CASES["g11-none"]; GI, GR = G["instance"], G["rules"]
x_bad = copy.deepcopy(G["schedule"]); x_bad["transports"][3].update(start=12, end=13)          # J2 inbound overlaps T3 on the robot
X1, X2 = ref.jcs(x_bad), ref.jcs(G["schedule"]); X3 = ref.jcs(CASES["wrong-claim-v3"]["schedule"])
RAW = {"X1": X1, "X2": X2, "X3": X3}
T0 = 1795600000000
def ev(cid, basis, f, t, name):
    raw = RAW[name]
    return {"capture_id": cid, "basis": basis, "file": f, "captured_at_ms": T0 + t, "complete": True, "bytes": len(raw), "bytes_read": len(raw), "raw_sha256": ref.raw_digest(raw), "_raw": name}
PROTO = {"mode": "anytime", "selection": "best_valid_before_deadline", "max_candidates": 64, "min_interval_ms": 1000,
         "max_candidate_bytes": 4194304, "max_total_candidate_bytes": 67108864, "max_rejections": 256, "close_tolerance_ms": 50}
CLOSE = {"kind": "deadline", "deadline_ms": T0 + 3000, "requested_ms": T0 + 3000, "confirmed_ms": T0 + 3006, "tolerance_ms": 50, "snapshot_id": "snap-demo-1"}
events = [ev("c1", "live_capture", "a.json", 1000, "X1"), ev("c2", "live_capture", "b.json", 1050, "X1"),
          ev("c3", "live_capture", "c.json", 2100, "X2"), ev("c4", "live_capture", "d.json", 2500, "X3"),
          ev("c5", "snapshot", "z.json", 3006, "X3"), ev("c1", "live_capture", "a.json", 1000, "X1")]   # last one = restart replay of c1
receipts, close_rec, problems = ref.intake("r-demo-chain", 1, events, PROTO, CLOSE)
MANIFEST = {"schema": "lab/manifest-demo@0", "run_id": "r-demo-chain", "attempt": 1, "instance": ref.digest(GI), "rules": ref.digest(GR),
            "protocol": ref.digest(PROTO), "checker": CHECKER, "note": "demo manifest; the normative manifest schema is an M0 deliverable"}
MAN = ref.digest(MANIFEST)
want = [(1, "a.json", "accepted", None), (2, "b.json", "duplicate", 1), (3, "c.json", "accepted", None), (4, "d.json", "rate_limited", None), (5, "z.json", "accepted", None)]
got = [(r["seq"], r["file"], r["status"], r["duplicate_of_seq"]) for r in receipts]
ok = got == want and close_rec["within_tolerance"] and not problems
print(f"{'OK ' if ok else 'BAD'} chain intake: {got}")
if not ok: FAIL.append("chain-intake")
by_cid = {e["capture_id"]: e for e in events}
verdicts = {r["seq"]: signed_verdict(GI, GR, RAW[by_cid[r["capture_id"]]["_raw"]], "r-demo-chain", 1, r["seq"], MAN)
            for r in receipts if r["status"] == "accepted"}
selection, bprob = ref.select(receipts, verdicts, "best_valid_before_deadline", close_rec, MAN, CHECKER)
if bprob: print("BAD chain binding", bprob); FAIL.append("chain-binding")
ok = (selection["outcome"], selection["selected_seq"]) == ("selected", 3) and [v["status"] for _, v in sorted(verdicts.items())] == ["infeasible", "valid", "valid"]
print(f"{'OK ' if ok else 'BAD'} chain selection: outcome={selection['outcome']} selected_seq={selection['selected_seq']} (seq 3 and 5 tie at 24 -> smaller seq)")
if not ok: FAIL.append("chain-selection")
(CH / "events.json").write_text(json.dumps([{k: v for k, v in e.items() if k != "_raw"} for e in events], indent=1) + "\n")
(CH / "candidates").mkdir()
for name, raw in RAW.items(): (CH / "candidates" / f"{ref.raw_digest(raw)[7:23]}.json").write_bytes(raw)   # exact accepted bytes, named by digest prefix
for fn, o in (("instance.json", GI), ("rules.json", GR), ("protocol.json", PROTO), ("close-input.json", CLOSE), ("manifest.json", MANIFEST)):
    (CH / fn).write_bytes(ref.jcs(o))
for r in receipts: (CH / f"receipt-{r['seq']}.json").write_bytes(ref.jcs(r)); vcheck(r, f"chain receipt {r['seq']} ({r['status']})")
for seq, v in verdicts.items(): (CH / f"verdict-{seq}.json").write_bytes(ref.jcs(v)); vcheck(v, f"chain verdict {seq} ({v['status']})")
(CH / "attempt-close.json").write_bytes(ref.jcs(close_rec)); vcheck(close_rec, "chain attempt-close")
(CH / "selection.json").write_bytes(ref.jcs(selection)); vcheck(selection, "chain selection")
for r in receipts:
    p_ = ref.receipt_semantics(r, close_rec)
    if p_: print(f"BAD chain receipt semantics {r['seq']}: {p_}"); FAIL.append("chain-semantics")
print(f"{'OK ' if not ref.check_selection(selection, receipts, verdicts, close_rec, MAN, CHECKER) else 'BAD'} chain selection re-derives from receipts + verdicts")
sig_ok = all(hmac.compare_digest(v["receipt"]["sig"], hmac.new(KEY, ref.signing_bytes(v), hashlib.sha256).hexdigest()) for v in verdicts.values())
print(f"{'OK ' if sig_ok else 'BAD'} chain verdict signatures verify (signed bytes include alg/key_id/signer)")
if not sig_ok: FAIL.append("chain-sig")
bogus = {**selection, "selected_seq": 999}                                  # R8 unbound-selected-seq, transplanted onto this chain
p_ = ref.check_selection(bogus, receipts, verdicts, close_rec, MAN, CHECKER)
print(f"{'OK ' if (p_ and not list(V['lab/selection@2'].iter_errors(bogus))) else 'BAD'} unbound selected_seq passes the schema but is caught by the selection check: {p_}")
if not p_: FAIL.append("unbound-selected-seq")
mis = {1: verdicts[1], 3: json.loads(json.dumps(verdicts[1])), 5: verdicts[5]}            # R9 misindexed-signed-verdict: seq 3 wired to verdict-1
sel_m, prob_m = ref.select(receipts, mis, "best_valid_before_deadline", close_rec, MAN, CHECKER)
ok = sel_m is None and prob_m and not ref.check_selection(selection, receipts, verdicts, close_rec, MAN, CHECKER)
print(f"{'OK ' if ok else 'BAD'} R9 misindexed signed verdict: no winner is produced; binding problems = {prob_m}")
if not ok: FAIL.append("misindexed")

# ---------------------------------------------------------------- protocol vectors (hand-written expectations)
VEC = []
def pv(name, proto_over, close_over, evs, want_receipts, want_within=True, want_problems=(), note=""):
    proto = {**PROTO, **proto_over}; close = {**CLOSE, **close_over}
    rec, cr, prob = ref.intake("r-vec", 1, evs, proto, close)
    got = [(r["seq"], r["file"], r["status"], r["duplicate_of_seq"]) for r in rec]
    ok = got == list(want_receipts) and cr["within_tolerance"] == want_within and [p[0] for p in prob] == list(want_problems)
    VEC.append({"name": name, "protocol": proto, "close": close, "events": [{k: v for k, v in e.items() if k != "_raw"} for e in evs],
                "expect": {"receipts": [list(x) for x in want_receipts], "within_tolerance": want_within, "problems": list(want_problems)}, "note": note})
    print(f"{'OK ' if ok else 'BAD'} protocol vector {name:<34} {got} within={cr['within_tolerance']} problems={[p[0] for p in prob]}")
    if not ok: FAIL.append(name)
    return rec, cr
snapz = lambda: ev("s1", "snapshot", "z.json", 3008, "X2")
r1, c1 = pv("delayed-freeze-complete-before-D", {}, {"confirmed_ms": T0 + 3008}, [snapz()], [(1, "z.json", "accepted", None)],
            note="file completed at D-2; boundary is the confirmed freeze (D+8) within the preregistered tolerance")
r2, c2 = pv("delayed-freeze-complete-after-D", {}, {"confirmed_ms": T0 + 3008}, [snapz()], [(1, "z.json", "accepted", None)],
            note="file completed at D+4 (not observable): identical trusted events -> identical result, by the chosen rule")
r3, c3 = pv("delayed-freeze-out-of-tolerance", {}, {"confirmed_ms": T0 + 3080}, [ev("s1", "snapshot", "z.json", 3080, "X2")], [(1, "z.json", "accepted", None)], want_within=False,
            note="freeze confirmed 80 ms after D > 50 ms tolerance -> the attempt is infra_failure, nothing is scored")
sel3, _ = ref.select(r3, {1: verdicts[3]}, "best_valid_before_deadline", c3)
print(f"{'OK ' if sel3['outcome'] == 'infra_failure' and not list(V['lab/selection@2'].iter_errors(sel3)) else 'BAD'} out-of-tolerance attempt selects nothing: {sel3['outcome']}")
if sel3["outcome"] != "infra_failure": FAIL.append("infra-failure")
pv("duplicate-at-quota", {"max_candidates": 1, "min_interval_ms": 100},
   {}, [ev("a", "live_capture", "a.json", 10, "X1"), ev("b", "live_capture", "b.json", 15, "X1"), ev("a", "live_capture", "a.json", 10, "X1")],
   [(1, "a.json", "accepted", None), (2, "b.json", "duplicate", 1)], note="R8: duplicate is checked before rate limit and quota; the restart replay of capture 'a' yields nothing")
pv("rate-limited-then-resubmitted", {"max_candidates": 2, "min_interval_ms": 100},
   {}, [ev("x", "live_capture", "x.json", 0, "X1"), ev("a", "live_capture", "a.json", 50, "X2"), ev("a2", "live_capture", "a2.json", 200, "X2")],
   [(1, "x.json", "accepted", None), (2, "a.json", "rate_limited", None), (3, "a2.json", "accepted", None)],
   note="dedup only against ACCEPTED content: a rate-limited payload may be accepted later")
snap_order = [ev("x", "live_capture", "x.json", 0, "X1"), ev("sb", "snapshot", "b.json", 3006, "X3"), ev("sa", "snapshot", "a.json", 3006, "X2")]
pv("last-slot-snapshot-order", {"max_candidates": 2}, {}, snap_order, [(1, "x.json", "accepted", None), (2, "a.json", "accepted", None), (3, "b.json", "over_quota", None)],
   note="snapshot files are ordered by file name, not by directory traversal")
pv("last-slot-snapshot-order-reversed-input", {"max_candidates": 2}, {}, list(reversed(snap_order)),
   [(1, "x.json", "accepted", None), (2, "a.json", "accepted", None), (3, "b.json", "over_quota", None)])
pv("live-capture-at-close", {}, {}, [ev("late", "live_capture", "l.json", 3000, "X2")], [], want_problems=["R.capture_after_close"],
   note="R7/R8 accepted-at-deadline: a live capture at or after the close request is a runner error, never a receipt")
bad = lambda cid, t: {"capture_id": cid, "basis": "live_capture", "file": f"{cid}.json", "captured_at_ms": T0 + t, "complete": False, "bytes": None, "bytes_read": 17, "raw_sha256": None}
r_, c_ = pv("max-rejections", {"max_rejections": 1}, {}, [bad("u1", 1), bad("u2", 2), bad("u3", 3)], [(1, "u1.json", "unreadable", None)])
okc = (c_["rejections_total"], c_["rejections_recorded"]) == (3, 1); print(f"{'OK ' if okc else 'BAD'} max-rejections counters: total={c_['rejections_total']} recorded={c_['rejections_recorded']}")
if not okc: FAIL.append("max-rejections")
def pv_file(name, path, want_receipts, want_within, want_problems, note=""):
    d = json.loads(Path(path).read_text())
    rec, cr, prob = ref.intake("r-vec", 1, d["events"], d["protocol"], d["close"])
    got = [(r["seq"], r["file"], r["status"], r["duplicate_of_seq"]) for r in rec]
    ok = got == list(want_receipts) and cr["within_tolerance"] == want_within and [p[0] for p in prob] == list(want_problems)
    VEC.append({"name": name, "protocol": d["protocol"], "close": d["close"], "events": d["events"],
                "expect": {"receipts": [list(x) for x in want_receipts], "within_tolerance": want_within, "problems": list(want_problems)}, "note": note})
    print(f"{'OK ' if ok else 'BAD'} protocol vector {name:<34} {got} within={cr['within_tolerance']} problems={[p[0] for p in prob]}")
    if not ok: FAIL.append(name)
    return rec, cr
_, ce = pv_file("equal-time-replay-and-rejection-cap", R9 / "proposed-10-equal-time.json",
                [(1, "a.json", "accepted", None), (2, "b.json", "duplicate", 1), (3, "c.json", "rate_limited", None)], True, [],
                note="R9 proposed 10th: equal captured_at ordered by capture_id; snapshot duplicate exceeds max_rejections=2 and is only counted; replay of b ignored")
okc = (ce["rejections_total"], ce["rejections_recorded"]) == (3, 2); print(f"{'OK ' if okc else 'BAD'} equal-time counters: total={ce['rejections_total']} recorded={ce['rejections_recorded']}")
if not okc: FAIL.append("equal-time-counters")
pv_file("close-tolerance-conflict", R9 / "close-tolerance-conflict.json", [(1, "z.json", "accepted", None)], False, ["R.close_tolerance_conflict"],
        note="R9: a close record claiming 1000 ms cannot widen the preregistered 50 ms")
pv_file("inverted-close", R9 / "inverted-close.json", [], False, ["R.close_inverted"], note="R9: confirmation before request")
d_pre = json.loads((R9 / "inverted-close.json").read_text()); d_pre["close"].update(requested_ms=d_pre["close"]["deadline_ms"] - 10, confirmed_ms=d_pre["close"]["deadline_ms"] - 5)
Path(EX / "_premature.json").write_text(json.dumps(d_pre))
pv_file("premature-deadline-close", EX / "_premature.json", [], False, ["R.close_premature"], note="a deadline close requested before D cannot pose as an at-deadline snapshot")
(EX / "_premature.json").unlink()
pv_file("capture-id-conflict", R9 / "same-capture-id-different-content.json", [(1, "a.json", "accepted", None)], True, ["R.capture_id_conflict"],
        note="R9: same capture_id with different content is an integrity error, not a new candidate and not a new seq")
(EX / "protocol-vectors.json").write_text(json.dumps(VEC, indent=1) + "\n")
print(f"{'OK ' if len(VEC) == 14 else 'BAD'} protocol vectors published: {len(VEC)}")
if len(VEC) != 14: FAIL.append("vector-count")

# ---------------------------------------------------------------- job expansion, run identity, ledger admission
base_rs = {"schema": "lab/runspec@4", "idempotency_key": "demo:bga-ding-replica:0001", "package": "sha256:" + "2" * 64, "rules": ref.digest(CASES["appendix-a-units"]["rules"]),
           "instances": [ref.digest(appA)], "artifact": {"bundle": "sha256:" + "3" * 64, "entry": ["python3", "-I", "-m", "bga.solve"],
                                                         "resources": [{"path": "weights/none.txt", "digest": "sha256:" + "4" * 64}]},
           "params": {"pop": 40, "iters": 100, "lrt_ratio": "0.80"}, "seeds": [101, 102, 103], "design": "cross", "protocol": dict(PROTO),
           "budget": {"scope": "per_child_run", "cpu_seconds": 60, "wall_seconds": 90, "total_wall_seconds": 120, "mem_mib": 2048, "threads": 1, "counted_phases": ["load", "solve"]}}
(RT / "runspec.json").write_bytes(ref.jcs(base_rs)); vcheck(base_rs, "runtime runspec@4")
REG = {ref.digest(appA): appA}
def to4(path):
    r = json.loads(Path(path).read_text()); r["schema"] = "lab/runspec@4"; r["protocol"]["close_tolerance_ms"] = 50; return r
b60, b600 = to4(R8 / "budget60.json"), to4(R8 / "budget600.json")
i60, i600 = (ref.child_run_id(x, x["instances"][0], x["seeds"][0]) for x in (b60, b600))
print(f"{'OK ' if i60 != i600 else 'BAD'} budget 60 vs 600 -> distinct run ids {i60} / {i600}")
if i60 == i600: FAIL.append("run-id")
tiny = to4(R8 / "tiny-protocol-budget.json")
kids, errs = ref.expand(tiny, REG)
print(f"{'OK ' if [e[0] for e in errs] == ['P.protocol_bytes'] and not kids else 'BAD'} R8 tiny-protocol-budget rejected at expansion (never reported as R.bytes against the algorithm): {errs}")
if [e[0] for e in errs] != ["P.protocol_bytes"]: FAIL.append("tiny-protocol-budget")
ledger = {"keys": {}, "runs": {}}
a1 = ref.admit(ledger, base_rs, REG)
retry = to4(R8 / "retry-key.json"); retry["protocol"] = dict(base_rs["protocol"]); retry["rules"] = base_rs["rules"]; retry["instances"] = base_rs["instances"]
a2 = ref.admit(ledger, retry, REG)
conflict = copy.deepcopy(base_rs); conflict["params"]["pop"] = 80
a3 = ref.admit(ledger, conflict, REG)
fake = copy.deepcopy(base_rs); fake["idempotency_key"] = "demo:collision-probe:0001"; fake["params"]["pop"] = 81
kid0 = ref.expand(fake, REG)[0][0]["run_id"]; ledger["runs"][kid0] = "sha256:" + "f" * 64   # plant a different derivation under the same short id
a4 = ref.admit(ledger, fake, REG)
ok = (len(a1["new"]) == 3 and not a1["errors"] and len(a2["reused"]) == 3 and not a2["new"] and not a2["errors"]
      and [e[0] for e in a3["errors"]] == ["P.idempotency_conflict"] and [e[0] for e in a4["errors"]] == ["P.run_id_collision"])
print(f"{'OK ' if ok else 'BAD'} admission: new={len(a1['new'])}; retry key with same spec reuses {len(a2['reused'])}; same key + different spec -> {[e[0] for e in a3['errors']]}; short-id clash -> {[e[0] for e in a4['errors']]}")
if not ok: FAIL.append("admission")

# ---------------------------------------------------------------- canonicalization vectors (raw + canonical digests)
vec = []
def addvec(name, raw, note=""):
    try:
        o = ref.strict_loads(raw)
        vec.append({"name": name, "input_hex": raw.hex(), "accept": True, "raw_sha256": hashlib.sha256(raw).hexdigest(),
                    "jcs": ref.jcs(o).decode(), "jcs_sha256": hashlib.sha256(ref.jcs(o)).hexdigest(), "note": note})
    except ref.Reject as e:
        vec.append({"name": name, "input_hex": raw.hex(), "accept": False, "reason": str(e), "note": note})
addvec("ok-simple", b'{"b":1,"a":[2,1]}')
addvec("ok-reordered-keys", b'{"a":[2,1],"b":1}')
addvec("ok-whitespace", b'{ "a" : [2, 1],\n  "b" : 1 }\n', "raw digest differs, JCS digest equals ok-simple")
addvec("ok-safe-int-max", b'{"n":9007199254740991}')
addvec("ok-surrogate-pair", b'{"s":"\\ud83d\\ude00"}', "a valid escaped pair decodes to U+1F600")
addvec("ok-utf8-text", '{"m":"零缓冲"}'.encode())
for name, raw in [("reject-float", b'{"p":1.0}'), ("reject-exp", b'{"p":1e0}'), ("reject-negzero", b'{"p":-0}'),
                  ("reject-safe-int-plus-1", b'{"n":9007199254740992}'), ("reject-dupkey", b'{"p":1,"p":2}'),
                  ("reject-dupkey-escaped", b'{"a":1,"\\u0061":2}'), ("reject-bom", b'\xef\xbb\xbf{"p":1}'), ("reject-nan", b'{"p":NaN}'),
                  ("reject-lone-surrogate", b'{"s":"\\ud800"}'), ("reject-bad-utf8", b'{"s":"\xc3\x28"}')]:
    addvec(name, raw)
vmap = {v["name"]: v for v in vec}
checks = [vmap["ok-simple"]["jcs_sha256"] == vmap["ok-reordered-keys"]["jcs_sha256"] == vmap["ok-whitespace"]["jcs_sha256"],
          vmap["ok-simple"]["raw_sha256"] != vmap["ok-whitespace"]["raw_sha256"],
          all(v["accept"] == v["name"].startswith("ok-") for v in vec)]
s1 = CASES["g11-none"]["schedule"]; s2 = copy.deepcopy(s1); s2["transports"].reverse(); s2["batches"].reverse()
raw1, raw2 = ref.jcs(s1), json.dumps(s2, indent=1).encode()
checks.append(ref.raw_digest(raw1) != ref.raw_digest(raw2) and ref.digest(ref.canonical_schedule(ref.strict_loads(raw1))) == ref.digest(ref.canonical_schedule(ref.strict_loads(raw2))))
vec.append({"name": "schedule-pair-raw-differs-canonical-equal", "a_hex": raw1.hex(), "b_hex": raw2.hex(),
            "a_raw_sha256": ref.raw_digest(raw1), "b_raw_sha256": ref.raw_digest(raw2), "canonical_sha256": ref.digest(ref.canonical_schedule(s1))})
(EX / "canon-vectors.json").write_text(json.dumps(vec, ensure_ascii=False, indent=1) + "\n")
print(f"{'OK ' if all(checks) else 'BAD'} canonicalization vectors ({len(vec)}): {checks}")
if not all(checks): FAIL.append("canon")

print("\nRESULT:", "ALL OK" if not FAIL else f"FAILURES {FAIL}")
sys.exit(1 if FAIL else 0)
