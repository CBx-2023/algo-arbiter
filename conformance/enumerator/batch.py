"""Measure the authorized tiny batch, with a fresh solver process per input.

The referee is imported only here (and via this adapter in tests); it sees
completed witnesses and never participates in choices, bounds, or pruning.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "spec/schema-v3"
GOLDEN = ("g11-none", "g11-trip", "circle-boundary", "unequal-p", "terminal-unblock-needed",
          "no-transport-needed", "zero-buffer-blocked")


def black_box():
    spec = importlib.util.spec_from_file_location("wp4_reference_blackbox", SPEC / "ding_m0_ref.py")
    ref = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ref)
    validators = ref.load_validators(SPEC / "schemas")

    def check(instance, rules, schedule):
        raw = json.dumps(schedule, separators=(",", ":")).encode()
        result = ref.judge(instance, rules, raw, validators)
        if result["status"] != "valid" or result["objective_matches_claim"] is not True:
            raise AssertionError(result)
        return result["objective"]
    return check


def inputs(dataset):
    for name in GOLDEN:
        path = SPEC / "examples/cases" / name
        yield f"golden/{name}", path / "instance.json", path / "rules.json"
    if dataset:
        catalog = json.loads((dataset / "releases/tiny-v1/catalog.json").read_bytes())
        for entry in catalog["entries"]:
            yield f"tiny/{entry['name']}", dataset / entry["instance"]["path"], dataset / entry["rules"]["path"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, help="WP3 packages/scheduling directory")
    parser.add_argument("--output", type=Path, help="write all witnesses and metrics here")
    args = parser.parse_args()
    verify = black_box()
    rows = []
    for name, instance_path, rules_path in inputs(args.dataset.resolve() if args.dataset else None):
        run = subprocess.run([sys.executable, "-B", "-m", "conformance.enumerator",
                              str(instance_path), str(rules_path)], cwd=ROOT, capture_output=True, text=True)
        if run.returncode:
            raise RuntimeError(f"{name}: {run.stdout} {run.stderr}")
        row = json.loads(run.stdout)
        if row["status"] != "optimal":
            raise AssertionError((name, row["status"]))
        value = verify(json.loads(instance_path.read_bytes()), json.loads(rules_path.read_bytes()), row["schedule"])
        if value != row["objective"]:
            raise AssertionError((name, value, row["objective"]))
        row.update(case=name, referee_status="valid")
        rows.append(row)
        print(f"{name} OPT={value} U={row['first_feasible_upper']} states={row['states']} "
              f"plans={row['plans']} solve_ms={row['elapsed_seconds']*1000:.2f} "
              f"rss_MiB={row['peak_rss_bytes']/2**20:.2f} referee=valid")
    if args.output:
        args.output.write_text(json.dumps(rows, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
