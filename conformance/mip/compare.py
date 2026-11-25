"""Black-box comparison for the preregistered M1-5 nine-case batch.

Run from the repository root with python -m conformance.mip.compare --output FILE.
--peers-only runs the independent baselines. --peers FILE reuses that evidence
for a later MIP run after verifying the paired input digests and budgets.
"""
import argparse
import hashlib
import json
import math
import subprocess
import sys
import tempfile
import time
from importlib.metadata import version
from pathlib import Path

from lab.cli.__main__ import judge_run
from lab.runner import Runner
from packages.scheduling.generator import make_ding_m0_rules

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "packages/scheduling"
SAMPLE = PKG / "generator/sample_54"
RULE_ID = "ding-m0-per-trip-none"
BGA_PARAMS = {"seed": 0, "params": {"pop_size": 12, "max_iter": 12, "decoder": "extended"}}


def canonical(value):
    # These registered schedules and inputs contain integer numbers and ASCII keys.
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def load(path):
    return json.loads(path.read_bytes())


def case(name, group, ipath, rpath, iid, rid):
    for path, expected in ((ipath, iid), (rpath, rid)):
        if digest(canonical(load(path))) != expected:
            raise ValueError(f"{name}: digest mismatch for {path}")
    return {"name": name, "group": group, "instance": iid, "rules": rid,
            "operations": sum(len(j["route"]) for j in load(ipath)["jobs"]),
            "mip_limit_s": 20 if group == "tiny-v1.1" else 60,
            "cp_limit_s": 20 if group == "tiny-v1.1" else 60}, ipath, rpath


def cases(work):
    tiny = load(PKG / "releases/tiny-v1.1/catalog.json")["entries"]
    if len(tiny) != 6:
        raise ValueError("the frozen tiny release must have six entries")
    for e in tiny:
        i, r = e["instance"], e["rules"]
        yield case(e["name"], "tiny-v1.1", PKG / i["path"], PKG / r["path"], i["sha256"], r["sha256"])

    catalog = load(SAMPLE / "catalog.json")
    rules = work / "sample-rules.json"
    rules.write_bytes(canonical(make_ding_m0_rules(rules_id=RULE_ID)))
    rules_id = catalog["compatible_ding_m0_rules_digests"][RULE_ID]

    def size(e):
        ops = sum(len(j["route"]) for j in load(SAMPLE / e["path"])["jobs"])
        s = e["stratum"]
        return ops, s["n"], s["m"], s["L"], e["seed"], e["instance_digest"]

    if len(catalog["entries"]) != 54:
        raise ValueError("the sample catalog must have 54 entries")
    for e in sorted(catalog["entries"], key=size)[:3]:
        name = f"{e['stratum_key']}-seed{e['seed']}"
        yield case(name, "sample_54", SAMPLE / e["path"], rules, e["instance_digest"], rules_id)


def cli(module, args, allowed_codes=(0,)):
    start = time.perf_counter()
    cp = subprocess.run([sys.executable, "-B", "-m", module, *map(str, args)],
                        cwd=ROOT, text=True, capture_output=True)
    elapsed = round(time.perf_counter() - start, 6)
    if cp.returncode not in allowed_codes:
        raise RuntimeError(f"{module} exited {cp.returncode}: {cp.stderr[-2000:] or cp.stdout[-1000:]}")
    return cp, elapsed


# A local oneshot bundle replays the schedule through the production Runner/CAS.
# Candidate bytes come from the solver CLI and never enter the Referee directly.
REPLAY = b'''from pathlib import Path
import os
out = Path(os.environ["LAB_OUTPUT"])
(out / ".candidate.tmp").write_bytes(Path(__file__).with_name("candidate.json").read_bytes())
(out / ".candidate.tmp").replace(out / "solution.json")
'''


