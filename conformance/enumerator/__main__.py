"""python -m conformance.enumerator INSTANCE RULES > result.json"""
import argparse
import json
from pathlib import Path
import resource
import sys
import time

from . import SearchLimit, solve
from .inputs import parse


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instance", type=Path)
    parser.add_argument("rules", type=Path)
    parser.add_argument("--max-states", type=int, default=500_000)
    parser.add_argument("--max-seconds", type=float, default=60)
    args = parser.parse_args()
    start = time.perf_counter()
    try:
        result = solve(parse(args.instance.read_bytes()), parse(args.rules.read_bytes()),
                       max_states=args.max_states, max_seconds=args.max_seconds)
    except SearchLimit as exc:
        print(json.dumps({"status": "unproven", "reason": str(exc)}))
        return 2
    except (ValueError, OSError) as exc:
        print(json.dumps({"status": "invalid_input", "reason": str(exc)}))
        return 1
    elapsed = time.perf_counter() - start
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    result.update(elapsed_seconds=elapsed, peak_rss_bytes=peak if sys.platform == "darwin" else peak * 1024)
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
