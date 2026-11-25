#!/usr/bin/env python3
"""One authenticated D3 request over a Unix stream socket."""
import argparse
import json
import os
import socket
import sys
from pathlib import Path

MAX_FRAME = 1024 * 1024


def call(endpoint, token, verb, *, seat_id=None, generation=None, include_context=False, **params):
    request = {"verb": verb, "params": params, "token": token}
    if seat_id is not None:
        request.update(seat_id=seat_id, generation=generation)
    if include_context:
        request["include_context"] = True
    return exchange(endpoint, request)


def exchange(endpoint, request):
    wire = json.dumps(request, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    if len(wire) > MAX_FRAME:
        raise ValueError("request exceeds frame limit")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(15)
        conn.connect(str(endpoint))
        conn.sendall(wire)
        with conn.makefile("rb") as stream:
            # A list projection can join many individually bounded requests.
            answer = stream.readline()
    if not answer.endswith(b"\n"):
        raise ValueError("incomplete daemon response")
    return json.loads(answer)


def seat_main():
    """Standalone, standard-library-only lab command for an isolated seat."""
    p = argparse.ArgumentParser(prog="lab", description="Call a D3 seat verb over its Unix socket.")
    p.add_argument("verb", help="e.g. task.list, task.show, input.list, dev.run, freeze or task.accept")
    for flag, env in (("socket", "SOCKET"), ("token-file", "TOKEN_FILE"),
                      ("seat-id", "ID"), ("generation", "GENERATION")):
        default = os.environ.get("LAB_SEAT_" + env)
        p.add_argument("--" + flag, default=default, required=not default,
                       type=int if flag == "generation" else str, help="default: LAB_SEAT_" + env)
    p.add_argument("--context", action="store_true", help="include a current-state projection beside the original result")
    source = p.add_mutually_exclusive_group()
    source.add_argument("--params", help="JSON object; use --params-file - for stdin")
    source.add_argument("--params-file", help="path to a JSON object, or - for stdin")
    args = p.parse_args()
    try:
        raw = args.params if args.params is not None else "{}"
        if args.params_file is not None:
            raw = sys.stdin.buffer.read() if args.params_file == "-" else Path(args.params_file).read_bytes()
        params = json.loads(raw)
        if not isinstance(params, dict):
            raise ValueError("expected a JSON object")
        req = {"verb": args.verb, "params": params, "seat_id": args.seat_id,
               "generation": args.generation, "token": Path(args.token_file).read_text().strip()}
        if args.context:
            req["include_context"] = True
        result = exchange(args.socket, req)
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": "client_error", "message": str(exc)}))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return int(not result["ok"])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("socket")
    p.add_argument("verb")
    p.add_argument("--token-file", type=Path, required=True)
    p.add_argument("--seat-id")
    p.add_argument("--generation", type=int)
    p.add_argument("--params-file", type=Path, help="JSON object (default {})")
    args = p.parse_args()
    params = json.loads(args.params_file.read_bytes()) if args.params_file else {}
    response = call(args.socket, args.token_file.read_text().strip(), args.verb,
                    seat_id=args.seat_id, generation=args.generation, **params)
    print(json.dumps(response, ensure_ascii=False))
    return int(not response["ok"])


if __name__ == "__main__":
    sys.exit(seat_main() if Path(sys.argv[0]).name == "lab" else main())
