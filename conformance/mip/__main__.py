import argparse
import json
import os
import sys
from pathlib import Path

from .model import solve


def main():
    parser = argparse.ArgumentParser(description="Solve a registered ding-m0 case using HiGHS MIP.")
    parser.add_argument("instance", type=Path)
    parser.add_argument("rules", type=Path)
    parser.add_argument("--seconds", type=float, default=60, help="HiGHS solve time limit")
    parser.add_argument("--upper-schedule", type=Path, help="Optional schedule@3 starting point")
    args = parser.parse_args()
    upper = json.loads(args.upper_schedule.read_bytes()) if args.upper_schedule else None
    # HiGHS 1.16 prints its banner from C++ during construction, before any
    # per-model options take effect. Keep stdout a single machine-readable JSON.
    sys.stdout.flush()
    saved = os.dup(1)
    try:
        os.dup2(2, 1)
        result = solve(json.loads(args.instance.read_bytes()), json.loads(args.rules.read_bytes()),
                       args.seconds, upper)
    finally:
        os.dup2(saved, 1)
        os.close(saved)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
