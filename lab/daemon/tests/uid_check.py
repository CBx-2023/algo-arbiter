"""Explicit Linux container check of production socket ownership with two client UIDs."""
import contextlib
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import tempfile
import time

from lab.daemon.client import call
from lab.daemon.policy import D3


def as_seat(uid, endpoint, credential):
    # Token travels through the child's stdin, not its command line or environment.
    code = """
import json, sys
from lab.daemon.client import call
endpoint, token, seat, generation = json.load(sys.stdin)
try:
    print(json.dumps(call(endpoint, token, "task.list", seat_id=seat, generation=generation)))
except PermissionError:
    print(json.dumps({"os_denied": True}))
"""
    request = [str(endpoint), credential["token"], credential["seat_id"], credential["generation"]]
    result = subprocess.run([sys.executable, "-B", "-c", code], user=uid, group=uid, extra_groups=(),
                            input=json.dumps(request), text=True, capture_output=True, check=True)
    return json.loads(result.stdout)


def main():
    if sys.platform != "linux" or os.geteuid() != 0:
        raise SystemExit("Run in the disposable container described in M1-9a.md")
    with tempfile.TemporaryDirectory(prefix="d3-uid-") as tmp, contextlib.ExitStack() as cleanup:
        root = Path(tmp)
        root.chmod(0o711)
        sockets = root / "sockets"
        admin = sockets / "admin.sock"
        token = secrets.token_urlsafe(32)
        secret_file = root / "operator"
        secret_file.touch(mode=0o600)
        secret_file.write_text(token)
        proc = subprocess.Popen([sys.executable, "-B", "-m", "lab.daemon.server", "--state",
                                 str(root / "state"), "--sockets", str(sockets),
                                 "--admin-token-file", str(secret_file)])
        cleanup.callback(proc.wait, timeout=10)
        cleanup.callback(proc.terminate)
        for _ in range(200):
            if proc.poll() is not None:
                raise RuntimeError("daemon exited before listening")
            if admin.exists():
                break
            time.sleep(.025)
        template = json.loads((D3 / "examples/seat-auditor-1.json").read_bytes())
        credentials = {}
        for uid in (10001, 10002):
            seat = f"aud-{uid}"
            endpoint = sockets / f"{seat}.sock"
            record = dict(template, seat_id=seat, endpoint=str(endpoint), approval=f"Approval-{uid}")
            answer = call(admin, token, "seat.register", seat=record, owner_uid=uid,
                          expires_utc_ms=time.time_ns() // 1_000_000 + 60_000)
            assert answer["ok"], answer.get("error")
            credentials[uid] = answer["result"]
            info = endpoint.stat()
            assert (info.st_uid, stat.S_IMODE(info.st_mode)) == (uid, 0o600)
        for uid, other in [(10001, 10002), (10002, 10001)]:
            me, them = credentials[uid], credentials[other]
            assert as_seat(uid, me["endpoint"], me) == {"ok": True, "result": {"tasks": []}}
            assert as_seat(uid, them["endpoint"], them) == {"os_denied": True}
            assert as_seat(uid, me["endpoint"], them)["error"] == "unauthorized"
        print("2 own endpoints allowed; 2 foreign endpoints denied by OS; 2 foreign credentials denied by daemon")


if __name__ == "__main__":
    main()
