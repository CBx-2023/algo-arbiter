"""Operator-only, non-billable check of the provider's publicly named model IDs."""
import argparse
import http.client
import json
import os
from pathlib import Path
import re
import ssl
import stat
import sys


def model_ids(key_path):
    fd = os.open(key_path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as secret:
        info = os.fstat(secret.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("expected a private key file owned by the gateway account")
        key = secret.read(1025).strip()
    if not (1 <= len(key) <= 1024 and all(32 < b < 127 for b in key)):
        raise ValueError("invalid credential file")
    conn = http.client.HTTPSConnection("api.deepseek.com", timeout=25, context=ssl.create_default_context())
    try:
        conn.request("GET", "/models", headers={"Authorization": "Bearer " + key.decode("ascii")})
        reply = conn.getresponse()
        if reply.status != 200:
            raise ValueError(f"model discovery returned HTTP {reply.status}")
        raw = reply.read(65537)
        if len(raw) > 65536:
            raise ValueError("oversized discovery result")
        data = json.loads(raw)["data"]
        ids = sorted(set(r["id"] for r in data))
        if not all(isinstance(i, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,96}", i) and key not in i.encode()
                   for i in ids):
            raise ValueError("unexpected model identifier")
        return ids
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key-file", type=Path, required=True)
    args = parser.parse_args()
    try:
        ids = model_ids(args.key_file)
    except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError) as exc:
        # Response bodies, transport details and credentials stay off stdout/stderr.
        print("Model discovery failed:", type(exc).__name__, file=sys.stderr)
        return 1
    print(json.dumps({"model_ids": ids}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
