"""lab mvp — run one preregistered study end to end (docs/design/MVP.md).

  bin/lab mvp run --fake                 scripted seat, small BGA, n=6 holdout (CI)
  bin/lab mvp run --real                 DeepSeek seat through the gateway, paper BGA params, n=10 holdout
  bin/lab mvp run --study ID ...         rerun the same study id to resume after a crash
  bin/lab mvp verify --release FILE --preregistration DIGEST   offline check of a retired holdout
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="lab mvp", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    mode = r.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fake", action="store_true")
    mode.add_argument("--real", action="store_true")
    r.add_argument("--study", help="study id (default: mvp-<mode>-<UTC time>)")
    r.add_argument("--root", type=Path, help="private study root (default: $LAB_MVP_HOME or ~/.sapper-lab/mvp/<study>)")
    r.add_argument("--linux-deps", type=Path, default=os.environ.get("SEAT_LINUX_DEPS"),
                   help="Linux site-packages for the seat containers (see ops/seat/WORKSPACE.md)")
    r.add_argument("--concurrency", type=int, default=4)
    r.add_argument("--harness", choices=("pi", "lite"), default="pi",
                   help="seat agent: pi (open-source pi coding agent, default) or lite (lab-lite-agent)")
    v = sub.add_parser("verify")
    v.add_argument("--release", type=Path, required=True)
    v.add_argument("--preregistration", required=True)
    args = p.parse_args(argv)

    if args.cmd == "verify":
        from lab.holdout.service import verify_release
        print(json.dumps(verify_release(args.release, args.preregistration), ensure_ascii=False))
        return 0

    from .orchestrate import default_root, run_study
    mode_name = "real" if args.real else "fake"
    study = args.study or time.strftime(f"mvp-{mode_name}-%Y%m%dT%H%M%SZ", time.gmtime())
    root = args.root or default_root(study)
    out = run_study(root, study=study, mode=mode_name, linux_deps=args.linux_deps, concurrency=args.concurrency,
                    harness=args.harness)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["conclusion"] in ("supported", "not_supported", "no_candidate", "inconclusive") else 1


if __name__ == "__main__":
    sys.exit(main())
