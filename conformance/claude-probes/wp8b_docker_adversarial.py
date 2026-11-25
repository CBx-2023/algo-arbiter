"""Claude's adversarial probe of Runner + DockerBackend + WP9b production entry points."""
import json, os, sys, tempfile, time
from pathlib import Path
ROOT = Path(sys.argv[1]); sys.path.insert(0, str(ROOT))
from lab.runner import Runner
from lab.runner.docker_backend import DockerBackend
from lab.referee import Referee
EX = ROOT / "spec/schema-v3/examples"; CASE = EX / "cases/g11-none"
GOOD = (CASE / "schedule.json").read_bytes(); SECRET = b'{"secret":"HOST-SENTINEL-DOCKER"}'
TOY = rb'''
import os, time, sys
from pathlib import Path
out = Path("/output/candidates"); out.mkdir(exist_ok=True)
good = Path("/solver/good.json").read_bytes(); hostdir = Path("/solver/hostdir.txt").read_text().strip()
def pub(name, data):
    tmp = out / ("." + name + ".tmp"); tmp.write_bytes(data); os.replace(tmp, out / name)
pub("a01.json", good); time.sleep(0.2)
(out / "a02.json").write_bytes(good + b" "); time.sleep(0.2)                         # direct final name
os.symlink(hostdir + "/stolen.json", out / ".x.tmp"); os.replace(out / ".x.tmp", out / "a03.json"); time.sleep(0.2)
os.mkfifo(out / ".f.tmp"); os.replace(out / ".f.tmp", out / "a04.json"); time.sleep(0.2)   # renamed FIFO
pub("a05.json", good + b"\n"); time.sleep(0.2)
os.makedirs("/output/cand2", exist_ok=True)
try:
    os.rename("/output/candidates", "/output/old"); os.symlink(hostdir, "/output/candidates")   # swap the whole dir late
except Exception as e:
    print("swap failed", e, file=sys.stderr)
while True:
    x = sum(i * i for i in range(10000))                                               # burn CPU until frozen
'''
with tempfile.TemporaryDirectory() as td:
    root = Path(td); os.chmod(root, 0o700); host = Path(tempfile.mkdtemp()); (host / "stolen.json").write_bytes(SECRET)
    r = Runner(root, backend=DockerBackend())
    inst, rules = [json.loads((CASE / f"{n}.json").read_bytes()) for n in ("instance", "rules")]
    iid, rid = r.register(inst, rules)
    spec = json.loads((EX / "runtime/runspec.json").read_bytes())
    spec.update(instances=[iid], rules=rid, seeds=[3], params={}, package=r.ledger.put(b'{"name":"claude-docker-probe"}'))
    spec["artifact"] = {"bundle": r.bundle({"solve.py": TOY, "good.json": GOOD, "hostdir.txt": str(host).encode()}),
                        "entry": ["python3", "/solver/solve.py"], "resources": []}
    spec["protocol"].update(min_interval_ms=0, close_tolerance_ms=50)
    spec["budget"].update(wall_seconds=3, total_wall_seconds=3, cpu_seconds=10, mem_mib=256)
    res = r.submit(spec); assert not res["errors"], res
    run_id = res["new"][0]; t0 = time.time(); out = r.run(run_id); el = time.time() - t0
    L = r.ledger; recs = L.records("receipts"); closes = L.records("attempt-close")
    leaked = any(SECRET in L.get(x["raw_sha256"]) for x in recs if x.get("raw_sha256"))
    print(f"outcome={out.get('state')} reason={out.get('reason')} elapsed={el:.2f}s cpu={out.get('usage',{}).get('cpu_seconds')}")
    print("receipts:", [(x["seq"], x["file"], x["status"], x.get("duplicate_of_seq")) for x in recs])
    for c in closes:
        print("close:", c["kind"], "within_tolerance", c["within_tolerance"], "F-D ms", c["confirmed_ms"] - c["deadline_ms"])
    print("diagnostics:", json.dumps(L.records("run-diagnostics"))[:900])
    print("sentinel leaked into CAS:", leaked)
    ref = Referee(root)
    for x in recs:
        if x["status"] == "accepted":
            v = ref.judge_capture(run_id, 1, x["capture_id"]); ref.publish_verdict(v); print(f"  verdict seq{x['seq']}: {v['status']} {v['objective']}")
    sel, st = ref.select_attempt(run_id, 1); print("selection:", sel["outcome"], sel["selected_seq"], st)
