"""CLI for verifying a signed-off dataset using its release lock."""
import argparse
import sys
from pathlib import Path

from .verify import DatasetError, verify


def main():
    parser = argparse.ArgumentParser(prog="python -m lab.dataset")
    sub = parser.add_subparsers(dest="command", required=True)
    command = sub.add_parser("verify", help="verify the release and replay every fixture")
    command.add_argument("release", type=Path)
    command.add_argument("--lock", required=True, type=Path)
    args = parser.parse_args()
    try:
        count, valid, invalid = verify(args.release, args.lock)
    except DatasetError as exc:
        print(f"dataset verify: {exc}", file=sys.stderr)
        return 1
    print(f"OK {args.release.name}: {count} instances, {valid} valid and {invalid} invalid witnesses")
    return 0


if __name__ == "__main__":
    sys.exit(main())
