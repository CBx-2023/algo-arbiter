"""Trusted local holdout operator. Only retire writes an approved disclosure; stdout is metadata."""
import argparse
import json
from pathlib import Path
import sys

from .derivation import pilot_plan
from .service import Holdout, verify_release


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--l0", type=Path, help="private authority directory outside the repository and cloud storage")
    commands = parser.add_subparsers(dest="command", required=True)
    for cmd in ("preregister","approve","derive","close","retire"):
        sub = commands.add_parser(cmd)
        sub.add_argument("study")
        if cmd == "preregister":
            sub.add_argument("--claim", required=True)
            group = sub.add_mutually_exclusive_group(required=True)
            group.add_argument("--plan", type=Path)
            group.add_argument("--nine-case-pilot", action="store_true")
        elif cmd == "approve":
            sub.add_argument("--action", choices=("derive","reveal"), required=True)
            sub.add_argument("--target", required=True)
            sub.add_argument("--id", required=True)
            sub.add_argument("--expires-ms", type=int, required=True, help="absolute UTC Unix milliseconds")
        elif cmd == "retire":
            sub.add_argument("--out", type=Path, required=True, help="designated release file outside L0 and repository")
    verify = commands.add_parser("verify")
    verify.add_argument("release", type=Path)
    verify.add_argument("--prereg", required=True, help="previously published preregistration digest")
    args = parser.parse_args(argv)
    if args.command != "verify" and args.l0 is None:
        parser.error("--l0 is required for owner operations")
    try:
        if args.command == "verify":
            result = verify_release(args.release, args.prereg)
        else:
            service = Holdout(args.l0)
            if args.command == "preregister":
                plan = pilot_plan() if args.nine_case_pilot else json.loads(args.plan.read_bytes())
                result = service.preregister(args.study, args.claim, plan)
            elif args.command == "approve":
                result = service.approve(args.study, args.action, args.target, args.id, args.expires_ms)
            elif args.command == "retire":
                result = service.retire(args.study, args.out)
            else:
                result = getattr(service, args.command)(args.study)
    except Exception as exc:
        # Generator/validator exceptions can include data values. Emit only a
        # type; operational diagnostics must not disclose an unopened batch.
        print("holdout operation refused: " + type(exc).__name__, file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
