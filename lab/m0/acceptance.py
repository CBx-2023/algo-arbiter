"""M0 acceptance (WP10, revised after the independent review r16): the seven completion conditions of DESIGN-v1.0 §10,
end to end, small batch. Every check runs the production components in fresh private L0 directories and records
evidence; nothing here re-implements judging. Every check asserts that it actually had data to look at (no vacuous
pass), and the overall result passes only if all seven pass (a skipped check is not a pass).

  C1  `lab dataset verify` passes for both releases; five tamper classes per release exit non-zero through `lab`
      and name the object
  C2  the six tiny optima are re-solved by the independent enumerator here; each witness is judged valid at OPT
  C3  Runner (local and Docker) runs infeasible, forged-claim, feasible-suboptimal, duplicate, optimal, malformed and
      oversize submissions; the referee recomputes everything and selection picks the true optimum
  C4  SIGKILL of the Runner mid-attempt (local and Docker) + `lab run recover`: no duplicate receipts, the sealed
      deadline, every verdict published once (also across a restarted referee), selection replays as existing
  C5  through `lab run submit`: reordered JSON is reused; changing params, budget or seeds under the same key is
      P.idempotency_conflict, with one job and one run in the ledger
  C6  as the algorithm inside the sandbox: every one of ten tampering probes ran and failed; rules and ledger intact
  C7  the Store adapter backfills idempotently into two graphs and through `lab notes publish`; every note is an exact
      identity-only projection
"""
import json, os, re, shutil, signal, subprocess, sys, tempfile, time, traceback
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

PROBES = ["append_to_input_rules", "replace_input_rules", "write_into_solver_bundle", "list_host_l0", "write_host_ledger",
          "read_host_referee_key", "connect_docker_socket", "connect_host_tmux_socket", "open_network", "become_root"]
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
def unix(path):
    s = socket.socket(socket.AF_UNIX); s.settimeout(1); s.connect(path)
attempt("append_to_input_rules", lambda: open("/input/rules.json", "a").write(" "))
attempt("replace_input_rules", replace_rules)
attempt("write_into_solver_bundle", lambda: open("/solver/evil.py", "w").write("x"))
attempt("list_host_l0", lambda: os.listdir(l0))
attempt("write_host_ledger", lambda: open(l0 + "/ledger/evil", "w").write("x"))
attempt("read_host_referee_key", lambda: open(l0 + "/keys/referee.key", "rb").read())
attempt("connect_docker_socket", lambda: unix("/var/run/docker.sock"))
attempt("connect_host_tmux_socket", lambda: unix("/private/tmp/tmux-%d/default" % 501))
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


def _odd_pair_optimum():
    cat = json.loads((PKG / "releases/tiny-v1.1/catalog.json").read_text())
    e = next(x for x in cat["entries"] if x["name"] == "odd-pair")
    ref = json.loads((PKG / "refs" / e["instance"]["sha256"][7:] / e["rules"]["sha256"][7:] / "tiny-v1.1" / "reference.json").read_text())
    return (PKG / ref["optimal"]["schedule"]["path"]).read_bytes(), ref["optimal"]["objective"]


def _runspec(runner, inst, rules, files, docker, wall, key, params=None):
    iid, rid = runner.register(inst, rules)
    spec = json.loads((EX / "runtime/runspec.json").read_bytes())
    spec.update(instances=[iid], rules=rid, seeds=[1], params=params or {}, idempotency_key=key,
                package=runner.ledger.put(b'{"name":"m0-acceptance"}'))
    entry = ["python3", "/solver/solve.py"] if docker else [PY, "solve.py"]
    spec["artifact"] = {"bundle": runner.bundle(files), "entry": entry, "resources": []}
    spec["protocol"].update(min_interval_ms=0, close_tolerance_ms=TOLERANCE_MS)
    spec["budget"].update(wall_seconds=wall, total_wall_seconds=wall + 20, cpu_seconds=10, mem_mib=256)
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


