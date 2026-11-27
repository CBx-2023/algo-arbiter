"""Trusted credential scan for the pi seat (runs in a networkless helper container, never in the seat).

The helper mounts the seat's two credentials read-only (/tokens/seat.token, /issuer/gateway.token) and,
with --work, the seat workspace read-only at /work. It reads {"blobs": {name: base64}, "redact": bool}
on stdin and prints only counts (and, with redact, the blobs with every credential replaced by a
marker), so no credential value leaves the helper:

  {"hits": {name: {"gateway": n, "seat": n}}, "redacted": {name: base64}, "work": {"files": n, "hits": {...}}}
"""
import base64
import json
import os
from pathlib import Path
import stat
import sys

TOKENS = {"gateway": Path("/issuer/gateway.token"), "seat": Path("/tokens/seat.token")}
MARK = {"gateway": b"[redacted:gateway-token]", "seat": b"[redacted:seat-token]"}


def secrets():
    out = {}
    for name, path in TOKENS.items():
        value = path.read_bytes().strip()
        if len(value) < 16:
            raise ValueError("unexpected credential file")
        out[name] = value
    return out


def count(raw, values):
    return {name: raw.count(value) for name, value in values.items()}


def walk(root, values):
    hits, files = {}, 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in filenames:
            path = Path(dirpath) / name
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                continue
            files += 1
            found = count(path.read_bytes(), values)
            if any(found.values()):
                hits[str(path.relative_to(root))] = found
    return {"files": files, "hits": hits}


def main():
    values = secrets()
    spec = json.loads(sys.stdin.buffer.read() or b"{}")
    out = {"hits": {}, "redacted": {}}
    for name, encoded in (spec.get("blobs") or {}).items():
        raw = base64.b64decode(encoded, validate=True)
        out["hits"][name] = count(raw, values)
        if spec.get("redact"):
            for key, value in values.items():
                raw = raw.replace(value, MARK[key])
            out["redacted"][name] = base64.b64encode(raw).decode("ascii")
    if "--work" in sys.argv[1:]:
        out["work"] = walk(Path("/work"), values)
    print(json.dumps(out))


if __name__ == "__main__":
    main()
