"""bin/lab images — prepare and check what a study needs from Docker.

  bin/lab images build [--no-pi] [--deps DIR]   build both images and the seat site-packages for this Docker CPU
  bin/lab images check [--deps DIR]             report image ids, base digests, arch and site-packages; exit 1 if not ready
  bin/lab images deps  [--deps DIR] [--force]   only (re)create the seat site-packages
"""
import argparse
import json
import sys
from pathlib import Path

from . import DEFAULT_DEPS, ImageError, build, check, prepare_deps


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="lab images", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build"); b.add_argument("--no-pi", action="store_true")
    for s in (b, sub.add_parser("check"), sub.add_parser("deps")):
        s.add_argument("--deps", type=Path, default=DEFAULT_DEPS)
    sub.choices["deps"].add_argument("--force", action="store_true")
    args = p.parse_args(argv)
    try:
        if args.cmd == "build":
            out = {"images": build(pi=not args.no_pi), "linux_deps": prepare_deps(args.deps)}
        elif args.cmd == "deps":
            out = prepare_deps(args.deps, force=args.force)
        else:
            out = check(args.deps)
            print(json.dumps(out, ensure_ascii=False, indent=1))
            return 1 if out["problems"] else 0
    except ImageError as exc:
        print(f"lab images: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
