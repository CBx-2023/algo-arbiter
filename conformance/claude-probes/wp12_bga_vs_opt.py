"""Claude's independent WP12 probe: BGA vs proven optima (tiny-v1.1), and on unseen WP11 instances vs LBs."""
import json, os, sys, subprocess, tempfile, importlib.util, glob, time
from pathlib import Path
WT, MAIN = Path(sys.argv[1]), Path(sys.argv[2])
sp = importlib.util.spec_from_file_location("ref", MAIN / "spec/schema-v3/ding_m0_ref.py"); R = importlib.util.module_from_spec(sp); sp.loader.exec_module(R)
V = R.load_validators(MAIN / "spec/schema-v3/schemas")
sys.path.insert(0, str(MAIN)); from packages.scheduling.bounds import evaluate as lb_eval
PY = sys.executable
def run_bga(inst, rules, seed, wall):
    with tempfile.TemporaryDirectory() as td:
        td = Path(td); i, o, w = td / "in", td / "out", td / "work"
        for d in (i, o, w): d.mkdir()
        (i / "instance.json").write_bytes(R.jcs(inst)); (i / "rules.json").write_bytes(R.jcs(rules))
        (i / "params.json").write_text(json.dumps({"params": {}, "seed": seed, "run_id": "claude-probe", "wall_seconds": wall}))
        t0 = time.time()
        p = subprocess.run([PY, "-S", "-m", "solvers.bga", "--input-dir", str(i), "--output-dir", str(o), "--work-dir", str(w)],
                           cwd=WT, capture_output=True, timeout=wall + 60)
        el = time.time() - t0
        cands = sorted((o / "candidates").glob("*.json")) if (o / "candidates").is_dir() else []
        res = [R.judge(inst, rules, c.read_bytes(), V, None) for c in cands]
        if p.returncode not in (0,): print("   stderr:", p.stderr.decode()[-300:])
        return p.returncode, el, res
def summarize(name, inst, rules, seeds, wall, opt=None):
    lbs = lb_eval(inst, rules); lb = max([b["ticks"] for b in lbs.values() if b.get("status") == "ok" and b.get("ticks") is not None] or [0])
    bests, ncand, nvalid, bad_claim, rcs, els = [], 0, 0, 0, set(), []
    for s in seeds:
        rc, el, res = run_bga(inst, rules, s, wall); rcs.add(rc); els.append(el)
        ncand += len(res); v = [x for x in res if x["status"] == "valid"]; nvalid += len(v)
        bad_claim += sum(1 for x in res if x["status"] == "valid" and not x["objective_matches_claim"])
        bests.append(min((x["objective"] for x in v), default=None))
    best = min([b for b in bests if b is not None], default=None)
    flag = ""
    if opt is not None and best is not None and best < opt: flag = "  !!! BELOW PROVEN OPTIMUM"
    if best is not None and isinstance(lb, int) and best < lb: flag += "  !!! BELOW LOWER BOUND"
    gap = f"gap {100*(best-opt)/opt:5.1f}%" if (opt and best is not None) else ""
    print(f"{name:28s} OPT={opt!s:>4} LB={lb!s:>4} best/seed={bests} {gap} cands={ncand} valid={nvalid} claim_mismatch={bad_claim} rc={sorted(rcs)} wall={max(els):.1f}s{flag}")
mode = sys.argv[3]
if mode == "tiny":
    rel = MAIN / "packages/scheduling/releases/tiny-v1.1"; base = MAIN / "packages/scheduling"
    for e in json.load(open(rel / "catalog.json"))["entries"]:
        inst = R.strict_loads((base / e["instance"]["path"]).read_bytes()); rules = R.strict_loads((base / e["rules"]["path"]).read_bytes())
        ref = json.load(open(base / "refs" / e["instance"]["sha256"][7:] / e["rules"]["sha256"][7:] / "tiny-v1.1" / "reference.json"))
        summarize(e["name"], inst, rules, [1, 2, 3], 5, ref["optimal"]["objective"])
elif mode == "wp11":
    base = MAIN / "packages/scheduling/generator/sample_54"; cat = json.load(open(base / "catalog.json"))
    rules_all = {}
    for f in sorted(glob.glob(str(MAIN / "spec/schema-v3/examples/cases/*/rules.json"))):
        r = R.strict_loads(Path(f).read_bytes()); rules_all.setdefault(R.digest(r), r)
    want = {"n6_m6_L1": 0, "n10_m3_L1": 1, "n6_m3_L5": 0, "n10_m6_L2": 0, "n15_m3_L1": 1, "n6_m10_L1": 1}
    picks = [e for e in cat["entries"] if want.get(e["stratum_key"]) == e["seed"]]
    rl = sorted(rules_all.values(), key=lambda r: json.dumps(r, sort_keys=True))
    for k, e in enumerate(picks):
        inst = R.strict_loads((base / e["path"]).read_bytes()); rules = rl[k % len(rl)]
        summarize(f"{e['stratum_key']}_s{e['seed']} r{k % len(rl)}", inst, rules, [7, 8], 6)
