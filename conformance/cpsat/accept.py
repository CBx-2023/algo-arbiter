"""Small-batch audit entry point. Only this test harness calls the frozen judge as a black box."""

import argparse
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import resource
import subprocess
import sys
import time

from conformance.cpsat.model import TinyModel, digest
from packages.scheduling.bounds import evaluate

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "spec/schema-v3/examples/cases"
GOLDEN = (
    "g11-none",
    "g11-trip",
    "circle-boundary",
    "unequal-p",
    "terminal-unblock-needed",
    "no-transport-needed",
    "zero-buffer-blocked",
)
HERE = Path(__file__).resolve().parent


def read(path):
    return json.loads(path.read_bytes())


def blackbox():
    path = ROOT / "spec/schema-v3/ding_m0_ref.py"
    spec = spec_from_file_location("wp13_blackbox", path)
    referee = module_from_spec(spec)
    spec.loader.exec_module(referee)
    return referee, referee.load_validators(path.parent / "schemas")


def valid_witness(referee, validators, instance, rules, schedule):
    raw = json.dumps(schedule, separators=(",", ":")).encode()
    verdict = referee.judge(instance, rules, raw, validators)
    if verdict["status"] != "valid" or verdict["objective"] != schedule["claimed_objective"]:
        raise ValueError(f"black-box judge rejected witness: {verdict}")
    return verdict["objective"]


def solve_one(instance, rules):
    t = time.perf_counter()
    result = TinyModel(instance, rules).solve()
    result["model_and_solve_seconds"] = time.perf_counter() - t
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    result["peak_rss_bytes"] = rss if sys.platform == "darwin" else rss * 1024
    return result


def small_batch(catalog):
    referee, validators = blackbox()
    inputs = [
        (name, read(CASES / name / "instance.json"), read(CASES / name / "rules.json"))
        for name in GOLDEN
    ]
    if catalog:
        package = catalog.parents[2]
        for row in read(catalog)["entries"]:
            inst = read(package / row["instance"]["path"])
            rules = read(package / row["rules"]["path"])
            if (digest(inst), digest(rules)) != (row["instance"]["sha256"], row["rules"]["sha256"]):
                raise ValueError(f"catalog digest mismatch: {row['name']}")
            inputs.append(("tiny/" + row["name"], inst, rules))
    else:
        for row in read(HERE / "evidence.json")["cases"]:
            if row["name"].startswith("tiny/"):
                inputs.append((row["name"], row["instance"], row["rules"]))
    if len(inputs) > 27:
        raise ValueError("this command is limited to 27 small cases")
    cases = []
    for name, instance, rules in inputs:
        # Fresh process per case so peak RSS is not inherited from previous solves.
        child = subprocess.run(
            [sys.executable, "-m", "conformance.cpsat.accept", "--child"],
            input=json.dumps([instance, rules]),
            text=True,
            capture_output=True,
            check=True,
            cwd=ROOT,
            timeout=90,
        )
        result = json.loads(child.stdout)
        objective = valid_witness(referee, validators, instance, rules, result["schedule"])
        bounds = evaluate(instance, rules)
        if result["status"] != "OPTIMAL" or result["best_bound"] != objective:
            raise ValueError(f"no exact integer proof for {name}: {result['status']}")
        if any(b["ticks"] > objective for b in bounds.values() if b["status"] == "ok"):
            raise ValueError(f"invalid lower bound for {name}")
        print(
            name,
            objective,
            result["branches"],
            f"{result['model_and_solve_seconds']:.5f}s",
            f"{result['peak_rss_bytes'] / 1048576:.2f} MiB",
            flush=True,
        )
        row = dict(
            name=name,
            instance_digest=digest(instance),
            rules_digest=digest(rules),
            solution=result,
            bounds=bounds,
        )
        if name.startswith("tiny/"):
            row.update(instance=instance, rules=rules)
        cases.append(row)
    appendix = {}
    for name in ("appendix-a-trip", "appendix-a-units"):
        path = CASES / name
        instance, rules, schedule = (
            read(path / (field + ".json")) for field in ("instance", "rules", "schedule")
        )
        ub = valid_witness(referee, validators, instance, rules, schedule)
        bounds = evaluate(instance, rules)
        if any(b["ticks"] > ub for b in bounds.values() if b["status"] == "ok"):
            raise ValueError(f"bound exceeds appendix witness for {name}")
        appendix[name] = dict(feasible_ub=ub, bounds=bounds)
    return dict(cases=cases, appendix=appendix)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--catalog", type=Path, help="WP3 tiny-v1 catalog (default: replay recorded inputs)"
    )
    parser.add_argument(
        "--write-evidence", type=Path, help="save full input provenance, witness and solve logs"
    )
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        print(json.dumps(solve_one(*json.load(sys.stdin))))
    else:
        evidence = small_batch(args.catalog)
        if args.write_evidence:
            args.write_evidence.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
        print("verified:", len(evidence["cases"]), "optimal schedules; 2 appendix upper bounds")
