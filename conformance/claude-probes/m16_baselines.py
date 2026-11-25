"""Claude's M1-6 probe: OPT under the D-008 rules by the independent enumerator; baselines judged; LRPT determinism."""
import json, subprocess, sys, tempfile, importlib.util, glob
from pathlib import Path
WT = Path(sys.argv[1])
sp = importlib.util.spec_from_file_location("ref", WT / "spec/schema-v3/ding_m0_ref.py"); R = importlib.util.module_from_spec(sp); sp.loader.exec_module(R)
V = R.load_validators(WT / "spec/schema-v3/schemas")
sys.path.insert(0, str(WT)); from conformance.enumerator.solver import solve
rules = R.strict_loads((WT / "spec/schema-v3/examples/cases/appendix-a-units/rules.json").read_bytes())
PKG = WT / "packages/scheduling"
tiny = []
for e in json.loads((PKG / "releases/tiny-v1.1/catalog.json").read_text())["entries"]:
    tiny.append((e["name"], R.strict_loads((PKG / e["instance"]["path"]).read_bytes())))
dev = []
for f in sorted((PKG / "generator/v1/dev/instances").glob("*.json")):
    inst = R.strict_loads(f.read_bytes())
    if len(inst["jobs"]) == 6: dev.append((f.stem[:8], inst))
def run(mod, inst, seed, wall=10):
    with tempfile.TemporaryDirectory() as td:
        td = Path(td); i, o, w = td / "in", td / "out", td / "w"
        for d in (i, o, w): d.mkdir()
        (i / "instance.json").write_bytes(R.jcs(inst)); (i / "rules.json").write_bytes(R.jcs(rules))
        (i / "params.json").write_text(json.dumps({"params": {"max_iter": 60} if mod.endswith("rkga") else {}, "seed": seed, "run_id": "p", "wall_seconds": wall}))
        subprocess.run([sys.executable, "-S", "-m", mod, "--input-dir", str(i), "--output-dir", str(o), "--work-dir", str(w)], cwd=WT, capture_output=True, timeout=120)
        cs = sorted((o / "candidates").glob("*.json"))
        return [c.read_bytes() for c in cs]
print("tiny instances under the D-008 rules: independent enumerator optimum")
for name, inst in tiny:
    if R.register(inst, rules, V): print(f"  {name}: not registrable under D-008 rules"); continue
    g = solve(inst, rules)
    print(f"  {name}: enumerator {g['status']} {g['objective']}")
bad = n = 0; nondet = []
for name, inst in tiny + dev[:9]:
    for mod in ("solvers.baselines.lrpt", "solvers.baselines.rkga"):
        a = run(mod, inst, 101); 
        for raw in a:
            v = R.judge(inst, rules, raw, V, None); n += 1
            bad += v["status"] != "valid" or not v["objective_matches_claim"]
        if mod.endswith("lrpt"):
            b = run(mod, inst, 202)
            if a != b: nondet.append(name)
print(f"baseline candidates judged: {n}, invalid or claim mismatch: {bad}; LRPT seed-dependent outputs: {nondet or 'none'}")
