"""Build and validate the schema-v2 golden examples (profile ding-m0).

Run with an interpreter that has `jsonschema` (e.g. the colab-cli tool venv):
    <python> -I build_examples.py
Writes examples/<case>/*.json and examples/canon-vectors.json, then validates every file.
This is NOT the referee: schedules are constructed here and the expected verdicts are
carried over from the appA Gantt logic and Codex's R6 probe; the M0 checker must re-derive them.
"""
import hashlib, hmac, json, os, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMAS = HERE / "schemas"
EX = HERE / "examples"

# ---------- canonical JSON (JCS-compatible for the M0 value domain) ----------
class Reject(ValueError): pass
def _no_float(tok): raise Reject(f"non-integer number token {tok!r}")
def _no_const(tok): raise Reject(f"non-finite constant {tok!r}")
def _int(tok):
    if tok == "-0": raise Reject("negative zero")
    v = int(tok)
    if not (-(2**53 - 1) <= v <= 2**53 - 1): raise Reject(f"integer outside IEEE-754 safe range {tok}")  # per-field ranges live in the schemas
    return v
def _pairs(pairs):
    d = {}
    for k, v in pairs:
        if k in d: raise Reject(f"duplicate key {k!r}")
        d[k] = v
    return d
def strict_loads(b: bytes):
    if b.startswith(b"\xef\xbb\xbf"): raise Reject("UTF-8 BOM")
    s = b.decode("utf-8")  # raises on invalid UTF-8 / lone surrogates in bytes
    return json.loads(s, parse_float=_no_float, parse_constant=_no_const, parse_int=_int, object_pairs_hook=_pairs)
