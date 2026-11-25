"""Claude's independent WP8 probe: my own adversarial toy solver, tight tolerance, judge+select through WP9."""
import json, os, sys, tempfile, time, hashlib
from pathlib import Path
ROOT = Path(sys.argv[1]); sys.path.insert(0, str(ROOT))
from lab.runner import Runner
from lab.referee import Referee
EX = ROOT / "spec/schema-v3/examples"; CASE = EX / "cases/g11-none"
GOOD = (CASE / "schedule.json").read_bytes()
SECRET = b'{"secret":"HOST-SENTINEL-WP8"}'
TOY = rb'''
import os, time
from pathlib import Path
out = Path(os.environ["LAB_OUTPUT"]) / "candidates"; out.mkdir(exist_ok=True)
good = Path("good.json").read_bytes(); hostdir = Path("hostdir.txt").read_text().strip()
def pub(name, data):
    tmp = out / ("." + name + ".tmp"); tmp.write_bytes(data); os.replace(tmp, out / name)
pub("a01.json", good); time.sleep(0.15)
(out / "a02.json").write_bytes(good + b" ")                 # written directly at its final name (not atomic)
time.sleep(0.15)
os.symlink(hostdir + "/stolen.json", out / ".x.tmp"); os.replace(out / ".x.tmp", out / "a03.json")  # renamed symlink
time.sleep(0.15)
pub("a04.json", good + b"\n"); time.sleep(0.15)
pub("a05.json", b"{not json"); time.sleep(0.15)
time.sleep(30)
'''
def setup(root, tol_ms, wall, hostdir):
    r = Runner(root)
    inst, rules = [json.loads((CASE / f"{n}.json").read_bytes()) for n in ("instance", "rules")]
    iid, rid = r.register(inst, rules)
    spec = json.loads((EX / "runtime/runspec.json").read_bytes())
    spec.update(instances=[iid], rules=rid, seeds=[11], params={}, package=r.ledger.put(b'{"name":"claude-probe"}'))
    spec["artifact"] = {"bundle": r.bundle({"solver.py": TOY, "good.json": GOOD, "hostdir.txt": str(hostdir).encode()}),
                        "entry": [sys.executable, "solver.py"], "resources": []}
    spec["protocol"].update(min_interval_ms=0, close_tolerance_ms=tol_ms)
    spec["budget"].update(wall_seconds=wall, total_wall_seconds=wall, cpu_seconds=10)
    res = r.submit(spec); assert not res["errors"], res
    return r, res["new"][0], inst, rules

mode = sys.argv[2]
if mode == "e2e":
    for tol in (50, 1500):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); os.chmod(root, 0o700); hostdir = Path(tempfile.mkdtemp()); (hostdir / "stolen.json").write_bytes(SECRET)
            r, run_id, inst, rules = setup(root, tol, 2, hostdir)
            t0 = time.time(); out = r.run(run_id); el = time.time() - t0
            L = r.ledger
            recs = L.records("receipts"); (close,) = L.records("attempt-close"); (man,) = L.records("manifests")
            leaked = any(SECRET in L.get(x["raw_sha256"]) for x in recs if x.get("raw_sha256"))
            print(f"--- tol={tol}ms  outcome={out.get('state')}  elapsed={el:.2f}s")
            print("   receipts:", [(x["seq"], x["status"], x.get("duplicate_of_seq"), x.get("basis")) for x in recs])
            print("   close:", {k: close[k] for k in ("kind", "within_tolerance") if k in close},
                  "| close-deadline fields:", {k: v for k, v in close.items() if "ms" in k})
            print("   sentinel leaked into CAS:", leaked)
            ref = Referee(root)
            mrec = dict(man)
            for x in recs:
                if x["status"] == "accepted":
                    v = ref.judge_receipt(inst, rules, x, mrec); ref.publish_verdict(v)
                    print(f"   verdict seq{x['seq']}: {v['status']} obj={v['objective']}")
            try:
                sel, st = ref.select_and_publish(recs, close, mrec, "best_valid_before_deadline")
                print("   selection:", sel["outcome"], "seq", sel["selected_seq"], [c["status"] for c in sel["candidates"]])
            except Exception as e:
                print("   selection error:", type(e).__name__, str(e)[:200])
elif mode == "child":
    root, run_id = Path(sys.argv[3]), sys.argv[4]
    Runner(root).run(run_id)
elif mode == "setup":
    root = Path(sys.argv[3]); hostdir = Path(sys.argv[4])
    r, run_id, *_ = setup(root, 1500, 2, hostdir); print(run_id)
elif mode == "after":
    root = Path(sys.argv[3])
    r = Runner(root); man_before = [m["deadline_ms"] for m in r.ledger.records("manifests")]
    rec = r.recover(); r2 = Runner(root); r2.recover()
    L = r2.ledger; recs = L.records("receipts")
    caps = [x["capture_id"] for x in recs]; seqs = [x["seq"] for x in recs]
    man_after = [m["deadline_ms"] for m in L.records("manifests")]
    closes = L.records("attempt-close"); outs = L.records("run-outcomes")
    print(json.dumps({"receipts": len(recs), "dup_capture_ids": len(caps) - len(set(caps)), "seqs": seqs,
                      "manifests": len(man_after), "deadline_unchanged": man_before == man_after[:len(man_before)] and len(set(man_after)) == 1,
                      "closes": [(c["kind"], c["deadline_ms"] == man_after[0]) for c in closes],
                      "outcomes": [o.get("state") for o in outs]}))