def judge(instance, rules, schedule):
    with tempfile.TemporaryDirectory(prefix="m1-5-l0-") as folder:
        runner = Runner(Path(folder))
        i, r = runner.register(load(instance), load(rules))
        raw = canonical(schedule)
        spec = load(ROOT / "spec/schema-v3/examples/runtime/runspec.json")
        bundle = runner.bundle({"replay.py": REPLAY, "candidate.json": raw})
        spec.update(instances=[i], rules=r, seeds=[0], params={},
                    package=runner.ledger.put(b'{"name":"m1-5-replay"}'),
                    artifact={"bundle": bundle, "entry": [sys.executable, "replay.py"], "resources": []},
                    idempotency_key="m1-5:" + digest(raw)[7:])
        spec["budget"].update(wall_seconds=5, total_wall_seconds=10, cpu_seconds=5, mem_mib=256)
        spec["protocol"].update(mode="oneshot", min_interval_ms=0, close_tolerance_ms=150)
        submission = runner.submit(spec)
        if not submission["new"]:
            raise RuntimeError(f"Runner rejected schedule replay: {submission}")
        run_id, = submission["new"]
        outcome = runner.run(run_id)
        judged = judge_run(folder, run_id)
        verdicts = runner.ledger.records("verdicts")
        if outcome["state"] != "completed" or len(verdicts) != 1:
            raise RuntimeError(f"Witness replay did not complete: {outcome}, {judged}")
        v, = verdicts
        if v["schedule_raw"] != digest(raw) or v["instance"] != i or v["rules"] != r:
            raise ValueError("Referee verdict is bound to different inputs or witness")
        return {k: v[k] for k in ("status", "objective", "objective_matches_claim", "checker", "schedule_raw", "violations")}


def bga_upper(ipath, rpath, work):
    bdir = work / ipath.stem
    bdir.mkdir()
    (bdir / "instance.json").write_bytes(ipath.read_bytes())
    (bdir / "rules.json").write_bytes(rpath.read_bytes())
    (bdir / "params.json").write_bytes(canonical(BGA_PARAMS))
    _, wall = cli("solvers.bga", ["--input-dir", bdir, "--work-dir", bdir / "work",
                                  "--output-dir", bdir / "out", "--mode", "oneshot"])
    schedule = load(bdir / "out/solution.json")
    return {"schedule": schedule, "verdict": judge(ipath, rpath, schedule), "cli_seconds": wall}


def peer_results(meta, ipath, rpath, work):
    cp, wall = cli("conformance.cpsat", [ipath, rpath, "--seconds", meta["cp_limit_s"]], (0, 1, 2))
    cp_row = json.loads(cp.stdout)
    status = cp_row["status"]
    if status not in ("OPTIMAL", "FEASIBLE", "UNKNOWN") or (cp.returncode == 0) != (status == "OPTIMAL"):
        raise ValueError(f"Unexpected CP-SAT result: {status}, exit {cp.returncode}")
    row = {k: cp_row.get(k) for k in ("status", "objective", "best_bound", "model_sha256", "wall_seconds", "schedule")}
    row.update(cli_seconds=wall, exit_code=cp.returncode)
    if row["schedule"] is not None:
        row["verdict"] = judge(ipath, rpath, row["schedule"])
    peers = {"cp_sat": row}
    if meta["group"] == "tiny-v1.1":
        en, wall = cli("conformance.enumerator", [ipath, rpath, "--max-seconds", "60", "--max-states", "500000"])
        en_row = json.loads(en.stdout)
        peers["enumerator"] = {k: en_row[k] for k in ("objective", "status", "elapsed_seconds", "states")}
        peers["enumerator"]["cli_seconds"] = wall
    else:
        peers["bga"] = bga_upper(ipath, rpath, work)
    return peers


def mip_result(meta, ipath, rpath, bga, work):
    args = [ipath, rpath, "--seconds", meta["mip_limit_s"]]
    start = None
    if bga is not None:
        raw = canonical(bga["schedule"])
        verdict = bga["verdict"]
        if verdict["status"] != "valid" or verdict["schedule_raw"] != digest(raw):
            raise ValueError("BGA start must have a valid, matching Referee verdict")
        path = work / "mip-start.json"
        path.write_bytes(raw)
        args.extend(["--upper-schedule", path])
        start = {"source": "bga", "schedule_raw": digest(raw), "objective": verdict["objective"]}
    cp, elapsed = cli("conformance.mip", args, (0, 1, 2))
    result = json.loads(cp.stdout)
    if result["status"] not in ("optimal", "time_limit"):
        raise ValueError(f"{meta['name']}: unexpected MIP status {result['status']}")
    row = dict(result, cli_seconds=elapsed, exit_code=cp.returncode, start=start)
    if row["schedule"] is not None:
        row["verdict"] = judge(ipath, rpath, row["schedule"])
    return row


def check_witness(result):
    witness = result.get("schedule")
    if witness is None:
        return result["objective"] is None
    v = result["verdict"]
    return (v["status"] == "valid" and v["objective"] == result["objective"]
            and v["schedule_raw"] == digest(canonical(witness)))


