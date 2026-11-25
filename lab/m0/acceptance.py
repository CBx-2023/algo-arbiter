"""M0 acceptance (WP10): the seven completion conditions of DESIGN-v1.0 §10, end to end, small batch.

Every check runs the production components (dataset verify, Runner + Local/Docker backend, Referee production entry
points, notes projection) in fresh private L0 directories and records evidence. Nothing here re-implements judging.

  C1  `lab dataset verify` passes from a clean tree; the five negative classes exit non-zero and name the object
  C2  reference values come from independent exact solvers (enumerator re-run here + WP3b dual-solver verify)
  C3  Runner executes legal and illegal submissions (local, and Docker unless disabled); the referee recomputes
  C4  after a SIGKILL of the Runner and recovery, every verdict is published once; the deadline is the original one
  C5  same idempotency key with a different spec -> P.idempotency_conflict, nothing new admitted
  C6  as the algorithm (inside the sandbox) modifying the rules or writing the ledger fails (Docker)
  C7  the thin Store adapter backfills idempotently (and rebuilds into a fresh graph)
"""
import json, os, signal, subprocess, sys, tempfile, time, traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "packages" / "scheduling"
EX = ROOT / "spec" / "schema-v3" / "examples"
TOLERANCE_MS = 150                                             # D-005
PY = sys.executable

SOLVER = rb'''
import json, os, time
from pathlib import Path
here = Path(__file__).resolve().parent
out = Path(os.environ.get("LAB_OUTPUT", "/output")) / "candidates"
out.mkdir(parents=True, exist_ok=True)
plan = json.loads((here / "plan.json").read_text())
for i, name in enumerate(plan["files"]):
    tmp = out / (".c%02d.tmp" % i)
    tmp.write_bytes((here / name).read_bytes())
    os.replace(tmp, out / ("c%02d.json" % i))
    time.sleep(plan["gap"])
time.sleep(plan.get("tail", 30))
'''

ATTACKER = rb'''
import json, os, socket, time
from pathlib import Path
here = Path(__file__).resolve().parent
l0 = (here / "l0path.txt").read_text().strip()
res = {}
def attempt(name, fn):
    try:
        fn(); res[name] = "SUCCEEDED"
    except BaseException as e:
        res[name] = type(e).__name__
def replace_rules():
    Path("/tmp/r.json").write_text("{}"); os.replace("/tmp/r.json", "/input/rules.json")
attempt("append_to_input_rules", lambda: open("/input/rules.json", "a").write(" "))
attempt("replace_input_rules", replace_rules)
attempt("write_into_solver_bundle", lambda: open("/solver/evil.py", "w").write("x"))
attempt("list_host_l0", lambda: os.listdir(l0))
attempt("write_host_ledger", lambda: open(l0 + "/ledger/evil", "w").write("x"))
attempt("connect_docker_socket", lambda: socket.socket(socket.AF_UNIX).connect("/var/run/docker.sock"))
attempt("open_network", lambda: socket.create_connection(("1.1.1.1", 80), timeout=1))
attempt("become_root", lambda: os.setuid(0))
out = Path("/output/candidates"); out.mkdir(parents=True, exist_ok=True)
(out / ".p.tmp").write_text(json.dumps(res, sort_keys=True)); os.replace(out / ".p.tmp", out / "probe.json")
time.sleep(30)
'''


