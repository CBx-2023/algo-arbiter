"""Claude's WP12b probe: default decoder byte-identical to main; extended decoder valid and never below OPT/LB."""
import json, sys, subprocess, tempfile, importlib.util, glob, filecmp
from pathlib import Path
NEW, MAIN = Path(sys.argv[1]), Path(sys.argv[2])
sp = importlib.util.spec_from_file_location("ref", MAIN / "spec/schema-v3/ding_m0_ref.py"); R = importlib.util.module_from_spec(sp); sp.loader.exec_module(R)
V = R.load_validators(MAIN / "spec/schema-v3/schemas")
sys.path.insert(0, str(MAIN)); from packages.scheduling.bounds import evaluate as lb_eval
def run(tree, inst, rules, seed, params):
    td = Path(tempfile.mkdtemp()); i, o, w = td / "in", td / "out", td / "work"
    for d in (i, o, w): d.mkdir()
    (i / "instance.json").write_bytes(R.jcs(inst)); (i / "rules.json").write_bytes(R.jcs(rules))
    (i / "params.json").write_text(json.dumps({"params": params, "seed": seed, "run_id": "probe", "wall_seconds": 30}))
    p = subprocess.run([sys.executable, "-S", "-m", "solvers.bga", "--input-dir", str(i), "--output-dir", str(o), "--work-dir", str(w)], cwd=tree, capture_output=True)
    assert p.returncode == 0, p.stderr.decode()[-400:]
    return sorted((o / "candidates").glob("*.json"))
def lb(inst, rules):
    return max([b["ticks"] for b in lb_eval(inst, rules).values() if b.get("status") == "ok"] or [0])
# 1. default decoder: byte-identical candidates vs main on 3 WP11 instances agy did not use, 2 seeds each
base = MAIN / "packages/scheduling/generator/sample_54"; cat = json.load(open(base / "catalog.json"))
rl = sorted({R.digest(r): r for r in (R.strict_loads(Path(f).read_bytes()) for f in glob.glob(str(MAIN / "spec/schema-v3/examples/cases/*/rules.json")))}.values(), key=lambda r: json.dumps(r, sort_keys=True))
want = {"n10_m3_L1": 1, "n6_m10_L1": 1, "n15_m3_L1": 1}
picks = [e for e in cat["entries"] if want.get(e["stratum_key"]) == e["seed"]]
same = total = 0
for k, e in enumerate(picks):
    inst = R.strict_loads((base / e["path"]).read_bytes()); rules = rl[k % len(rl)]
    for seed in (5, 6):
        a, b = run(MAIN, inst, rules, seed, {}), run(NEW, inst, rules, seed, {})
        total += 1; ok = [x.name for x in a] == [x.name for x in b] and all(filecmp.cmp(x, y, shallow=False) for x, y in zip(a, b))
        same += ok
        if not ok: print("  DIFF", e["stratum_key"], seed, len(a), len(b))
print(f"default decoder byte-identical to main: {same}/{total} runs")
# 2. extended decoder: tiny-v1.1 vs proven OPT, WP11 instances vs LB, appendix A
def ext(name, inst, rules, seeds, opt=None):
    best, n, bad = None, 0, 0
    for s in seeds:
        for c in run(NEW, inst, rules, s, {"decoder": "extended"}):
            v = R.judge(inst, rules, c.read_bytes(), V, None); n += 1
            if v["status"] != "valid" or not v["objective_matches_claim"]: bad += 1; continue
            best = v["objective"] if best is None else min(best, v["objective"])
    L = lb(inst, rules); flag = " !!!BELOW OPT" if (opt and best < opt) else ""; flag += " !!!BELOW LB" if best < L else ""
    print(f"  {name:22s} OPT={opt!s:>4} LB={L:>4} extended best={best} cands={n} invalid={bad}{flag}")
rel = MAIN / "packages/scheduling/releases/tiny-v1.1"; ps = MAIN / "packages/scheduling"
for e in json.load(open(rel / "catalog.json"))["entries"]:
    inst = R.strict_loads((ps / e["instance"]["path"]).read_bytes()); rules = R.strict_loads((ps / e["rules"]["path"]).read_bytes())
    ref = json.load(open(ps / "refs" / e["instance"]["sha256"][7:] / e["rules"]["sha256"][7:] / "tiny-v1.1" / "reference.json"))
    ext(e["name"], inst, rules, [1, 2], ref["optimal"]["objective"])
for k, e in enumerate(picks):
    ext(e["stratum_key"], R.strict_loads((base / e["path"]).read_bytes()), rl[k % len(rl)], [5])
ca = MAIN / "spec/schema-v3/examples/cases/appendix-a-units"
ext("appendix-a-units", R.strict_loads((ca / "instance.json").read_bytes()), R.strict_loads((ca / "rules.json").read_bytes()), [101])
