"""Claude's M1-5 probe: MIP vs CP-SAT on rule variants Codex did not use; the frozen judge re-checks every MIP schedule."""
import json, subprocess, sys, glob, importlib.util
from pathlib import Path
WT, MAIN = Path(sys.argv[1]), Path(sys.argv[2])
sp = importlib.util.spec_from_file_location("ref", MAIN / "spec/schema-v3/ding_m0_ref.py"); R = importlib.util.module_from_spec(sp); sp.loader.exec_module(R)
V = R.load_validators(MAIN / "spec/schema-v3/schemas")
cases = MAIN / "spec/schema-v3/examples/cases"
rules = {}
for f in sorted(glob.glob(str(cases / "*/rules.json"))):
    r = R.strict_loads(Path(f).read_bytes()); t = r.get("transport_time") or json.dumps(r)
    rules.setdefault(R.digest(r), r)
# pick rules variants by content: per_unit_at_batch and trip_to_supply ones
def describe(r): return json.dumps(r, sort_keys=True)
pu = [r for r in rules.values() if "per_unit_at_batch" in describe(r)]
ts = [r for r in rules.values() if "trip_to_supply" in describe(r)]
pick = []
for r in pu + ts:
    if r not in pick: pick.append(r)
tmp = Path(sys.argv[3]); tmp.mkdir(exist_ok=True)
inst_paths = sorted({str(Path(f).parent) for f in glob.glob(str(cases / "*/instance.json"))})
done = 0
for d in inst_paths:
    inst = R.strict_loads((Path(d) / "instance.json").read_bytes())
    if len(inst["jobs"]) > 3 or sum(len(j["route"]) for j in inst["jobs"]) > 8:
        continue
    for k, r in enumerate(pick[:3]):
        if R.register(inst, r, V):
            continue
        ip, rp = tmp / "i.json", tmp / f"r{k}.json"; ip.write_bytes(R.jcs(inst)); rp.write_bytes(R.jcs(r))
        m = json.loads(subprocess.run([sys.executable, "-B", "-m", "conformance.mip", ip, rp, "--seconds", "20"], cwd=WT, capture_output=True, text=True).stdout or "{}")
        c = json.loads(subprocess.run([sys.executable, "-B", "-m", "conformance.cpsat", ip, rp, "--seconds", "20"], cwd=MAIN, capture_output=True, text=True).stdout or "{}")
        sched = m.get("schedule")
        v = R.judge(inst, r, R.jcs(sched), V, None) if sched else {"status": None, "objective": None}
        mo, co = m.get("objective"), c.get("objective")
        ok = (str(m.get("status")).lower() == str(c.get("status")).lower() == "optimal" and mo == co == v["objective"] and v["status"] == "valid") or \
             (str(m.get("status")).lower() == str(c.get("status")).lower() == "infeasible")
        print(f"{Path(d).name:30s} rules{k} MIP {m.get('status')}/{mo} CP-SAT {c.get('status')}/{co} judge {v['status']}/{v['objective']} -> {'OK' if ok else 'MISMATCH'}")
        done += 1
    if done >= 12: break