def jcs(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
def digest(obj, exclude=()):
    o = {k: v for k, v in obj.items() if k not in exclude}
    return "sha256:" + hashlib.sha256(jcs(o)).hexdigest()
def canonical_schedule(s):
    c = json.loads(json.dumps(s))
    c["transports"].sort(key=lambda t: (t["start"], t["end"], t["id"]))
    c["processes"].sort(key=lambda p: (p["start"], p["end"], p["op"]))
    for b in c["batches"]: b["ops"].sort(); b["virtual"].sort()
    c["batches"].sort(key=lambda b: (b["start"], b["id"]))
    c["virtual_units"].sort(key=lambda v: v["id"])
    return c

def write(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(jcs(obj))   # canonical bytes on disk; pretty-print with `python3 -m json.tool`

# ---------- shared rule sets ----------
def rules(id_, transport_time, unload):
    return {"schema": "fsp-bpm-lb-t/rules@2", "id": id_, "profile": "ding-m0",
            "transport_time": transport_time, "co_loading": False, "empty_travel": "ignored",
            "buffer": {"occupancy_unit": "lot", "in_transit_occupies": False, "initial": "all_real_lots_at_buffer_t0"},
            "discrete": {"reservation": "inbound_start_to_outbound_end"},
            "batch": {"duration": "max_member_p", "release": "after_all_members_leave", "capacity_applies_to": "loaded_qty",
                      "balance_predicate": "ding2024_layout",
                      "virtual": {"qty": 1, "supply_location": "buffer", "occupies_buffer": False, "reuse": False, "unload": unload}},
            "process": {"start": "at_or_after_arrival", "duration": "exact_p"},
            "completion": "last_route_op_end",
            "objective": {"name": "makespan", "scope": "real_jobs", "unit": "tick", "direction": "min"}}

# ---------- case 1: Ding 2024 Appendix A ----------
TT = [[0,3,6,6,6,4,6,5,7],[3,0,7,5,4,3,4,4,3],[6,7,0,3,6,3,5,6,3],[6,5,3,0,3,4,4,4,3],[6,4,6,3,0,7,5,3,3],
      [4,3,3,4,7,0,5,5,3],[6,4,5,4,5,5,0,6,3],[5,4,6,4,3,5,6,0,7],[7,3,3,3,3,3,3,7,0]]
OPS = [[1,1,18,21],[2,2,33,61],[3,0,0,67],[4,3,1,74],[5,0,0,80],[6,3,1,87],[7,0,0,93],[8,3,1,100],[9,0,0,106],[10,2,5,117],
       [11,1,30,154],[12,0,0,157],[13,8,150,335],[14,0,0,356],[15,1,18,377],[16,0,0,380],[17,4,2,388],[18,0,0,394],[19,4,2,402],
       [20,0,0,408],[21,4,2,416],[22,0,0,422],[23,2,11,439],[24,0,0,445],[25,5,32,481],[26,4,2,490],[27,5,32,529],[28,4,2,538],
       [29,5,32,577],[30,0,0,581],[31,6,50,637],[32,1,12,653],[33,0,0,656],[34,7,50,711],[35,0,0,716],[36,1,6,725],[37,0,0,728],
       [38,4,2,736],[39,0,0,742],[40,1,12,757],[41,0,0,760]]
appA_instance = {
    "schema": "fsp-bpm-lb-t/instance@2", "time_unit": "0.1min",
    "machines": [{"id": "M0", "kind": "buffer", "capacity_lots": 1}] + [{"id": f"M{k}", "kind": "discrete"} for k in range(1, 8)]
                + [{"id": "M8", "kind": "batch", "capacity": 12, "layout": "cross"}],
    "robot": {"id": "R1", "home": "M0"},
    "transport": {"order": [f"M{k}" for k in range(9)], "matrix": TT},
    "jobs": [{"id": "J1", "qty": 3, "route": [{"id": f"J1.{j}", "machine": f"M{k}", "p": p} for j, k, p, _ in OPS]}]}

def appA_schedule(rules_digest, per_unit):
    tr, pr, prov = [], [], []
    robot = prev_end = 0; prev = 0; n = 0
    def tid():
        nonlocal n; n += 1; return f"T{n}"
    def mult(frm, to, qty): return qty if (per_unit and 8 in (frm, to)) else 1
    for j, k, p, cp in OPS:
        if k == 8:
            s1 = max(prev_end, robot); e1 = s1 + TT[prev][8] * mult(prev, 8, 3)
            t1 = tid(); tr.append({"id": t1, "lot": "J1", "from": f"M{prev}", "to": "M8", "start": s1, "end": e1, "purpose": "route", "op": f"J1.{j}"})
            s2 = e1; e2 = s2 + TT[0][8] * mult(0, 8, 1)
            t2 = tid(); tr.append({"id": t2, "lot": "V1", "from": "SUPPLY", "to": "M8", "start": s2, "end": e2, "purpose": "balance_in", "batch": "B1"})
            robot = e2; bs = max(e1, e2)
            batch = {"id": "B1", "machine": "M8", "ops": [f"J1.{j}"], "virtual": ["V1"], "start": bs, "end": bs + p}
            pr.append({"op": f"J1.{j}", "start": bs, "end": bs + p, "batch": "B1"})
            prov += [{"ref": {"kind": "transport", "id": t1}, "field": "interval", "tag": "inferred" if per_unit else "derived",
                      "source": "per_unit_at_batch: TT x 3 tubes (not stated in paper)" if per_unit else "Table A.1 TT, single trip"},
                     {"ref": {"kind": "transport", "id": t2}, "field": "interval", "tag": "constructed",
                      "source": "balancing tube route not reported; Fig.1(b) shows a separate red J2 robot segment"},
                     {"ref": {"kind": "batch", "id": "B1"}, "field": "interval", "tag": "derived", "source": "start = last member arrival; p = 15 min"}]
            prev_end = bs + p; prev = 8
        else:
            s = max(prev_end, robot); e = s + TT[prev][k] * mult(prev, k, 3)
            t = tid(); tr.append({"id": t, "lot": "J1", "from": f"M{prev}", "to": f"M{k}", "start": s, "end": e, "purpose": "route", "op": f"J1.{j}"})
            robot = e
            pr.append({"op": f"J1.{j}", "start": e, "end": e + p})
            prov.append({"ref": {"kind": "transport", "id": t}, "field": "interval",
                         "tag": "inferred" if (per_unit and prev == 8) else "derived",
                         "source": "per_unit_at_batch: TT x 3 tubes (not stated in paper)" if (per_unit and prev == 8) else "Table A.1 TT; start = previous CP"})
            prev_end = e + p; prev = k
        end = pr[-1]["end"]
        prov.append({"ref": {"kind": "op", "id": f"J1.{j}"}, "field": "end", "tag": "reported" if end == cp else "constructed",
                     "source": f"Table A.2 j={j} CP={cp/10:g} min" + ("" if end == cp else f"; this rule gives {end/10:g}")})
    sched = {"schema": "fsp-bpm-lb-t/schedule@2", "instance": digest(appA_instance), "rules": rules_digest,
             "transports": tr, "processes": pr, "batches": [batch], "virtual_units": [{"id": "V1", "qty": 1, "batch": "B1"}],
             "claimed_objective": prev_end}
    return sched, prov

# ---------- case 2: G11 distinguishing pair (two consecutive batches) ----------
g11_instance = {
    "schema": "fsp-bpm-lb-t/instance@2", "time_unit": "0.1min",
    "machines": [{"id": "M0", "kind": "buffer", "capacity_lots": 2}, {"id": "M1", "kind": "discrete"},
                 {"id": "M2", "kind": "batch", "capacity": 2, "layout": "cross"}],
    "robot": {"id": "R1", "home": "M0"},
    "transport": {"order": ["M0", "M1", "M2"], "matrix": [[0, 1, 1], [1, 0, 1], [1, 1, 0]]},
    "jobs": [{"id": "J1", "qty": 1, "route": [{"id": "J1.1", "machine": "M2", "p": 10}, {"id": "J1.2", "machine": "M1", "p": 2}]},
             {"id": "J2", "qty": 2, "route": [{"id": "J2.1", "machine": "M2", "p": 10}]}]}
def g11_schedule(rules_digest, trip):
    tr = [{"id": "T1", "lot": "J1", "from": "M0", "to": "M2", "start": 0, "end": 1, "purpose": "route", "op": "J1.1"},
          {"id": "T2", "lot": "V1", "from": "SUPPLY", "to": "M2", "start": 1, "end": 2, "purpose": "balance_in", "batch": "B1"},
          {"id": "T3", "lot": "J1", "from": "M2", "to": "M1", "start": 12, "end": 13, "purpose": "route", "op": "J1.2"}]
    off = 0
    if trip:
        tr.append({"id": "T4", "lot": "V1", "from": "M2", "to": "SUPPLY", "start": 13, "end": 14, "purpose": "balance_out", "batch": "B1"}); off = 1
    tr.append({"id": f"T{4+off}", "lot": "J2", "from": "M0", "to": "M2", "start": 13 + off, "end": 14 + off, "purpose": "route", "op": "J2.1"})
    return {"schema": "fsp-bpm-lb-t/schedule@2", "instance": digest(g11_instance), "rules": rules_digest,
            "transports": tr,
            "processes": [{"op": "J1.1", "start": 2, "end": 12, "batch": "B1"}, {"op": "J1.2", "start": 13, "end": 15},
                          {"op": "J2.1", "start": 14 + off, "end": 24 + off, "batch": "B2"}],
            "batches": [{"id": "B1", "machine": "M2", "ops": ["J1.1"], "virtual": ["V1"], "start": 2, "end": 12},
                        {"id": "B2", "machine": "M2", "ops": ["J2.1"], "virtual": [], "start": 14 + off, "end": 24 + off}],
            "virtual_units": [{"id": "V1", "qty": 1, "batch": "B1"}], "claimed_objective": 24 + off}

# ---------- case 3: zero-buffer blocking (processing intervals do not overlap, reservation does) ----------
blk_instance = {
    "schema": "fsp-bpm-lb-t/instance@2", "time_unit": "0.1min",
    "machines": [{"id": "M0", "kind": "buffer", "capacity_lots": 2}, {"id": "M1", "kind": "discrete"},
                 {"id": "M2", "kind": "batch", "capacity": 2, "layout": "cross"}],
    "robot": {"id": "R1", "home": "M0"},
    "transport": {"order": ["M0", "M1", "M2"], "matrix": [[0, 1, 1], [1, 0, 1], [1, 1, 0]]},
    "jobs": [{"id": "J1", "qty": 1, "route": [{"id": "J1.1", "machine": "M1", "p": 4}, {"id": "J1.2", "machine": "M0", "p": 0}]},
             {"id": "J2", "qty": 1, "route": [{"id": "J2.1", "machine": "M1", "p": 2}]}]}
def blk_schedule(rules_digest):
    return {"schema": "fsp-bpm-lb-t/schedule@2", "instance": digest(blk_instance), "rules": rules_digest,
            "transports": [{"id": "T1", "lot": "J1", "from": "M0", "to": "M1", "start": 0, "end": 1, "purpose": "route", "op": "J1.1"},
                           {"id": "T2", "lot": "J2", "from": "M0", "to": "M1", "start": 5, "end": 6, "purpose": "route", "op": "J2.1"},
                           {"id": "T3", "lot": "J1", "from": "M1", "to": "M0", "start": 8, "end": 9, "purpose": "route", "op": "J1.2"}],
            "processes": [{"op": "J1.1", "start": 1, "end": 5}, {"op": "J2.1", "start": 6, "end": 8}, {"op": "J1.2", "start": 9, "end": 9}],
            "batches": [], "virtual_units": [], "claimed_objective": 9}

def expect(status, objective, viol=(), note=""):
    return {"schema": "lab/expect@1", "status": status, "objective": objective, "violations_include": list(viol), "note": note}

# ---------- instance-level semantic checks (I.*) ----------
def check_instance(inst):
    errs = []
    ms = {m["id"]: m for m in inst["machines"]}
    if len(ms) != len(inst["machines"]): errs.append("I.unique_ids machines")
    bufs = [m for m in inst["machines"] if m["kind"] == "buffer"]
    if len(bufs) != 1: errs.append("I.one_buffer")
    if "SUPPLY" in ms: errs.append("I.reserved_id SUPPLY")
    order, mat = inst["transport"]["order"], inst["transport"]["matrix"]
    if set(order) != set(ms): errs.append("I.order_bijection")
    if len(mat) != len(order) or any(len(r) != len(order) for r in mat): errs.append("I.matrix_shape")
    elif any(mat[i][i] != 0 for i in range(len(order))): errs.append("I.diag_zero")
    if inst["robot"]["home"] not in ms or ms[inst["robot"]["home"]]["kind"] != "buffer": errs.append("I.robot_home")
    ids = set()
    for j in inst["jobs"]:
        if j["id"] in ids: errs.append(f"I.unique_ids {j['id']}")
        ids.add(j["id"])
        for o in j["route"]:
            if o["id"] in ids: errs.append(f"I.unique_ids {o['id']}")
            ids.add(o["id"])
            m = ms.get(o["machine"])
            if m is None: errs.append(f"I.op_machine_known {o['id']}"); continue
            if m["kind"] == "buffer" and o["p"] != 0: errs.append(f"I.buffer_op_p0 {o['id']}")
            if m["kind"] == "batch" and j["qty"] > m["capacity"]: errs.append(f"I.qty_fits_batch {o['id']}")
    if bufs and len(inst["jobs"]) > bufs[0]["capacity_lots"]: errs.append("I.initial_buffer")
    return errs

def event_bounds(inst):
    batch_ids = {m["id"] for m in inst["machines"] if m["kind"] == "batch"}
    L = sum(len(j["route"]) for j in inst["jobs"])
    B = sum(1 for j in inst["jobs"] for o in j["route"] if o["machine"] in batch_ids)
    return {"transports": 2 * L + 2 * B, "processes": L, "batches": B, "virtual_units": B}

def main():
    from jsonschema import Draft202012Validator
    sch = {}
    for f in SCHEMAS.glob("*.schema.json"):
        s = json.loads(f.read_text()); Draft202012Validator.check_schema(s); sch[s["$id"]] = Draft202012Validator(s)
    by_schema = {"fsp-bpm-lb-t/instance@2": "urn:sapper-lab:fsp-bpm-lb-t:instance:2", "fsp-bpm-lb-t/rules@2": "urn:sapper-lab:fsp-bpm-lb-t:rules:2",
                 "fsp-bpm-lb-t/schedule@2": "urn:sapper-lab:fsp-bpm-lb-t:schedule:2", "lab/expect@1": "urn:sapper-lab:lab:expect:1",
                 "lab/provenance@1": "urn:sapper-lab:lab:provenance:1", "lab/verdict@2": "urn:sapper-lab:lab:verdict:2",
                 "lab/runspec@2": "urn:sapper-lab:lab:runspec:2", "lab/candidate-receipt@1": "urn:sapper-lab:lab:candidate-receipt:1"}

    files = {}
    R_units, R_trip = rules("appendix-a-units", "per_unit_at_batch", "none"), rules("appendix-a-trip", "per_trip", "none")
    for tag, R, per_unit, obj in [("units", R_units, True, 760), ("trip", R_trip, False, 732)]:
        s, prov = appA_schedule(digest(R), per_unit)
        assert s["claimed_objective"] == obj, (tag, s["claimed_objective"])
        d = EX / f"appendix-a-{tag}"
        files[d / "instance.json"] = appA_instance; files[d / "rules.json"] = R; files[d / "schedule.json"] = s
        files[d / "provenance.json"] = {"schema": "lab/provenance@1", "subject": digest(canonical_schedule(s)), "items": prov}
        files[d / "expect.json"] = expect("valid", obj, note=f"Ding 2024 Appendix A under transport_time={R['transport_time']}; "
                                          + ("all 41 completion times equal Table A.2" if per_unit else "j=1..12 equal Table A.2, later ones shift by -2.8 min"))
    Rn, Rt = rules("g11-none", "per_trip", "none"), rules("g11-trip", "per_trip", "trip_to_supply")
    for tag, R, trip, obj in [("none", Rn, False, 24), ("trip", Rt, True, 25)]:
        d = EX / f"g11-{tag}"
        files[d / "instance.json"] = g11_instance; files[d / "rules.json"] = R; files[d / "schedule.json"] = g11_schedule(digest(R), trip)
        files[d / "expect.json"] = expect("valid", obj)
    d = EX / "g11-rebind"   # the 'none' timetable judged under trip_to_supply: must fail, waiting longer cannot replace the missing trip
    files[d / "instance.json"] = g11_instance; files[d / "rules.json"] = Rt; files[d / "schedule.json"] = g11_schedule(digest(Rt), False)
    files[d / "expect.json"] = expect("infeasible", None, [
        {"code": "V.unload_missing", "refs": [{"kind": "virtual", "id": "V1"}, {"kind": "batch", "id": "B1"}]},
        {"code": "C5.batch_release", "resource": "M2", "refs": [{"kind": "batch", "id": "B1"}, {"kind": "transport", "id": "T4"}]}],
        "B1 is never released because V1 never leaves M2; T4 (J2 inbound) starts at 13")
    Rb = rules("blocked", "per_trip", "none"); d = EX / "zero-buffer-blocked"
    files[d / "instance.json"] = blk_instance; files[d / "rules.json"] = Rb; files[d / "schedule.json"] = blk_schedule(digest(Rb))
    files[d / "expect.json"] = expect("infeasible", None, [
        {"code": "C4.zero_buffer", "resource": "M1", "window": [5, 9], "refs": [{"kind": "transport", "id": "T2"}, {"kind": "transport", "id": "T3"}]}],
        "processing intervals J1.1=[1,5) and J2.1=[6,8) do not overlap, but J2 heads to M1 at 5 while J1 only leaves at 9")

    # one sample of each runtime schema (verdict signed with an openly published DEMO key — not a secret)
    s_blk = files[EX / "zero-buffer-blocked" / "schedule.json"]
    v = {"schema": "lab/verdict@2", "run_id": "demo-blocked", "attempt": 1, "candidate_seq": 1,
         "manifest": "sha256:" + "0" * 64, "instance": digest(blk_instance), "rules": digest(Rb), "checker": "sha256:" + "1" * 64,
         "schedule_raw": "sha256:" + hashlib.sha256(jcs(s_blk)).hexdigest(), "schedule_canonical": digest(canonical_schedule(s_blk)),
         "status": "infeasible", "objective": None, "claimed_objective": 9, "objective_matches_claim": None,
         "violations": [{"code": "C4.zero_buffer", "resource": "M1", "window": [5, 9],
                         "refs": [{"kind": "transport", "id": "T2"}, {"kind": "transport", "id": "T3"}],
                         "message": "J2 于 0.5 min 开始驶向 M1，但 J1 到 0.9 min 才被运离 M1（式 4 零缓冲）"}]}
    v["receipt"] = {"alg": "HMAC-SHA256", "key_id": "demo-key-not-secret", "signer": "referee-demo", "covers": "jcs(verdict minus receipt)",
                    "sig": hmac.new(b"demo-key-not-secret", jcs(v), hashlib.sha256).hexdigest()}
    files[EX / "runtime-samples" / "verdict.json"] = v
    files[EX / "runtime-samples" / "runspec.json"] = {
        "schema": "lab/runspec@2", "idempotency_key": "demo:bga-ding-replica:0001", "package": "sha256:" + "2" * 64, "rules": digest(R_units),
        "instances": [digest(appA_instance)], "artifact": {"bundle": "sha256:" + "3" * 64, "entry": "python -m bga.solve", "resources": []},
        "params": {"pop": 40, "iters": 100, "lrt_ratio": "0.80", "reset_threshold": "0.01"}, "seeds": [101, 102, 103], "design": "cross",
        "protocol": {"mode": "anytime", "selection": "best_valid_before_deadline", "max_candidates": 64, "min_interval_ms": 1000, "max_candidate_bytes": 4194304},
        "budget": {"scope": "per_child_run", "cpu_seconds": 60, "wall_seconds": 90, "mem_mib": 2048, "threads": 1, "counted_phases": ["load", "solve"]}}
    files[EX / "runtime-samples" / "candidate-receipt.json"] = {
        "schema": "lab/candidate-receipt@1", "run_id": "demo-blocked", "attempt": 1, "seq": 1, "received_at_ms": 1795600000123,
        "deadline_ms": 1795600090000, "raw_sha256": "sha256:" + hashlib.sha256(jcs(s_blk)).hexdigest(), "bytes": len(jcs(s_blk)), "status": "accepted"}

    for p, o in files.items(): write(p, o)

    # canonicalization test vectors
    vec = []
    for name, raw in [("ok-simple", b'{"b":1,"a":[2,1]}'), ("ok-reordered-keys", b'{"a":[2,1],"b":1}'),
                      ("reject-float", b'{"p":1.0}'), ("reject-exp", b'{"p":1e0}'), ("reject-negzero", b'{"p":-0}'),
                      ("reject-dupkey", b'{"p":1,"p":2}'), ("reject-bom", b'\xef\xbb\xbf{"p":1}'), ("reject-nan", b'{"p":NaN}')]:
        try:
            o = strict_loads(raw); vec.append({"name": name, "input_hex": raw.hex(), "accept": True, "jcs": jcs(o).decode(), "sha256": hashlib.sha256(jcs(o)).hexdigest()})
        except (Reject, ValueError) as e:
            vec.append({"name": name, "input_hex": raw.hex(), "accept": False, "reason": str(e)})
    (EX / "canon-vectors.json").write_text(json.dumps(vec, ensure_ascii=False, indent=1) + "\n")

    # validate everything that was written, re-reading the bytes strictly
    bad = 0
    for p in sorted(EX.rglob("*.json")):
        if p.name == "canon-vectors.json": continue
        o = strict_loads(p.read_bytes())
        errs = [e.message for e in sch[by_schema[o["schema"]]].iter_errors(o)]
        extra = []
        if o["schema"] == "fsp-bpm-lb-t/instance@2": extra = check_instance(o)
        if o["schema"] == "fsp-bpm-lb-t/schedule@2":
            inst = strict_loads((p.parent / "instance.json").read_bytes()); rl = strict_loads((p.parent / "rules.json").read_bytes())
            if o["instance"] != digest(inst): extra.append("S.ref instance digest")
            if o["rules"] != digest(rl): extra.append("S.ref rules digest")
            bnd = event_bounds(inst)
            for k in bnd:
                if len(o[k]) > bnd[k]: extra.append(f"R.events {k} {len(o[k])}>{bnd[k]}")
            extra_info = f"  events T={len(o['transports'])}/{bnd['transports']} P={len(o['processes'])}/{bnd['processes']}  {len(p.read_bytes())} B"
        else:
            extra_info = ""
        ok = not errs and not extra
        bad += not ok
        print(f"{'OK ' if ok else 'BAD'} {p.relative_to(EX)}  [{o['schema']}]{extra_info}" + ("" if ok else f"  {errs[:3]} {extra}"))
    for v_ in vec: print(f"vector {v_['name']:<18} {'accept' if v_['accept'] else 'reject: ' + v_['reason']}")
    sys.exit(1 if bad else 0)

if __name__ == "__main__":
    main()
