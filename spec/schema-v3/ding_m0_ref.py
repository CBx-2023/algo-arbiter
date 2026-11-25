"""ding-m0 v3 reference judge — a SPEC COMPANION, not the production referee.

It exists so that every golden expectation is produced by code that follows d2v3-schema.md
section by section, and can be cross-checked against hand-written expectations and against an
independently written probe. It is not streaming, not hardened, and has no Runner/signing.
"""
import hashlib, json
from pathlib import Path

SAFE = 2**53 - 1
INF = float("inf")
ABS_CAP = 32 * 1024 * 1024
MAX_DEPTH = 6
SUPPLY = "SUPPLY"

# ----------------------------------------------------------------- strict parsing / canonical form
class Reject(ValueError):
    pass

def _check_str(s):
    for ch in s:
        if 0xD800 <= ord(ch) <= 0xDFFF:
            raise Reject("lone surrogate in string")

def strict_loads(raw: bytes):
    if raw[:3] == b"\xef\xbb\xbf":
        raise Reject("UTF-8 BOM")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise Reject(f"invalid UTF-8: {e.reason}")
    def no_float(t): raise Reject(f"non-integer number token {t!r}")
    def no_const(t): raise Reject(f"non-finite constant {t!r}")
    def pint(t):
        if t == "-0": raise Reject("negative zero")
        v = int(t)
        if abs(v) > SAFE: raise Reject(f"integer outside +-(2^53-1): {t}")
        return v
    def pairs(ps):
        d = {}
        for k, v in ps:
            if k in d: raise Reject(f"duplicate key {k!r}")
            d[k] = v
        return d
    try:
        obj = json.loads(text, parse_float=no_float, parse_constant=no_const, parse_int=pint, object_pairs_hook=pairs)
    except json.JSONDecodeError as e:
        raise Reject(f"JSON syntax: {e.msg} at {e.pos}")
    stack = [obj]
    while stack:
        x = stack.pop()
        if isinstance(x, str): _check_str(x)
        elif isinstance(x, dict):
            for k, v in x.items(): _check_str(k); stack.append(v)
        elif isinstance(x, list): stack.extend(x)
    return obj

def depth(o):
    best, stack = 0, [(o, 1)]
    while stack:
        x, d = stack.pop()
        if isinstance(x, (dict, list)):
            best = max(best, d)
            stack.extend((v, d + 1) for v in (x.values() if isinstance(x, dict) else x))
    return best

def jcs(o) -> bytes:  # RFC 8785 for the M0 value domain (integers, ASCII ids, UTF-8 text without lone surrogates)
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

def digest(o) -> str:
    return "sha256:" + hashlib.sha256(jcs(o)).hexdigest()