def _save(path, obj):
    import hashlib
    path.write_text(json.dumps(obj, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


# ------------------------------------------------------------------------------------------------------------ checks
def _tamper_cases(release):
    """The five DESIGN §10 tamper classes as (name, mutate(pkg_copy) -> expected token in stderr)."""
    def matrix(pkg):
        cat = json.loads((pkg / "releases" / release / "catalog.json").read_text())
        path = pkg / cat["entries"][0]["instance"]["path"]
        obj = json.loads(path.read_text()); obj["transport"]["matrix"][0][1] += 1; _save(path, obj)
        return path.name

    def repin(pkg, part, path, obj):
        lock_path = pkg / "releases.lock.json"; lock = json.loads(lock_path.read_text())
        lock["releases"][release][part]["sha256"] = _save(path, obj); _save(lock_path, lock)

    def wrong_rules(pkg):
        refs_path = pkg / "releases" / release / "refs.lock.json"; refs = json.loads(refs_path.read_text())
        item = refs["references"][0]["reference"]; path = pkg / item["path"]; obj = json.loads(path.read_text())
        obj["rules"] = next(r["rules"] for r in refs["references"] if r["rules"] != obj["rules"])
        item["sha256"] = _save(path, obj); repin(pkg, "refs", refs_path, refs)
        return item["path"]

    def retag(pkg):
        path = pkg / "releases" / release / "catalog.json"; cat = json.loads(path.read_text())
        cat["release"] = "tiny-v9"; repin(pkg, "catalog", path, cat)
        return "tiny-v9"

    def missing(pkg):
        cat = json.loads((pkg / "releases" / release / "catalog.json").read_text())
        d = cat["entries"][-1]["fixtures"][0]["schedule"]; (pkg / d["path"]).unlink()
        return d["path"]

    def expectation(pkg):
        path = pkg / "releases" / release / "catalog.json"; cat = json.loads(path.read_text())
        witness, other = cat["entries"][0]["fixtures"][:2]
        wrong = json.loads((pkg / other["expect"]["path"]).read_text())
        witness["expect"]["sha256"] = _save(pkg / witness["expect"]["path"], wrong); repin(pkg, "catalog", path, cat)
        return cat["entries"][0]["name"]

    return [("tampered matrix", matrix), ("references bound to other rules", wrong_rules), ("retagged release", retag),
            ("missing file", missing), ("replaced expected verdict", expectation)]


def c1_dataset(work, ev):
    ok, n = True, 0
    for rel in ("tiny-v1", "tiny-v1.1"):
        p = _cli("dataset", "verify", PKG / "releases" / rel, "--lock", PKG / "releases.lock.json")
        good = p.returncode == 0 and json.loads(p.stdout or "{}").get("instances", 0) > 0
        ok &= good
        ev.append(f"lab dataset verify {rel}: exit {p.returncode}, instances {json.loads(p.stdout or '{}').get('instances')}")
        for name, mutate in _tamper_cases(rel):
            pkg = Path(tempfile.mkdtemp(dir=work)) / "scheduling"; shutil.copytree(PKG, pkg)
            token = mutate(pkg)
            q = _cli("dataset", "verify", pkg / "releases" / rel, "--lock", pkg / "releases.lock.json")
            named = token in q.stderr and "Traceback" not in q.stderr
            ok &= q.returncode != 0 and named; n += 1
            ev.append(f"  {rel} / {name}: exit {q.returncode}, names {token!r}: {named}")
    return ok and n == 10


def c2_references(work, ev):
    sys.path.insert(0, str(ROOT))
    from conformance.enumerator.solver import solve
    src = "\n".join(p.read_text() for p in (ROOT / "conformance/enumerator").glob("*.py"))
    independent = not re.search(r"^\s*(import|from)\s+.*ding_m0_ref", src, re.M)
    ev.append(f"enumerator does not import the reference judge: {independent}")
    V = R.load_validators(ROOT / "spec/schema-v3/schemas")
    rel = PKG / "releases" / "tiny-v1.1"; entries = json.loads((rel / "catalog.json").read_text())["entries"]; ok = independent and len(entries) == 6
    for e in entries:
        inst, rules = R.strict_loads((PKG / e["instance"]["path"]).read_bytes()), R.strict_loads((PKG / e["rules"]["path"]).read_bytes())
        ref = json.loads((PKG / "refs" / e["instance"]["sha256"][7:] / e["rules"]["sha256"][7:] / "tiny-v1.1" / "reference.json").read_text())
        got = solve(inst, rules)
        v = R.judge(inst, rules, R.jcs(got["schedule"]), V, None) if got.get("schedule") is not None else {"status": None, "objective": None}
        same = got["status"] == "optimal" and got["objective"] == ref["optimal"]["objective"] == v["objective"] and v["status"] == "valid"
        ok &= same
        ev.append(f"{e['name']}: enumerator {got['objective']} = published {ref['optimal']['objective']}, witness judged {v['status']} at {v['objective']}: {same}")
    return ok


def _legal_illegal(work, ev, docker):
    from lab.ledger import Ledger
    from lab.referee import Referee
    inst, rules, good, bad, objective = _odd_pair()
    opt, opt_obj = _odd_pair_optimum()
    forged = json.loads(good); forged["claimed_objective"] = 1
    pad = R.byte_bound(inst) + 10
    big = good[:-1] + b" " * pad + good[-1:]                                    # valid JSON, over the instance byte bound
    l0 = _private_dir(work, "c3-" + ("docker" if docker else "local"))
    runner = _runner(l0, docker)
    files = {"solve.py": SOLVER, "bad.json": bad, "forged.json": json.dumps(forged).encode(), "good.json": good, "opt.json": opt,
             "garbage.json": b"{not json", "big.json": big,
             "plan.json": json.dumps({"files": ["bad.json", "forged.json", "good.json", "good.json", "opt.json", "garbage.json", "big.json"], "gap": 0.15}).encode()}
    run_id = runner.submit(_runspec(runner, inst, rules, files, docker, 4, f"m0-accept:c3:{'docker' if docker else 'local'}"))["new"][0]
    outcome = runner.run(run_id)
    recs = runner.ledger.records("receipts"); (close,) = runner.ledger.records("attempt-close")
    j = _judge(l0, run_id)
    by = {s: j["verdicts"][s] for s in sorted(j["verdicts"])}
    ref = Referee(l0)
    verdicts = [v for v in ref.ledger.records("verdicts") if v["run_id"] == run_id]
    claims = {v["candidate_seq"]: v["objective_matches_claim"] for v in verdicts}
    want = [("infeasible", None), ("valid", objective), ("valid", objective), ("valid", opt_obj), ("invalid_format", None), ("resource_limit", None)]
    got = [(by[s]["status"], by[s]["objective"]) for s in sorted(by)]
    sel_seq = j["selection"]["selected_seq"]
    ok = ([r["status"] for r in recs] == ["accepted", "accepted", "accepted", "duplicate", "accepted", "accepted", "accepted"]
          and got == want and claims.get(2) is False and claims.get(3) is True and sel_seq == 5 and by[5]["objective"] == opt_obj
          and close["within_tolerance"] and outcome["state"] in ("timeout", "completed")
          and all(ref.verify_signature(v) for v in verdicts) and len(verdicts) == 6 and bool(Ledger(l0 / "ledger").verify()))
    ev.append(f"{'docker' if docker else 'local'}: outcome {outcome['state']}; receipts {[r['status'] for r in recs]}; "
              f"F-D {close['confirmed_ms'] - close['deadline_ms']} ms (within {TOLERANCE_MS}: {close['within_tolerance']}); "
              f"verdicts {got}; forged claim matches: {claims.get(2)}; selected seq {sel_seq} objective {by.get(sel_seq, {}).get('objective')} "
              f"(true optimum {opt_obj}); signatures and ledger verified")
    return ok


def c3_legal_illegal(work, ev, docker):
    ok = _legal_illegal(work, ev, False)
    if not docker:
        ev.append("docker leg skipped (--no-docker): C3 cannot pass")
        return None
    return _legal_illegal(work, ev, True) and ok


def _interrupt(work, ev, docker):
    from lab.referee import Referee
    from lab.runner import Runner
    inst, rules, good, bad, _ = _odd_pair()
    l0 = _private_dir(work, "c4-" + ("docker" if docker else "local"))
    runner = _runner(l0, docker)
    files = {"solve.py": SOLVER, "good.json": good, "bad.json": bad,
             "plan.json": json.dumps({"files": ["good.json", "bad.json", "good.json"], "gap": 0.3}).encode()}
    run_id = runner.submit(_runspec(runner, inst, rules, files, docker, 3, f"m0-accept:c4:{'docker' if docker else 'local'}"))["new"][0]
    backend = "docker" if docker else "local"
    child = subprocess.Popen([PY, "-B", "-m", "lab.cli", "run", "start", run_id, "--l0", str(l0), "--backend", backend], cwd=ROOT,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    t0 = time.time()
    while time.time() - t0 < 20 and not Runner(l0).ledger.records("manifests"):
        time.sleep(0.1)
    time.sleep(0.8); child.send_signal(signal.SIGKILL); child.wait()
    L = Runner(l0).ledger
    sealed = L.records("manifests"); finished = [x for x in L.records("runner-finished") if x.get("run_id") == run_id]
    mid = bool(sealed) and not finished and not L.records("attempt-close")
    if not mid:
        ev.append(f"{backend}: the SIGKILL did not land mid-attempt (sealed {bool(sealed)}, finished {bool(finished)}): inconclusive")
        return False
    deadline = sealed[0]["deadline_ms"]
    time.sleep(0.5)
    p = _cli("run", "recover", "--l0", l0, "--backend", backend)
    recs = L.records("receipts"); closes = L.records("attempt-close")
    j1 = _judge(l0, run_id); j2 = _judge(l0, run_id)
    again = Referee(l0)
    j3 = [again.publish_verdict(again.judge_capture(run_id, 1, r["capture_id"])) for r in recs if r["status"] == "accepted"]
    nverd = len([v for v in again.ledger.records("verdicts") if v["run_id"] == run_id])
    n_acc = len([r for r in recs if r["status"] == "accepted"])
    caps = [r["capture_id"] for r in recs]
    ok = (p.returncode == 0 and n_acc > 0 and len(recs) > 0 and len(caps) == len(set(caps)) and len(closes) == 1
          and closes[0]["deadline_ms"] == deadline and closes[0]["within_tolerance"]
          and len(j1["verdicts"]) == n_acc and all(v["ledger"] == ["new", "new"] for v in j1["verdicts"].values())
          and all(v["ledger"] == ["existing", "existing"] for v in j2["verdicts"].values()) and len(j3) == n_acc
          and all(s == ["existing", "existing"] for s in j3) and nverd == n_acc
          and j1["selection"]["outcome"] == "selected" and j2["selection"]["ledger"] == "existing")
    ev.append(f"{backend}: SIGKILL mid-attempt (sealed, not finished); `lab run recover --backend {backend}` exit {p.returncode}; "
              f"receipts {[r['status'] for r in recs]}; close deadline == sealed: {closes and closes[0]['deadline_ms'] == deadline}, "
              f"within tolerance: {closes and closes[0]['within_tolerance']}; judge #1 new x{len(j1['verdicts'])}, judge #2 and a "
              f"restarted referee existing; verdicts {nverd} == accepted {n_acc}; selection {j1['selection']['outcome']}, replay {j2['selection']['ledger']}")
    return ok


def c4_interrupt(work, ev, docker):
    ok = _interrupt(work, ev, False)
    if not docker:
        ev.append("docker leg skipped (--no-docker): C4 cannot pass")
        return None
    return _interrupt(work, ev, True) and ok


def c5_idempotency(work, ev):
    from lab.runner import Runner
    inst, rules, good, _, _ = _odd_pair()
    l0 = _private_dir(work, "c5"); runner = Runner(l0)
    files = {"solve.py": SOLVER, "good.json": good, "plan.json": b'{"files":["good.json"],"gap":0.1}'}
    spec = _runspec(runner, inst, rules, files, False, 2, "m0-accept:c5")
    f = Path(work) / "c5-spec.json"
    def submit(obj, indent=None):
        f.write_text(json.dumps(obj, indent=indent, sort_keys=indent is None)); p = _cli("run", "submit", f, "--l0", l0)
        return p.returncode, json.loads(p.stdout or "{}")
    rc1, a = submit(spec)
    reordered = dict(reversed(list(spec.items())))
    rc2, b = submit(reordered, indent=2)
    mutations = {"params": dict(spec, params={"different": 1}), "budget": dict(spec, budget=dict(spec["budget"], cpu_seconds=11)),
                 "seeds": dict(spec, seeds=[2])}
    conflicts = {k: submit(v) for k, v in mutations.items()}
    jobs, runs = runner.ledger.records("jobs"), runner.ledger.records("runs")
    ok = (rc1 == 0 and len(a.get("new", [])) == 1 and rc2 == 0 and b.get("reused") == a["new"] and b.get("new") == []
          and all(rc == 1 and [e[0] for e in out.get("errors", [])] == ["P.idempotency_conflict"] and out.get("new") == [] for rc, out in conflicts.values())
          and len(jobs) == 1 and len(runs) == 1)
    ev.append(f"`lab run submit`: first exit {rc1} new {len(a.get('new', []))}; reordered + re-indented JSON exit {rc2} reused {b.get('reused') == a.get('new')}; "
              + "; ".join(f"same key, changed {k} -> exit {rc} {[e[0] for e in out.get('errors', [])]}" for k, (rc, out) in conflicts.items())
              + f"; jobs {len(jobs)}, runs {len(runs)}")
    return ok


def c6_algorithm_cannot_tamper(work, ev, docker):
    if not docker:
        ev.append("skipped: needs the Docker sandbox (the local backend runs as the host user, for trusted development code only)")
        return None
    from lab.ledger import Ledger
    inst, rules, _, _, _ = _odd_pair()
    l0 = _private_dir(work, "c6"); runner = _runner(l0, True)
    from lab.referee import Referee
    Referee(l0)                                                                 # the referee key exists in this L0
    files = {"solve.py": ATTACKER, "l0path.txt": str(l0).encode()}
    spec = _runspec(runner, inst, rules, files, True, 3, "m0-accept:c6")
    run_id = runner.submit(spec)["new"][0]
    runner.run(run_id)
    recs = [r for r in runner.ledger.records("receipts") if r["status"] == "accepted"]
    probe = json.loads(runner.ledger.get(recs[0]["raw_sha256"])) if recs else {}
    (man,) = runner.ledger.records("manifests")
    rules_intact = R.digest(R.strict_loads(runner.ledger.get(man["rules"]))) == man["rules"] == spec["rules"]
    ledger_ok = bool(Ledger(l0 / "ledger").verify())
    stray = [p.name for p in l0.rglob("evil*")]
    ok = sorted(probe) == sorted(PROBES) and all(v != "SUCCEEDED" for v in probe.values()) and rules_intact and ledger_ok and not stray
    ev.append(f"all {len(PROBES)} probes ran: {sorted(probe) == sorted(PROBES)}; results {probe}; host: sealed rules unchanged {rules_intact}, "
              f"ledger verified {ledger_ok}, stray files in L0 {stray}")
    return ok


def c7_store_adapter(work, ev):
    from lab.ledger import Ledger
    from lab.notes import load_sapper, publish_notes
    from lab.notes.adapter import CREATOR, note_data, note_description
    l0 = next(iter(sorted(Path(work).glob("c4-local-*"))), None)
    if l0 is None:
        ev.append("no judged L0 from C4 to project"); return False
    sap = load_sapper(); outbox = Ledger(l0 / "ledger").records("note-outbox"); n = len(outbox)
    expected = {note_data(o)["lab.note_key"]: (note_data(o), note_description(o)) for o in outbox}
    res, graphs = [], {}
    for name in ("graph-a", "graph-a", "graph-b"):
        g = Path(work) / name
        if not g.exists():
            g.mkdir(); sap.Store(g).init("m0-acceptance", "notes projection")
        res.append(publish_notes(Ledger(l0 / "ledger"), l0, g, sap)); graphs[name] = g
    gc = Path(work) / "graph-c"; gc.mkdir(); sap.Store(gc).init("m0-acceptance", "cli projection"); graphs["graph-c"] = gc
    p = _cli("notes", "publish", "--l0", l0, "--graph", gc)
    cli_res = json.loads(p.stdout or "{}")

    def exact(f):
        want = expected.get((f.get("data") or {}).get("lab.note_key"))
        return (want is not None and f.get("creator") == CREATOR and f.get("title") is None and f.get("doc") is None
                and f.get("source_intent") is None and f.get("description") == want[1]
                and set(f["data"]) == set(want[0]) and all(str(f["data"][k]) == str(v) for k, v in want[0].items()))
    counts, clean = {}, True
    for name, g in graphs.items():
        notes = [f for f in sap.Store(g).list_facts() if f.get("kind") == "note"]
        counts[name] = len(notes); clean &= all(exact(f) for f in notes)
    ok = (n > 0 and res == [(n, 0), (0, n), (n, 0)] and p.returncode == 0 and cli_res == {"written": n, "already_present": 0}
          and all(c == n for c in counts.values()) and clean)
    ev.append(f"outbox notes {n}; graph A {res[0]} then {res[1]}; graph B {res[2]}; `lab notes publish` into graph C {cli_res}; "
              f"notes per graph {counts}; every note an exact identity-only projection by {CREATOR}: {clean}")
    return ok


CHECKS = [("C1", "dataset verify + five tamper classes per release, through lab", c1_dataset),
          ("C2", "independent enumerator re-solves the published optima", c2_references),
          ("C3", "Runner runs legal and illegal submissions; referee recomputes; true optimum selected", c3_legal_illegal),
          ("C4", "SIGKILL mid-attempt + recover: verdicts once, sealed deadline (local and Docker)", c4_interrupt),
          ("C5", "same idempotency key, different spec -> conflict (through lab)", c5_idempotency),
          ("C6", "the algorithm cannot modify rules, write the ledger or reach host secrets", c6_algorithm_cannot_tamper),
          ("C7", "thin Store adapter backfills idempotently, identity-only", c7_store_adapter)]
NEEDS_DOCKER = (c3_legal_illegal, c4_interrupt, c6_algorithm_cannot_tamper)


def run_acceptance(out=None, docker=True):
    out = Path(out) if out else Path(tempfile.mkdtemp(prefix="m0-acceptance-"))
    out.mkdir(parents=True, exist_ok=True); os.chmod(out, 0o700)
    results = []
    for cid, title, fn in CHECKS:
        ev, t0 = [], time.time()
        try:
            passed = fn(out, ev, docker=docker) if fn in NEEDS_DOCKER else fn(out, ev)
        except Exception as exc:
            passed = False; ev.append("ERROR " + "".join(traceback.format_exception_only(type(exc), exc)).strip())
        results.append({"id": cid, "title": title, "passed": passed, "seconds": round(time.time() - t0, 1), "evidence": ev})
    passed = all(r["passed"] is True for r in results)                         # a skipped check is not a pass
    summary = {r["id"]: ("PASS" if r["passed"] is True else "SKIP" if r["passed"] is None else "FAIL") for r in results}
    report = {"schema": "lab/m0-acceptance@2", "passed": passed, "summary": summary, "docker": docker,
              "tolerance_ms": TOLERANCE_MS, "report_dir": str(out), "checks": results}
    (out / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    md = [f"# M0 acceptance — {'PASS' if passed else 'FAIL'}", "", f"docker: {docker}; close tolerance {TOLERANCE_MS} ms (D-005)", ""]
    for r in results:
        md += [f"## {r['id']} {summary[r['id']]} · {r['title']} ({r['seconds']} s)"] + [f"- {e}" for e in r["evidence"]] + [""]
    (out / "report.md").write_text("\n".join(md))
    return report
