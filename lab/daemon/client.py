"""One authenticated D3 request over a Unix stream socket."""
import argparse
import json
import socket
import sys
from pathlib import Path

MAX_FRAME = 1024 * 1024


def call(endpoint, token, verb, *, seat_id=None, generation=None, **params):
    request = {"verb": verb, "params": params, "token": token}
    if seat_id is not None:
        request.update(seat_id=seat_id, generation=generation)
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
    sys.exit(main())