def raw_digest(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()

def canonical_schedule(s):
    c = json.loads(json.dumps(s))
    c["transports"].sort(key=lambda t: (t["start"], t["end"], t["id"]))
    c["processes"].sort(key=lambda p: (p["start"], p["end"], p["op"]))
    for b in c["batches"]:
        b["ops"].sort(); b["virtual"].sort()
    c["batches"].sort(key=lambda b: (b["start"], b["id"]))
    c["virtual_units"].sort(key=lambda v: v["id"])
    return c

def signing_bytes(verdict):
    v = json.loads(json.dumps(verdict)); v["receipt"].pop("sig", None)
    return jcs(v)

# ----------------------------------------------------------------- v3.1 intake state machine (receipts) and selection
def intake(run_id, attempt, events, protocol, close):
    """Deterministic receipt issuance from trusted runner events (d2v3 section 9).
    events: [{capture_id, basis: live_capture|snapshot, file, captured_at_ms, complete, bytes, bytes_read, raw_sha256}]
    close:  {kind: exit|deadline, deadline_ms, requested_ms, confirmed_ms, tolerance_ms, snapshot_id}
    Returns (receipts, attempt_close_record, problems)."""
    P = protocol; fp, evs, problems = {}, [], []
    FP = ("basis", "file", "captured_at_ms", "complete", "bytes", "bytes_read", "raw_sha256")
    for e in events:                       # restart replay: the same capture event never yields a second receipt
        f = tuple(e.get(k) for k in FP)
        if e["capture_id"] in fp:
            if fp[e["capture_id"]] != f: problems.append(("R.capture_id_conflict", e["capture_id"]))   # same id, different event: integrity error
            continue
        fp[e["capture_id"]] = f; evs.append(e)
    live, snap = [], []
    for e in evs:
        if e["basis"] == "live_capture":
            if e["captured_at_ms"] >= close["requested_ms"]: problems.append(("R.capture_after_close", e["capture_id"])); continue
            live.append(e)
        else:
            if e["captured_at_ms"] != close["confirmed_ms"]: problems.append(("R.snapshot_time", e["capture_id"])); continue
            snap.append(e)
    order = sorted(live, key=lambda e: (e["captured_at_ms"], e["capture_id"])) + sorted(snap, key=lambda e: (e["file"], e["capture_id"]))
    acc, n_acc, acc_bytes, last, rej, seq, out = {}, 0, 0, None, 0, 0, []
    for e in order:
        if not e["complete"]: st = "unreadable"
        elif e["bytes"] > P["max_candidate_bytes"]: st = "oversize"
        elif e["raw_sha256"] in acc: st = "duplicate"
        elif e["basis"] == "live_capture" and last is not None and e["captured_at_ms"] - last < P["min_interval_ms"]: st = "rate_limited"
        elif n_acc >= P["max_candidates"] or acc_bytes + e["bytes"] > P["max_total_candidate_bytes"]: st = "over_quota"
        else: st = "accepted"
        if st != "accepted":
            rej += 1
            if rej > P["max_rejections"]: continue
        seq += 1
        out.append({"schema": "lab/candidate-receipt@3", "run_id": run_id, "attempt": attempt, "capture_id": e["capture_id"], "seq": seq,
                    "basis": e["basis"], "file": e["file"], "captured_at_ms": e["captured_at_ms"], "status": st,
                    "raw_sha256": e["raw_sha256"] if st not in ("unreadable", "oversize") else None,
                    "bytes": e["bytes"] if st != "unreadable" else None, "bytes_read": e["bytes_read"],
                    "duplicate_of_seq": acc[e["raw_sha256"]] if st == "duplicate" else None})
        if st == "accepted":
            acc[e["raw_sha256"]] = seq; n_acc += 1; acc_bytes += e["bytes"]; last = e["captured_at_ms"]
    tol = P["close_tolerance_ms"]                       # v3.1.1: the tolerance comes ONLY from the frozen runspec protocol
    sound = True
    if "tolerance_ms" in close and close["tolerance_ms"] != tol:
        problems.append(("R.close_tolerance_conflict", close["tolerance_ms"])); sound = False
    if close["confirmed_ms"] < close["requested_ms"]:
        problems.append(("R.close_inverted", close["confirmed_ms"])); sound = False
    if close["kind"] == "deadline":
        if close["requested_ms"] < close["deadline_ms"]:
            problems.append(("R.close_premature", close["requested_ms"])); sound = False
        within = sound and close["confirmed_ms"] - close["deadline_ms"] <= tol
    else:
        within = sound and close["requested_ms"] < close["deadline_ms"] and close["confirmed_ms"] <= close["deadline_ms"]
    rec = {"schema": "lab/attempt-close@1", "run_id": run_id, "attempt": attempt, "kind": close["kind"], "deadline_ms": close["deadline_ms"],
           "requested_ms": close["requested_ms"], "confirmed_ms": close["confirmed_ms"], "tolerance_ms": tol,
           "snapshot_id": close["snapshot_id"], "within_tolerance": within, "rejections_total": rej, "rejections_recorded": min(rej, P["max_rejections"])}
    return out, rec, problems

def bind_verdicts(receipts, verdicts_by_seq, manifest=None, checker=None):
    """v3.1.1: every ACCEPTED receipt must have exactly one verdict, and that verdict must name the same run, attempt,
    candidate seq and raw bytes. Returns a list of binding problems (empty = bound)."""
    p = []
    acc = {r["seq"]: r for r in receipts if r["status"] == "accepted"}
    for seq in sorted(set(acc) | set(verdicts_by_seq)):
        r, v = acc.get(seq), verdicts_by_seq.get(seq)
        if r is None: p.append(f"S.binding: verdict supplied for seq {seq}, which is not an accepted receipt"); continue
        if v is None: p.append(f"S.binding: accepted receipt seq {seq} has no verdict"); continue
        bad = [k for k, ok in (("run_id", v["run_id"] == r["run_id"]), ("attempt", v["attempt"] == r["attempt"]),
                               ("candidate_seq", v["candidate_seq"] == seq), ("schedule_raw", v["schedule_raw"] == r["raw_sha256"]),
                               ("manifest", manifest is None or v["manifest"] == manifest), ("checker", checker is None or v["checker"] == checker)) if not ok]
        if bad: p.append(f"S.binding: verdict under seq {seq} disagrees on {','.join(bad)}")
    ids = [id(v) for v in verdicts_by_seq.values()]
    if len(ids) != len(set(ids)) or len({digest(v) for v in verdicts_by_seq.values()}) != len(verdicts_by_seq):
        p.append("S.binding: the same verdict is indexed under more than one seq")
    return p

def select(receipts, verdicts_by_seq, rule, close_rec, manifest=None, checker=None):
    """verdicts_by_seq: {seq: verdict dict}. Returns (selection@2 or None, binding problems)."""
    sel = {"schema": "lab/selection@2", "run_id": close_rec["run_id"], "attempt": close_rec["attempt"], "rule": rule, "close": digest(close_rec)}
    if not close_rec["within_tolerance"]:
        return {**sel, "candidates": [], "outcome": "infra_failure", "selected_seq": None}, []
    prob = bind_verdicts(receipts, verdicts_by_seq, manifest, checker)
    if prob: return None, prob
    cands = [{"seq": r["seq"], "verdict": digest(verdicts_by_seq[r["seq"]]), "status": verdicts_by_seq[r["seq"]]["status"],
              "objective": verdicts_by_seq[r["seq"]]["objective"]} for r in receipts if r["status"] == "accepted"]
    if not cands: return {**sel, "candidates": [], "outcome": "no_submission", "selected_seq": None}, []
    valid = [c for c in cands if c["status"] == "valid"]
    if not valid: return {**sel, "candidates": cands, "outcome": "no_valid_candidate", "selected_seq": None}, []
    win = min(valid, key=lambda c: (c["objective"], c["seq"])) if rule == "best_valid_before_deadline" else max(valid, key=lambda c: c["seq"])
    return {**sel, "candidates": cands, "outcome": "selected", "selected_seq": win["seq"]}, []

def check_selection(selection, receipts, verdicts_by_seq, close_rec, manifest=None, checker=None):
    want, prob = select(receipts, verdicts_by_seq, selection["rule"], close_rec, manifest, checker)
    if prob: return prob
    return [] if want == selection else [f"S.selection_mismatch: expected outcome={want['outcome']} selected_seq={want['selected_seq']}"]

def receipt_semantics(rec, close_rec):
    """Cross-record checks a single-document schema cannot express."""
    p = []
    if rec["basis"] == "live_capture" and rec["captured_at_ms"] >= close_rec["requested_ms"]: p.append("R.capture_after_close")
    if rec["basis"] == "snapshot" and rec["captured_at_ms"] != close_rec["confirmed_ms"]: p.append("R.snapshot_time")
    if rec["status"] in ("accepted", "duplicate", "rate_limited", "over_quota") and rec["bytes_read"] != rec["bytes"]: p.append("R.partial_bytes")
    return p

# ----------------------------------------------------------------- v3.1 job expansion and ledger admission
def derivation(runspec, instance_digest, seed):
    return digest({"spec": spec_digest(runspec), "instance": instance_digest, "seed": seed})

def expand(runspec, instances_by_digest):
    errs, kids = [], []
    for d in runspec["instances"]:
        inst = instances_by_digest.get(d)
        if inst is None: errs.append(("P.instance_unregistered", d)); continue
        if runspec["protocol"]["max_candidate_bytes"] < byte_bound(inst):
            errs.append(("P.protocol_bytes", d))
        for seed in runspec["seeds"]:
            kids.append({"run_id": child_run_id(runspec, d, seed), "derivation": derivation(runspec, d, seed)})
    return (kids if not errs else []), errs

def admit(ledger, runspec, instances_by_digest):
    """ledger = {'keys': {idempotency_key: spec_digest}, 'runs': {run_id: derivation}} (mutated on success)."""
    sd = spec_digest(runspec); key = runspec["idempotency_key"]
    if key in ledger["keys"] and ledger["keys"][key] != sd:
        return {"errors": [("P.idempotency_conflict", key)], "new": [], "reused": []}
    kids, errs = expand(runspec, instances_by_digest)
    if errs: return {"errors": errs, "new": [], "reused": []}
    new, reused, errs = [], [], []
    for k in kids:
        have = ledger["runs"].get(k["run_id"])
        if have is None: new.append(k["run_id"])
        elif have == k["derivation"]: reused.append(k["run_id"])
        else: errs.append(("P.run_id_collision", k["run_id"]))
    if errs: return {"errors": errs, "new": [], "reused": []}
    ledger["keys"][key] = sd
    for k in kids: ledger["runs"].setdefault(k["run_id"], k["derivation"])
    return {"errors": [], "new": new, "reused": reused}

# ----------------------------------------------------------------- run identity
def spec_digest(runspec):
    return digest({k: v for k, v in runspec.items() if k != "idempotency_key"})

def child_run_id(runspec, instance_digest, seed):
    h = hashlib.sha256(jcs({"spec": spec_digest(runspec), "instance": instance_digest, "seed": seed})).hexdigest()
    return "r-" + h[:32]

# ----------------------------------------------------------------- schemas
def load_validators(schema_dir):
    from jsonschema import Draft202012Validator
    vs = {}
    for f in Path(schema_dir).glob("*.schema.json"):
        s = json.loads(f.read_text()); Draft202012Validator.check_schema(s)
        vs[s["properties"]["schema"]["const"]] = Draft202012Validator(s)
    return vs

# ----------------------------------------------------------------- registration (instance + rules)
def register(instance, rules, V):
    errs = []
    if list(V["fsp-bpm-lb-t/instance@3"].iter_errors(instance)): errs.append("I.schema")
    if list(V["fsp-bpm-lb-t/rules@3"].iter_errors(rules)): errs.append("U.profile")
    if errs: return errs
    M = {m["id"]: m for m in instance["machines"]}
    names = [m["id"] for m in instance["machines"]] + [j["id"] for j in instance["jobs"]] + [o["id"] for j in instance["jobs"] for o in j["route"]]
    if len(names) != len(set(names)): errs.append("I.unique_ids")
    if SUPPLY in names: errs.append("I.reserved_id")
    bufs = [m for m in instance["machines"] if m["kind"] == "buffer"]
    if len(bufs) != 1: errs.append("I.one_buffer"); return errs
    order, mat = instance["transport"]["order"], instance["transport"]["matrix"]
    if set(order) != set(M) or len(order) != len(M): errs.append("I.order_bijection")
    if len(mat) != len(order) or any(len(r) != len(order) for r in mat): errs.append("I.matrix_shape")
    else:
        n = len(order)
        if any(mat[i][i] != 0 for i in range(n)): errs.append("I.diag_zero")
        if any(mat[i][j] < 1 for i in range(n) for j in range(n) if i != j): errs.append("I.matrix_positive")
    if instance["robot"]["home"] != bufs[0]["id"]: errs.append("I.robot_home")
    for j in instance["jobs"]:
        for o in j["route"]:
            m = M.get(o["machine"])
            if m is None: errs.append("I.op_machine_known"); continue
            if m["kind"] == "buffer" and o["p"] != 0: errs.append("I.buffer_op_p0")
            if m["kind"] != "buffer" and o["p"] < 1: errs.append("I.positive_p")
            if m["kind"] == "batch" and j["qty"] > m["capacity"]: errs.append("I.qty_fits_batch")
    if len(instance["jobs"]) > bufs[0]["capacity_lots"]: errs.append("I.initial_buffer")
    if byte_bound(instance) > ABS_CAP: errs.append("I.too_large")
    return sorted(set(errs))

def bounds(instance):
    kinds = {m["id"]: m["kind"] for m in instance["machines"]}
    L = sum(len(j["route"]) for j in instance["jobs"])
    B = sum(1 for j in instance["jobs"] for o in j["route"] if kinds.get(o["machine"]) == "batch")
    return {"transports": 2 * L + 2 * B, "processes": L, "batches": B, "virtual_units": B, "L": L, "B": B}

def byte_bound(instance):
    b = bounds(instance)
    return 512 * (3 * b["L"] + 4 * b["B"]) + 65536

# ----------------------------------------------------------------- judge
def _v(code, refs, resource=None, window=None, message=""):
    d = {"code": code, "refs": refs, "message": message}
    if resource is not None: d["resource"] = resource
    if window is not None: d["window"] = [window[0], None if window[1] == INF else window[1]]
    return d
def R(kind, id_): return {"kind": kind, "id": id_}

def _out(status, violations=(), objective=None, claimed=None):
    vs = sorted(violations, key=lambda v: (v["code"], json.dumps(v["refs"]), v.get("resource", ""), json.dumps(v.get("window"))))
    seen, uniq = set(), []
    for v in vs:
        k = (v["code"], json.dumps(v["refs"]), v.get("resource"), json.dumps(v.get("window")))
        if k not in seen: seen.add(k); uniq.append(v)
    return {"status": status, "objective": objective, "claimed_objective": claimed,
            "objective_matches_claim": (objective == claimed) if status == "valid" else None, "violations": uniq}

def judge(instance, rules, raw: bytes, V, max_candidate_bytes=None):
    # stage 0: byte admission
    limit = min(byte_bound(instance), ABS_CAP, max_candidate_bytes or ABS_CAP)
    if len(raw) > limit:
        return _out("resource_limit", [_v("R.bytes", [], message=f"{len(raw)} > {limit} bytes")])
    # stage 1: strict parse
    try:
        s = strict_loads(raw)
    except Reject as e:
        return _out("invalid_format", [_v("S.parse", [], message=str(e))])
    if depth(s) > MAX_DEPTH:
        return _out("resource_limit", [_v("R.depth", [], message=f"depth {depth(s)} > {MAX_DEPTH}")])
    # stage 2: schema
    errs = list(V["fsp-bpm-lb-t/schedule@3"].iter_errors(s))
    if errs:
        return _out("invalid_format", [_v("S.schema", [], message="; ".join(sorted(e.message for e in errs))[:1900])])
    claimed = s["claimed_objective"]
    # stage 3: instance-derived counts
    bd = bounds(instance)
    over = [k for k in ("transports", "processes", "batches", "virtual_units") if len(s[k]) > bd[k]]
    if over:
        return _out("resource_limit", [_v("R.events", [], message=", ".join(f"{k} {len(s[k])}>{bd[k]}" for k in over))])
    # stage 4: structure
    st = _structure(instance, rules, s)
    if st:
        return _out("invalid_format", st, claimed=claimed)
    # stage 5: physics
    ph, obj = _physics(instance, rules, s)
    if ph:
        return _out("infeasible", ph, claimed=claimed)
    return _out("valid", [], objective=obj, claimed=claimed)

def _structure(inst, rules, s):
    V = []
    if s["instance"] != digest(inst): V.append(_v("S.ref", [], message="schedule.instance does not match the registered instance digest"))
    if s["rules"] != digest(rules): V.append(_v("S.ref", [], message="schedule.rules does not match the registered rules digest"))
    if V: return V
    M = {m["id"]: m for m in inst["machines"]}
    jobs = {j["id"]: j for j in inst["jobs"]}
    ops, owner, idx = {}, {}, {}
    for j in inst["jobs"]:
        for k, o in enumerate(j["route"]):
            ops[o["id"]] = o; owner[o["id"]] = j["id"]; idx[o["id"]] = k
    T, P, B, VU = s["transports"], s["processes"], s["batches"], s["virtual_units"]
    # one global namespace
    uses = {}
    for kind, ids in (("machine", M), ("job", jobs), ("op", ops), ("transport", [t["id"] for t in T]),
                      ("batch", [b["id"] for b in B]), ("virtual", [v["id"] for v in VU])):
        for i in ids: uses.setdefault(i, []).append(kind)
    uses.setdefault(SUPPLY, []).append("reserved")
    for i, ks in sorted(uses.items()):
        if len(ks) > 1:
            V.append(_v("S.dup_id", [R(k, i) for k in sorted(k for k in ks if k != "reserved")], message=f"id {i!r} used as {sorted(ks)}"))
    if V: return V
    bat = {b["id"]: b for b in B}; vir = {v["id"]: v for v in VU}
    locs = set(M) | {SUPPLY}
    for t in T:
        bad = []
        if t["lot"] not in jobs and t["lot"] not in vir: bad.append("lot")
        if t["from"] not in locs: bad.append("from")
        if t["to"] not in locs: bad.append("to")
        link = {"route": "op", "unblock": "after_op", "balance_in": "batch", "balance_out": "batch"}[t["purpose"]]
        if t[link] not in (ops if link != "batch" else bat): bad.append(link)
        if bad: V.append(_v("S.ref", [R("transport", t["id"])], message="unknown " + ",".join(bad)))
    for p in P:
        if p["op"] not in ops or ("batch" in p and p["batch"] not in bat):
            V.append(_v("S.ref", [R("op", p["op"])], message="process refers to unknown op/batch"))
    for b in B:
        if b["machine"] not in M or any(o not in ops for o in b["ops"]) or any(x not in vir for x in b["virtual"]):
            V.append(_v("S.ref", [R("batch", b["id"])], message="batch refers to unknown machine/op/virtual"))
    for v in VU:
        if v["batch"] not in bat: V.append(_v("S.ref", [R("virtual", v["id"])], message="virtual unit refers to unknown batch"))
    if V: return V
    # ownership
    for t in T:
        p = t["purpose"]
        if p in ("route", "unblock"):
            op = t["op"] if p == "route" else t["after_op"]
            if t["lot"] not in jobs or owner[op] != t["lot"]:
                V.append(_v("S.owner", [R("transport", t["id"]), R("op", op)], message=f"lot {t['lot']} does not own {op}"))
        else:
            if t["lot"] not in vir or vir[t["lot"]]["batch"] != t["batch"]:
                V.append(_v("S.owner", [R("transport", t["id"]), R("batch", t["batch"])], message=f"lot {t['lot']} is not the virtual unit of {t['batch']}"))
    if V: return V
    buf = next(m["id"] for m in inst["machines"] if m["kind"] == "buffer")
    kind = lambda loc: M[loc]["kind"] if loc in M else "supply"
    # transport endpoints and per-link multiplicity
    route_of, unblock_of, bin_of, bout_of = {}, {}, {}, {}
    for t in T:
        if t["from"] == t["to"]: V.append(_v("S.self_transport", [R("transport", t["id"])]))
        p = t["purpose"]
        if p == "route":
            if t["to"] != ops[t["op"]]["machine"] or SUPPLY in (t["from"], t["to"]): V.append(_v("S.endpoint", [R("transport", t["id"])]))
            route_of.setdefault(t["op"], []).append(t)
        elif p == "unblock":
            if t["from"] != ops[t["after_op"]]["machine"] or t["to"] != buf: V.append(_v("S.endpoint", [R("transport", t["id"])]))
            unblock_of.setdefault(t["after_op"], []).append(t)
        elif p == "balance_in":
            if t["from"] != SUPPLY or t["to"] != bat[t["batch"]]["machine"]: V.append(_v("S.endpoint", [R("transport", t["id"])]))
            bin_of.setdefault(t["lot"], []).append(t)
        else:
            if t["from"] != bat[t["batch"]]["machine"] or t["to"] != SUPPLY: V.append(_v("S.endpoint", [R("transport", t["id"])]))
            bout_of.setdefault(t["lot"], []).append(t)
    for op, ts in sorted(unblock_of.items()):
        j = jobs[owner[op]]; k = idx[op]; nxt = j["route"][k + 1] if k + 1 < len(j["route"]) else None
        if len(ts) > 1 or kind(ops[op]["machine"]) == "buffer" or (nxt is not None and kind(nxt["machine"]) == "buffer"):
            for t in ts: V.append(_v("S.unblock_illegal", [R("transport", t["id"]), R("op", op)]))
    for table in (bin_of, bout_of):
        for lot in sorted(table):
            if len(table[lot]) > 1:
                V.append(_v("S.balance_multiplicity", [R("virtual", lot)]))
    # route coverage: transport required iff the lot is not already at the op machine
    for j in inst["jobs"]:
        for k, o in enumerate(j["route"]):
            if k == 0: need = o["machine"] != buf
            else:
                prev = j["route"][k - 1]
                need = o["machine"] != prev["machine"] or prev["id"] in unblock_of
            have = route_of.get(o["id"], [])
            if need and not have: V.append(_v("S.route_missing", [R("op", o["id"])]))
            if len(have) > (1 if need else 0):
                for t in (have[1:] if need else have): V.append(_v("S.route_extra", [R("transport", t["id"]), R("op", o["id"])]))
    # processes
    seen = {}
    for p in P: seen.setdefault(p["op"], []).append(p)
    for op in ops:
        if op not in seen: V.append(_v("S.process_missing", [R("op", op)]))
        elif len(seen[op]) > 1: V.append(_v("S.process_duplicate", [R("op", op)]))
    in_batch = {}
    for b in B:
        if kind(b["machine"]) != "batch": V.append(_v("S.batch_membership", [R("batch", b["id"])], message="batch machine is not a batch machine"))
        seen_job = set()
        for op in sorted(b["ops"], key=lambda o: (owner[o], idx[o])):
            in_batch.setdefault(op, []).append(b["id"])
            if ops[op]["machine"] != b["machine"]: V.append(_v("S.batch_membership", [R("op", op), R("batch", b["id"])], message="op machine differs from batch machine"))
            if owner[op] in seen_job: V.append(_v("S.batch_membership", [R("op", op), R("batch", b["id"])], message="job already has an op in this batch"))
            seen_job.add(owner[op])
    for op, o in ops.items():
        is_b = kind(o["machine"]) == "batch"; bl = in_batch.get(op, [])
        if is_b and len(bl) != 1: V.append(_v("S.batch_membership", [R("op", op)], message=f"batch-machine op listed in {len(bl)} batches"))
        if not is_b and bl: V.append(_v("S.batch_membership", [R("op", op)], message="non-batch op listed in a batch"))
        for p in seen.get(op, []):
            want = bl[0] if (is_b and len(bl) == 1) else None
            if p.get("batch") != want: V.append(_v("S.process_batch", [R("op", op)]))
    listed = {}
    for b in B:
        for x in b["virtual"]: listed.setdefault(x, []).append(b["id"])
    for vid, v in vir.items():
        for bid in listed.get(vid, []):
            if bid != v["batch"]: V.append(_v("S.virtual_membership", [R("virtual", vid), R("batch", bid)]))
        if v["batch"] not in listed.get(vid, []): V.append(_v("S.virtual_membership", [R("virtual", vid), R("batch", v["batch"])]))
    return V

def _ding2024(layout, c, q):
    return (q % 2 == 0) if layout == "cross" else (q not in (1, c - 1))

def _sweep(items, start, end, on_overlap):
    """items sorted by (start, end, key); report (holder, item) whenever item starts before the running max end."""
    holder = None
    for it in items:
        if holder is not None and start(it) < end(holder):
            on_overlap(holder, it)
        if holder is None or end(it) > end(holder):
            holder = it

def _physics(inst, rules, s):
    V = []
    M = {m["id"]: m for m in inst["machines"]}
    order = {mid: i for i, mid in enumerate(inst["transport"]["order"])}
    TT = inst["transport"]["matrix"]
    buf = next(m["id"] for m in inst["machines"] if m["kind"] == "buffer")
    kind = lambda loc: M[loc]["kind"] if loc in M else "supply"
    jobs = {j["id"]: j for j in inst["jobs"]}
    ops, owner = {}, {}
    for j in inst["jobs"]:
        for o in j["route"]: ops[o["id"]] = o; owner[o["id"]] = j["id"]
    T, P, B, VU = s["transports"], s["processes"], s["batches"], s["virtual_units"]
    proc = {p["op"]: p for p in P}
    vir = {v["id"]: v for v in VU}
    qty = {**{j: jobs[j]["qty"] for j in jobs}, **{v: 1 for v in vir}}
    route_of = {t["op"]: t for t in T if t["purpose"] == "route"}
    unblock_of = {t["after_op"]: t for t in T if t["purpose"] == "unblock"}
    bin_of = {t["lot"]: t for t in T if t["purpose"] == "balance_in"}
    bout_of = {t["lot"]: t for t in T if t["purpose"] == "balance_out"}
    per_unit = rules["transport_time"] == "per_unit_at_batch"
    unload = rules["batch"]["virtual"]["unload"]
    ix = lambda loc: order[buf if loc == SUPPLY else loc]
    # C6 transport time
    for t in T:
        mult = qty[t["lot"]] if (per_unit and "batch" in (kind(t["from"]), kind(t["to"]))) else 1
        want = TT[ix(t["from"])][ix(t["to"])] * mult
        if t["end"] - t["start"] != want:
            V.append(_v("C6.transport_time", [R("transport", t["id"])], message=f"expected {want}, got {t['end'] - t['start']}"))
    # C3 robot
    rob = inst["robot"]["id"]
    Ts = sorted(T, key=lambda t: (t["start"], t["end"], t["id"]))
    _sweep(Ts, lambda t: t["start"], lambda t: t["end"],
           lambda h, t: V.append(_v("C3.robot_overlap", [R("transport", h["id"]), R("transport", t["id"])], rob, (t["start"], min(h["end"], t["end"])))))
    # per real lot: path, precedence, arrival, durations, unblock timing; collect discrete visits and buffer presence
    visits = {}      # machine -> list of dicts
    presence = []    # (start, end, job)
    for jid, j in jobs.items():
        seq = sorted((t for t in T if t["lot"] == jid), key=lambda t: (t["start"], t["end"], t["id"]))
        loc, since, open_visit = buf, 0, None
        for t in seq:
            if t["from"] != loc: V.append(_v("C2.path", [R("transport", t["id"])], message=f"lot {jid} is at {loc}, not {t['from']}"))
            if kind(loc) == "buffer": presence.append((since, t["start"], jid))
            if kind(t["from"]) == "discrete" and open_visit and open_visit["machine"] == t["from"]:
                open_visit["end"] = t["end"]; open_visit["outbound"] = t["id"]; open_visit = None
            loc = t["to"]
            if kind(loc) == "buffer": since = t["end"]
            if kind(loc) == "discrete":
                open_visit = {"machine": loc, "start": t["start"], "end": INF, "inbound": t["id"], "outbound": None, "lot": jid, "last_op": None}
                visits.setdefault(loc, []).append(open_visit)
        if kind(loc) == "buffer": presence.append((since, INF, jid))
        for v in visits.values():
            for vis in v:
                if vis["lot"] == jid and vis["outbound"] is None:
                    vis["last_op"] = [o["id"] for o in j["route"] if o["machine"] == vis["machine"]][-1]
        prev_end = 0
        for k, o in enumerate(j["route"]):
            p = proc[o["id"]]; rt = route_of.get(o["id"])
            if rt is not None:
                if k > 0 and rt["start"] < prev_end:
                    V.append(_v("C2.route_order", [R("transport", rt["id"]), R("op", j["route"][k - 1]["id"])]))
                arrival, arr_ref = rt["end"], R("transport", rt["id"])
            else:
                arrival, arr_ref = prev_end, (R("op", j["route"][k - 1]["id"]) if k > 0 else None)
            if kind(o["machine"]) != "batch":
                if p["start"] < arrival:
                    V.append(_v("C7.wait_for_arrival", [R("op", o["id"])] + ([arr_ref] if arr_ref else [])))
                if p["end"] - p["start"] != o["p"]:
                    V.append(_v("C8.process_duration", [R("op", o["id"])]))
            ub = unblock_of.get(o["id"])
            if ub is not None and ub["start"] < p["end"]:
                V.append(_v("C2.unblock", [R("transport", ub["id"]), R("op", o["id"])]))
            prev_end = p["end"]
    # C4 zero buffer on discrete machines
    for m, vs in sorted(visits.items()):
        vs.sort(key=lambda v: (v["start"], v["end"], v["lot"]))
        def c4(h, v, m=m):
            prev = R("transport", h["outbound"]) if h["outbound"] else R("op", h["last_op"])
            V.append(_v("C4.zero_buffer", [R("transport", v["inbound"]), prev], m, (v["start"], h["end"])))
        _sweep(vs, lambda v: v["start"], lambda v: v["end"], c4)
    # C0 buffer capacity (half-open; departures before arrivals at equal time)
    cap = M[buf]["capacity_lots"]
    ev = []
    for a, b, jid in presence:
        if b > a: ev += [(a, 1, jid), (b, -1, jid)]
    ev.sort(key=lambda e: (e[0], e[1]))
    here, over_from = set(), None
    for t, d, jid in ev:
        (here.add if d > 0 else here.discard)(jid)
        if len(here) > cap and over_from is None:
            over_from = (t, sorted(here))
        elif len(here) <= cap and over_from is not None:
            V.append(_v("C0.buffer_capacity", [R("job", x) for x in over_from[1]], buf, (over_from[0], t))); over_from = None
    # batches
    occ = {}
    for b in B:
        bid, m = b["id"], b["machine"]; c = M[m]["capacity"]
        members = b["ops"]
        arrivals, inbound_starts = [], []
        for op in members:
            jid = owner[op]; rt = route_of.get(op)
            if rt is not None:
                arrivals.append((rt["end"], R("transport", rt["id"]))); inbound_starts.append((rt["start"], rt["id"]))
            else:
                k = [o["id"] for o in jobs[jid]["route"]].index(op)
                prev = jobs[jid]["route"][k - 1]["id"] if k > 0 else None
                arrivals.append((proc[prev]["end"] if prev else 0, R("op", prev) if prev else R("op", op)))
        for vid in b["virtual"]:
            vin = bin_of.get(vid)
            if vin is None:
                V.append(_v("V.supply_missing", [R("virtual", vid), R("batch", bid)]))
            else:
                arrivals.append((vin["end"], R("transport", vin["id"]))); inbound_starts.append((vin["start"], vin["id"]))
        for a, rref in arrivals:
            if b["start"] < a: V.append(_v("C9.batch_sync", [R("batch", bid), rref]))
        for op in members:
            p = proc[op]
            if (p["start"], p["end"]) != (b["start"], b["end"]): V.append(_v("C9.batch_sync", [R("batch", bid), R("op", op)]))
        if b["end"] - b["start"] != max(ops[op]["p"] for op in members): V.append(_v("C10.batch_duration", [R("batch", bid)]))
        r = sum(jobs[owner[op]]["qty"] for op in members)
        loaded = r + len(b["virtual"])
        if loaded > c: V.append(_v("C13.capacity", [R("batch", bid)]))
        need = 0 if _ding2024(M[m]["layout"], c, r) else (1 if (r + 1 <= c and _ding2024(M[m]["layout"], c, r + 1)) else None)
        if need is None or len(b["virtual"]) != need: V.append(_v("B.balance", [R("batch", bid)]))
        # release time
        rel = []
        for op in members:
            jid = owner[op]; route = jobs[jid]["route"]; k = [o["id"] for o in route].index(op)
            # v3.1: the member leaves the batch machine with the FIRST departure of this visit:
            # an unblock after the batch op (terminal or not) precedes any later route; otherwise the next op's route.
            # If the next op stays on the same batch machine there is no departure (no in-place hand-over in M0) -> never.
            nxt = route_of.get(route[k + 1]["id"]) if k + 1 < len(route) else None
            out = unblock_of.get(op) or nxt
            rel.append(out["end"] if out else INF)
        for vid in b["virtual"]:
            vout = bout_of.get(vid)
            if unload == "none":
                if vout is not None: V.append(_v("V.unload_forbidden", [R("virtual", vid), R("transport", vout["id"])]))
                rel.append(b["end"])
            else:
                if vout is None:
                    V.append(_v("V.unload_missing", [R("virtual", vid), R("batch", bid)])); rel.append(INF)
                else:
                    if vout["start"] < b["end"]: V.append(_v("V.unload_early", [R("virtual", vid), R("transport", vout["id"])]))
                    rel.append(vout["end"])
        first = min(inbound_starts) if inbound_starts else (b["start"], None)
        occ.setdefault(m, []).append({"batch": bid, "start": first[0], "first_inbound": first[1], "release": max(rel) if rel else b["end"]})
    for m, bs in sorted(occ.items()):
        bs.sort(key=lambda x: (x["start"], x["release"], x["batch"]))
        def c5(h, x, m=m):
            third = [R("transport", x["first_inbound"])] if x["first_inbound"] else []
            V.append(_v("C5.batch_release", [R("batch", h["batch"]), R("batch", x["batch"])] + third, m, (x["start"], h["release"])))
        _sweep(bs, lambda x: x["start"], lambda x: x["release"], c5)
    objective = max(proc[j["route"][-1]["id"]]["end"] for j in inst["jobs"])
    return V, objective