def compare(row):
    mip, cp = row["mip"], row["cp_sat"]
    checks = {"cp_witness": check_witness(cp), "mip_witness": check_witness(mip)}
    peer_optima = []
    if cp["status"] == "OPTIMAL":
        checks["cp_proof"] = cp["objective"] is not None and cp["best_bound"] == cp["objective"]
        peer_optima.append(cp["objective"])
    if "enumerator" in row:
        en = row["enumerator"]
        checks["tiny_exact_peers"] = en["status"] == "optimal" and cp["status"] == "OPTIMAL" and cp["objective"] == en["objective"]
        peer_optima.append(en["objective"])
    upper_bounds = [v for v in (mip["objective"], cp["objective"]) if v is not None]
    if "bga" in row:
        witness = row["bga"]
        v = witness["verdict"]
        checks["bga_witness"] = v["status"] == "valid" and v["schedule_raw"] == digest(canonical(witness["schedule"]))
        if checks["bga_witness"]:
            upper_bounds.append(v["objective"])
    if not upper_bounds:
        raise ValueError("No feasible upper bound for this case")
    best_upper = min(upper_bounds)
    checks["mip_lower_le_feasible_upper"] = (mip["lower_bound"] is not None and math.isfinite(mip["lower_bound"])
                                             and mip["lower_bound"] <= best_upper + 1e-6)
    if cp["best_bound"] is not None:
        checks["cp_lower_le_feasible_upper"] = math.isfinite(cp["best_bound"]) and cp["best_bound"] <= best_upper + 1e-6
    if mip["status"] == "optimal":
        checks["mip_proof"] = (mip["objective"] is not None and mip["lower_bound"] is not None
                               and abs(mip["objective"] - mip["lower_bound"]) <= 1e-6)
        checks["mip_le_feasible_upper"] = mip["objective"] == best_upper
        if peer_optima:
            checks["exact_agreement"] = all(mip["objective"] == v for v in peer_optima)
    if peer_optima:
        checks["known_optimum_le_feasible_upper"] = all(v is not None and v <= best_upper for v in peer_optima)
        if mip["lower_bound"] is not None:
            checks["mip_lower_le_known_optimum"] = all(mip["lower_bound"] <= v + 1e-6 for v in peer_optima)
    return {"checks": checks, "ok": all(checks.values()), "known_peer_optimum": peer_optima[0] if peer_optima else None,
            "best_verified_upper": best_upper, "mip_optimum_matched": checks.get("exact_agreement", False)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--peers-only", action="store_true")
    modes.add_argument("--peers", type=Path, help="reuse an earlier --peers-only output from the same batch")
    args = parser.parse_args()
    peer_versions = {"ortools": version("ortools"), "python": sys.version.split()[0]}
    evidence = {"schema": "m1-5-comparison-v1", "peer_versions": peer_versions,
                "sample_order": ["total_operations", "n", "m", "L", "seed", "instance_digest"],
                "dev_rules": RULE_ID, "bga_params": BGA_PARAMS,
                "enumerator_limits": {"max_states": 500_000, "max_seconds": 60}, "rows": []}
    cached_rows = None
    if args.peers:
        cache = load(args.peers)
        for k, value in evidence.items():
            if k != "rows" and cache[k] != value:
                raise ValueError(f"Incompatible peer evidence header: {k}")
        cached_rows = cache["rows"]
        if len(cached_rows) != 9 or any("mip" in row for row in cached_rows):
            raise ValueError("Expected exactly nine peer-only records")
    if not args.peers_only:
        evidence["mip_version"] = version("highspy")
    with tempfile.TemporaryDirectory(prefix="m1-5-inputs-") as tmp:
        work = Path(tmp)
        for index, (meta, ipath, rpath) in enumerate(cases(work)):
            print(meta["name"], file=sys.stderr, flush=True)
            if cached_rows is None:
                row = {"case": meta, **peer_results(meta, ipath, rpath, work)}
            else:
                row = dict(cached_rows[index])
                if row["case"] != meta:
                    raise ValueError(f"Peer input or budget mismatch: {meta['name']}")
                for result in (row["cp_sat"], row.get("bga", {})):
                    if result.get("schedule") is not None and judge(ipath, rpath, result["schedule"]) != result["verdict"]:
                        raise ValueError(f"Cached witness no longer replays: {meta['name']}")
            if not args.peers_only:
                row["mip"] = mip_result(meta, ipath, rpath, row.get("bga"), work)
                row["comparison"] = compare(row)
            evidence["rows"].append(row)
    args.output.write_text(json.dumps(evidence, indent=2, sort_keys=True, allow_nan=False) + "\n")
    return int(any(not r["comparison"]["ok"] for r in evidence["rows"] if "comparison" in r))


if __name__ == "__main__":
    sys.exit(main())