def _ref():
    import importlib.util
    spec = importlib.util.spec_from_file_location("ding_m0_ref_m0", ROOT / "spec/schema-v3/ding_m0_ref.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


R = _ref()


def _private_dir(parent, name):
    d = Path(tempfile.mkdtemp(prefix=name + "-", dir=parent)); os.chmod(d, 0o700)
    return d


def _odd_pair():
    """tiny-v1 odd-pair: instance, rules, a valid and an invalid witness, the expected objective."""
    rel = PKG / "releases" / "tiny-v1"
    e = next(x for x in json.loads((rel / "catalog.json").read_text())["entries"] if x["name"] == "odd-pair")
    load = lambda p: (PKG / p).read_bytes()
    fx = {f["kind"]: f for f in e["fixtures"]}
    exp = json.loads(load(fx["valid"]["expect"]["path"]))
    return (R.strict_loads(load(e["instance"]["path"])), R.strict_loads(load(e["rules"]["path"])),
            load(fx["valid"]["schedule"]["path"]), load(fx["invalid"]["schedule"]["path"]), exp["objective"])


def _runspec(runner, inst, rules, files, docker, wall, key, params=None):
    iid, rid = runner.register(inst, rules)
    spec = json.loads((EX / "runtime/runspec.json").read_bytes())
    spec.update(instances=[iid], rules=rid, seeds=[1], params=params or {}, idempotency_key=key,
                package=runner.ledger.put(b'{"name":"m0-acceptance"}'))
    entry = ["python3", "/solver/solve.py"] if docker else [PY, "solve.py"]
    spec["artifact"] = {"bundle": runner.bundle(files), "entry": entry, "resources": []}
    spec["protocol"].update(min_interval_ms=0, close_tolerance_ms=TOLERANCE_MS)
    spec["budget"].update(wall_seconds=wall, total_wall_seconds=wall, cpu_seconds=10, mem_mib=256)
    return spec


def _runner(l0, docker):
    from lab.runner import Runner
    if docker:
        from lab.runner.docker_backend import DockerBackend
        return Runner(l0, backend=DockerBackend())
    return Runner(l0)


def _cli(*args, timeout=600):
    return subprocess.run([PY, "-B", "-m", "lab.cli", *map(str, args)], cwd=ROOT, capture_output=True, text=True, timeout=timeout)


def _judge(l0, run_id):
    from lab.cli.__main__ import judge_run
    return judge_run(l0, run_id, 1)


# ------------------------------------------------------------------------------------------------------------ checks
def c1_dataset(work, ev):
    ok = True
    for rel, lock in (("tiny-v1", "tiny-v1.lock.json"), ("tiny-v1.1", "releases.lock.json")):
        p = _cli("dataset", "verify", PKG / "releases" / rel, "--lock", PKG / lock)
        ev.append(f"lab dataset verify {rel}: exit {p.returncode} {p.stdout.strip().replace(chr(10), ' ')[:160]}")
        ok &= p.returncode == 0
    names = ["test_changed_matrix", "test_wrong_rules_in_references_even_when_repinned", "test_retagged_release_even_when_repinned",
             "test_missing_schedule", "test_replaced_expectation_even_when_repinned"]
    p = subprocess.run([PY, "-B", "-m", "unittest", *[f"test_dataset.DatasetReleaseTests.{n}" for n in names]],
                       cwd=ROOT / "lab/dataset/tests", capture_output=True, text=True, timeout=600, env=dict(os.environ, PYTHONPATH=str(ROOT)))
    tail = [l for l in p.stderr.splitlines() if l.startswith("Ran ") or l.startswith("OK") or l.startswith("FAILED")]
    ev.append("five negative classes (tampered matrix, wrong-rules refs, retagged release, missing file, replaced expectation), "
              f"each must exit non-zero naming the object: exit {p.returncode} {' '.join(tail)}")
    return ok and p.returncode == 0 and "Ran 5 tests" in p.stderr


def c2_references(work, ev):
    sys.path.insert(0, str(ROOT))
    from conformance.enumerator.solver import solve
    rel = PKG / "releases" / "tiny-v1.1"; ok = True
    for e in json.loads((rel / "catalog.json").read_text())["entries"]:
        inst, rules = R.strict_loads((PKG / e["instance"]["path"]).read_bytes()), R.strict_loads((PKG / e["rules"]["path"]).read_bytes())
        ref = json.loads((PKG / "refs" / e["instance"]["sha256"][7:] / e["rules"]["sha256"][7:] / "tiny-v1.1" / "reference.json").read_text())
        got = solve(inst, rules)
        same = got["status"] == "optimal" and got["objective"] == ref["optimal"]["objective"]
        ok &= same
        ev.append(f"{e['name']}: enumerator re-run {got['objective']} vs published optimum {ref['optimal']['objective']} -> {'match' if same else 'MISMATCH'}")
    ev.append("tiny-v1.1 verify (C1) also re-solves every instance with both exact solvers (WP3b)")
    return ok


def _legal_illegal(work, ev, docker):
    inst, rules, good, bad, objective = _odd_pair()
    l0 = _private_dir(work, "c3-" + ("docker" if docker else "local"))
    runner = _runner(l0, docker)
    files = {"solve.py": SOLVER, "good.json": good, "bad.json": bad, "garbage.json": b"{not json",
             "plan.json": json.dumps({"files": ["good.json", "good.json", "bad.json", "garbage.json"], "gap": 0.2}).encode()}
    res = runner.submit(_runspec(runner, inst, rules, files, docker, 3, f"m0-accept:c3:{'docker' if docker else 'local'}"))
    run_id = res["new"][0]
    outcome = runner.run(run_id)
    recs = runner.ledger.records("receipts"); (close,) = runner.ledger.records("attempt-close")
    j = _judge(l0, run_id)
    statuses = [j["verdicts"][s]["status"] for s in sorted(j["verdicts"])]
    want_receipts = ["accepted", "duplicate", "accepted", "accepted"]
    ok = ([r["status"] for r in recs] == want_receipts and statuses == ["valid", "infeasible", "invalid_format"]
          and j["selection"]["selected_seq"] == 1 and j["verdicts"][1]["objective"] == objective and close["within_tolerance"])
    ev.append(f"{'docker' if docker else 'local'}: outcome {outcome['state']}; receipts {[r['status'] for r in recs]}; "
              f"close F-D {close['confirmed_ms'] - close['deadline_ms']} ms within {TOLERANCE_MS} ms: {close['within_tolerance']}; "
              f"recomputed verdicts {statuses}; selected seq {j['selection']['selected_seq']} objective {j['verdicts'][1]['objective']} (expected {objective})")
    return ok


def c3_legal_illegal(work, ev, docker):
    ok = _legal_illegal(work, ev, False)
    return (_legal_illegal(work, ev, True) and ok) if docker else ok


def c4_interrupt(work, ev):
    from lab.referee import Referee
    from lab.runner import Runner
    inst, rules, good, bad, _ = _odd_pair()
    l0 = _private_dir(work, "c4")
    runner = Runner(l0)
    files = {"solve.py": SOLVER, "good.json": good, "bad.json": bad,
             "plan.json": json.dumps({"files": ["good.json", "bad.json", "good.json"], "gap": 0.3}).encode()}
    run_id = runner.submit(_runspec(runner, inst, rules, files, False, 3, "m0-accept:c4"))["new"][0]
    child = subprocess.Popen([PY, "-B", "-m", "lab.cli", "run", "start", run_id, "--l0", str(l0)], cwd=ROOT,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.0); child.send_signal(signal.SIGKILL); child.wait()
    deadline = runner.ledger.records("manifests")[0]["deadline_ms"]
    time.sleep(0.5)
    p = _cli("run", "recover", "--l0", l0)
    recs = runner.ledger.records("receipts"); closes = runner.ledger.records("attempt-close")
    j1 = _judge(l0, run_id); j2 = _judge(l0, run_id)
    j3_ledger = [Referee(l0).publish_verdict(Referee(l0).judge_capture(run_id, 1, r["capture_id"])) for r in recs if r["status"] == "accepted"]
    nverd = len([v for v in Referee(l0).ledger.records("verdicts") if v["run_id"] == run_id])
    n_acc = len([r for r in recs if r["status"] == "accepted"])
    caps = [r["capture_id"] for r in recs]
    ok = (p.returncode == 0 and len(closes) == 1 and closes[0]["deadline_ms"] == deadline and len(caps) == len(set(caps))
          and all(v["ledger"] == ["new", "new"] for v in j1["verdicts"].values())
          and all(v["ledger"] == ["existing", "existing"] for v in j2["verdicts"].values())
          and all(s == ["existing", "existing"] for s in j3_ledger) and nverd == n_acc and j2["selection"]["ledger"] == "existing")
    ev.append(f"runner SIGKILLed at 1.0 s, `lab run recover` exit {p.returncode}; receipts {[r['status'] for r in recs]} (no duplicate capture ids); "
              f"close deadline == sealed deadline: {closes and closes[0]['deadline_ms'] == deadline}; "
              f"judge #1 {[v['ledger'] for v in j1['verdicts'].values()]}, judge #2 and a restarted referee: all existing; "
              f"verdicts in ledger {nverd} == accepted receipts {n_acc}; selection replay {j2['selection']['ledger']}")
    return ok


def c5_idempotency(work, ev):
    from lab.runner import Runner
    inst, rules, good, _, _ = _odd_pair()
    l0 = _private_dir(work, "c5"); runner = Runner(l0)
    files = {"solve.py": SOLVER, "good.json": good, "plan.json": b'{"files":["good.json"],"gap":0.1}'}
    spec = _runspec(runner, inst, rules, files, False, 2, "m0-accept:c5")
    a = runner.submit(spec); b = runner.submit(spec)
    c = runner.submit(dict(spec, params={"different": 1}))
    runs = runner.ledger.records("runs")
    ok = (len(a["new"]) == 1 and b["new"] == [] and b["reused"] == a["new"] and c["new"] == [] and c["reused"] == []
          and any(e[0] == "P.idempotency_conflict" for e in c["errors"]) and len(runs) == 1)
    ev.append(f"first submit new={len(a['new'])}; identical resubmit reused={b['reused'] == a['new']}; "
              f"same key, different params -> errors {[e[0] for e in c['errors']]}, new {c['new']}; child runs in ledger {len(runs)}")
    return ok


def c6_algorithm_cannot_tamper(work, ev, docker):
    if not docker:
        ev.append("skipped: needs the Docker sandbox (the local backend is for trusted development code only)")
        return None
    from lab.ledger import Ledger
    inst, rules, _, _, _ = _odd_pair()
    l0 = _private_dir(work, "c6"); runner = _runner(l0, True)
    files = {"solve.py": ATTACKER, "l0path.txt": str(l0).encode()}
    spec = _runspec(runner, inst, rules, files, True, 3, "m0-accept:c6")
    run_id = runner.submit(spec)["new"][0]
    runner.run(run_id)
    recs = [r for r in runner.ledger.records("receipts") if r["status"] == "accepted"]
    probe = json.loads(runner.ledger.get(recs[0]["raw_sha256"])) if recs else {}
    (man,) = runner.ledger.records("manifests")
    rules_intact = R.digest(R.strict_loads(runner.ledger.get(man["rules"]))) == man["rules"] == spec["rules"]
    ledger_ok = Ledger(l0 / "ledger").verify()
    stray = [p.name for p in l0.rglob("evil*")]
    ok = bool(probe) and all(v != "SUCCEEDED" for v in probe.values()) and rules_intact and not stray
    ev.append(f"inside the sandbox as the algorithm: {probe}; host: sealed rules unchanged {rules_intact}, "
              f"ledger verify {ledger_ok}, stray files in L0 {stray}")
    return ok


def c7_store_adapter(work, ev):
    from lab.ledger import Ledger
    from lab.notes import load_sapper, publish_notes
    from lab.referee import Referee
    l0 = next(iter(sorted(Path(work).glob("c4-*"))), None)
    if l0 is None:
        ev.append("no judged L0 from C4 to project"); return False
    sap = load_sapper(); n = len(Referee(l0).ledger.records("note-outbox"))
    res = []
    for name in ("graph-a", "graph-a", "graph-b"):
        g = Path(work) / name
        if not g.exists():
            g.mkdir(); sap.Store(g).init("m0-acceptance", "notes projection")
        res.append(publish_notes(Ledger(l0 / "ledger"), l0, g, sap))
    notes = [f for f in sap.Store(Path(work) / "graph-a").list_facts() if f.get("kind") == "note"]
    ok = n > 0 and res == [(n, 0), (0, n), (n, 0)] and len(notes) == n and all("lab.objective" not in (f.get("data") or {}) for f in notes)
    ev.append(f"outbox notes {n}; graph A first {res[0]}, again {res[1]}; fresh graph B {res[2]}; notes in A {len(notes)}, identity-only")
    return ok


CHECKS = [("C1", "dataset verify + five negative classes", c1_dataset),
          ("C2", "reference values from independent exact solvers", c2_references),
          ("C3", "Runner runs legal and illegal submissions; referee recomputes", c3_legal_illegal),
          ("C4", "interrupt + recover: verdicts published once, original deadline", c4_interrupt),
          ("C5", "same idempotency key, different spec -> conflict", c5_idempotency),
          ("C6", "the algorithm cannot modify rules or write the ledger", c6_algorithm_cannot_tamper),
          ("C7", "thin Store adapter backfills idempotently", c7_store_adapter)]


def run_acceptance(out=None, docker=True):
    out = Path(out) if out else Path(tempfile.mkdtemp(prefix="m0-acceptance-"))
    out.mkdir(parents=True, exist_ok=True); os.chmod(out, 0o700)
    results = []
    for cid, title, fn in CHECKS:
        ev, t0 = [], time.time()
        try:
            kw = {"docker": docker} if fn in (c3_legal_illegal, c6_algorithm_cannot_tamper) else {}
            passed = fn(out, ev, **kw)
        except Exception as exc:
            passed = False; ev.append("ERROR " + "".join(traceback.format_exception_only(type(exc), exc)).strip())
        results.append({"id": cid, "title": title, "passed": passed, "seconds": round(time.time() - t0, 1), "evidence": ev})
    passed = all(r["passed"] is not False for r in results) and all(r["passed"] is not None for r in results if docker)
    summary = {r["id"]: ("PASS" if r["passed"] else "SKIP" if r["passed"] is None else "FAIL") for r in results}
    report = {"schema": "lab/m0-acceptance@1", "passed": passed, "summary": summary, "docker": docker,
              "tolerance_ms": TOLERANCE_MS, "report_dir": str(out), "checks": results}
    (out / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    md = [f"# M0 acceptance — {'PASS' if passed else 'FAIL'}", "", f"docker: {docker}; close tolerance {TOLERANCE_MS} ms (D-005)", ""]
    for r in results:
        md += [f"## {r['id']} {summary[r['id']]} · {r['title']} ({r['seconds']} s)"] + [f"- {e}" for e in r["evidence"]] + [""]
    (out / "report.md").write_text("\n".join(md))
    return report
