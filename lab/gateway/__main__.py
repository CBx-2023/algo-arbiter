"""Serve the D3 model gateway or issue an operator-authorized seat credential."""
import argparse
import json
import os
from pathlib import Path
import sys

from .meter import Authority, Denied, Meter
from .server import FAKE_KEY, Gateway, GatewayServer, Handler, Upstream, read_key


def scan_stream(stream, key):
    total, found, overlap = 0, False, b""
    while True:
        chunk = stream.read(65536)
        if not chunk:
            return total, found
        total += len(chunk)
        window = overlap + chunk
        found |= key in window
        overlap = window[1-len(key):]


def audit(state, logs, key, stdin_log=None):
    total, found = 0, False
    paths = [p for p in state.rglob("*") if p.is_file()] + list(logs)
    for path in paths:
        with path.open("rb") as stream:
            size, hit = scan_stream(stream, key)
        total += size
        found |= hit
    stdin_bytes = 0
    if stdin_log is not None:
        stdin_bytes, hit = scan_stream(stdin_log, key)
        total += stdin_bytes
        found |= hit
    return {"provider_secret_scan": "failed" if found else "passed",
            "scanned_bytes": total, "stdin_bytes": stdin_bytes}


def new_token_file(path, meter, args):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(meter.issue(args.seat_id, args.generation, args.task_id) + "\n")
            f.flush()
            os.fsync(f.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("serve", "serve-fake", "issue"):
        p = actions.add_parser(name)
        p.add_argument("--state", type=Path, required=True, help="persistent global gateway meter, shared by all seats")
        p.add_argument("--daemon-l0", type=Path, required=True, help="trusted daemon state/l0, mounted read-only")
        if name == "issue":
            p.add_argument("--seat-id", required=True)
            p.add_argument("--generation", type=int, required=True)
            p.add_argument("--task-id", required=True)
            p.add_argument("--token-file", type=Path, required=True, help="new operator-delivered credential")
        else:
            p.add_argument("--bind", required=True, help="internal-network interface address")
            p.add_argument("--port", required=True, type=int)
            if name == "serve":
                p.add_argument("--key-file", type=Path, required=True)
            else:
                p.add_argument("--upstream", required=True, help="local fake HTTP completions URL")
    actions.add_parser("report").add_argument("--state", type=Path, required=True)
    verify = actions.add_parser("audit")
    verify.add_argument("--state", type=Path, required=True)
    verify.add_argument("--log-file", type=Path, action="append", default=[])
    verify.add_argument("--stdin-log", action="store_true", help="also scan logging bytes piped to stdin")
    keymode = verify.add_mutually_exclusive_group(required=True)
    keymode.add_argument("--key-file", type=Path)
    keymode.add_argument("--fake-key", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "report":
        if not (args.state / "ledger" / "FORMAT").is_file():
            raise ValueError("gateway state missing")
        print(json.dumps(Meter(args.state, None).report(), sort_keys=True))
        return
    if args.action == "audit":
        if not (args.state / "ledger" / "FORMAT").is_file():
            raise ValueError("gateway state missing")
        result = audit(args.state, args.log_file, FAKE_KEY if args.fake_key else read_key(args.key_file),
                       sys.stdin.buffer if args.stdin_log else None)
        print(json.dumps(result))
        if result["provider_secret_scan"] != "passed":
            raise SystemExit(1)
        return
    meter = Meter(args.state, Authority(args.daemon_l0))
    if args.action == "issue":
        new_token_file(args.token_file, meter, args)
        return
    upstream = Upstream(read_key(args.key_file)) if args.action == "serve" else Upstream(FAKE_KEY, args.upstream)
    with GatewayServer((args.bind, args.port), Handler) as server:
        server.gateway = Gateway(meter, upstream)
        server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except Denied as exc:
        sys.exit(exc.code)
    except Exception as exc:
        # In particular avoid printing an interpolated URL, response body, or secret.
        sys.exit("gateway operation failed (" + type(exc).__name__ + ")")
