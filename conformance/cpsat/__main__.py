"""Solve one registered tiny instance and print status, bounds and full witness as JSON."""

import argparse
import json
from pathlib import Path

from conformance.cpsat.model import TinyModel
from packages.scheduling.bounds import evaluate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instance", type=Path)
    parser.add_argument("rules", type=Path)
    parser.add_argument("--seconds", type=float, default=15)
    args = parser.parse_args()
    instance, rules = (json.loads(f.read_bytes()) for f in (args.instance, args.rules))
    result = TinyModel(instance, rules).solve(args.seconds)
    result["analytical_bounds"] = evaluate(instance, rules)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "OPTIMAL" else 1


if __name__ == "__main__":
    raise SystemExit(main())
