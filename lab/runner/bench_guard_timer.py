"""Measure one long wait vs. a 12 ms re-arm on 30 paired host deadlines (no Docker)."""
import argparse
import json
import threading
import time
from pathlib import Path


def compare():
    count = 30
    deadline_zero = time.monotonic_ns() + 3_200_000_000
    samples = [{} for _ in range(count)]

    def wait_for_deadline(index, strategy):
        stop = threading.Event()
        deadline = deadline_zero + index * 100_000_000
        if strategy == "two_waits":
            stop.wait((deadline - time.monotonic_ns() - 12_000_000) / 1e9)
        while True:
            remaining = deadline - time.monotonic_ns()
            if remaining <= 0:
                break
            stop.wait(remaining / 1e9)
        samples[index][strategy] = (time.monotonic_ns() - deadline) / 1e6

    threads = []
    for index in range(count):
        strategies = ("one_wait", "two_waits")
        # Alternate launch order within pairs; both strategies target the same D.
        for strategy in strategies if index % 2 == 0 else reversed(strategies):
            worker = threading.Thread(target=wait_for_deadline, args=(index, strategy))
            worker.start()
            threads.append(worker)
    for worker in threads:
        worker.join()
    return {"method": "30 paired monotonic deadlines at 100 ms spacing", "prewake_ms": 12, "rows": samples}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = compare()
    with args.output.open("x") as f:
        json.dump(result, f, indent=2)
        f.write("\n")
    for mode in ("one_wait", "two_waits"):
        ms = sorted(sample[mode] for sample in result["rows"])
        print(mode, {"p50_ms": ms[14], "p95_ms": ms[28], "max_ms": ms[29]})


if __name__ == "__main__":
    main()
