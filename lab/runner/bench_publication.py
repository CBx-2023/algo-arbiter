"""Repeat the real Darwin observer suites in fresh interpreters. No retry or result filtering."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=("publication", "runner"))
    parser.add_argument("--runs", type=int)
    parser.add_argument("--logs", type=Path, help="New directory, preferably outside the worktree")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("these acceptance runs measure the Darwin FSEvents backend")
    count = args.runs if args.runs is not None else {"publication": 50, "runner": 5}[args.suite]
    if count < 1:
        parser.error("--runs must be positive")
    if args.logs:
        args.logs.mkdir(mode=0o700, parents=True, exist_ok=False)
        folder = args.logs
    else:
        folder = Path(tempfile.mkdtemp(prefix="wp8c-" + args.suite + "-"))
    print("logs:", folder, flush=True)
    tests = (["lab.runner.tests.test_publication"] if args.suite == "publication" else
             ["discover", "-s", "lab/runner/tests", "-p", "test*.py"])
    argv = [sys.executable, "-B", "-m", "unittest", *tests]
    result = {
        "system": platform.platform(), "python": sys.version.split()[0], "argv": argv,
        "head_at_start": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "code_at_start": {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                          for p in sorted((ROOT / "lab/runner").rglob("*.py"))},
        "trials": [],
    }
    for n in range(1, count + 1):
        t = time.monotonic()
        cp = subprocess.run(argv, cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        elapsed = time.monotonic() - t
        (folder / f"{n:03}.log").write_text(cp.stdout)
        ran = re.search(r"^Ran (\d+) tests? in ", cp.stdout, re.M)
        ok = cp.returncode == 0 and ran is not None and "skipped=" not in cp.stdout
        result["trials"].append(dict(n=n, rc=cp.returncode, ok=ok, seconds=round(elapsed,3),
                                     tests=int(ran[1]) if ran else 0))
        (folder / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
        if not ok or n % 10 == 0 or args.suite == "runner" or n == count:
            print(f"{n}/{count}: {sum(x['ok'] for x in result['trials'])} passed so far", flush=True)
    return int(not all(x["ok"] for x in result["trials"]))


if __name__ == "__main__":
    raise SystemExit(main())
