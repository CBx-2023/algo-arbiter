"""Run the scheme (b) acceptance in the disposable Linux fixture from M1-10-prep.md."""
import contextlib
import json
import os
from pathlib import Path
import pwd
import secrets
import stat
import subprocess
import sys
import tempfile
import time

from lab.daemon.policy import D3


def identity(user):
    return dict(user=user.pw_uid, group=user.pw_gid,
                extra_groups=os.getgrouplist(user.pw_name, user.pw_gid))


def as_user(user, args, **kwargs):
    return subprocess.run(args, **identity(user), check=True, **kwargs)


def rpc(user, endpoint, token, verb, params, seat=None):
    # Secrets cross the child stdin only, including the operator registration request.
    program = """
import json, sys
from lab.daemon.client import call
path, token, verb, params = json.load(sys.stdin)
try:
    print(json.dumps(call(path, token, verb, **params)))
except PermissionError:
    print(json.dumps({"os_denied": True}))
"""
    args = dict(params)
    if seat:
        args.update(seat_id=seat["seat_id"], generation=seat["generation"])
    req = json.dumps((str(endpoint), token, verb, args))
    result = as_user(user, [sys.executable, "-B", "-c", program], input=req,
                     text=True, capture_output=True)
    return json.loads(result.stdout)


def owned_directory(path, user, mode):
    path.mkdir(mode=mode)
    path.chmod(mode)
    os.chown(path, user.pw_uid, user.pw_gid)
    return path


@contextlib.contextmanager
def listening_process(user, argv, endpoint):
    proc = subprocess.Popen(argv, **identity(user))
    try:
        for _ in range(300):
            if proc.poll() is not None:
                raise RuntimeError(f"{endpoint.name} process exited with {proc.returncode}")
            if endpoint.is_socket():
                break
            time.sleep(.025)
        else:
            raise RuntimeError(f"listener missing at {endpoint}")
        status = Path(f"/proc/{proc.pid}/status").read_text().splitlines()
        uid = next(line.split()[2] for line in status if line.startswith("Uid:"))
        capabilities = next(line.split()[1] for line in status if line.startswith("CapEff:"))
        assert int(uid) == user.pw_uid and int(capabilities, 16) == 0
        yield proc
    finally:
        if proc.poll() is None:
            as_user(user, [sys.executable, "-c", "import os,signal,sys; os.kill(int(sys.argv[1]), signal.SIGTERM)",
                           str(proc.pid)])
        proc.wait(timeout=10)


def verify_endpoint(path, owner, gid, mode):
    info = path.stat()
    assert (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (owner, gid, mode), path


def main():
    if sys.platform != "linux" or os.geteuid() != 0:
        raise SystemExit("Run in the disposable Linux container described in M1-10-prep.md")
    operator = pwd.getpwnam("fixtureop")
    seats = [pwd.getpwnam(name) for name in ("fixturea", "fixtureb")]
    if operator.pw_uid == 0 or len({u.pw_gid for u in [operator, *seats]}) != 3:
        raise RuntimeError("expected three distinct, non-root fixture identities with private primary groups")

    # Docker socket surrogate: real AF_UNIX listener with owner-write mode 0755.
    # No daemon API is exposed. The operator checks liveness before seat tests.
    substitute = """
import os, socket, sys
with socket.socket(socket.AF_UNIX) as listener:
    listener.bind(sys.argv[1])
    os.chmod(sys.argv[1], 0o755)
    listener.listen()
    while True:
        connection, _ = listener.accept()
        connection.close()
"""
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="d3-uid-") as tmp:
        root = Path(tmp)
        root.chmod(0o711)
        home = owned_directory(root / "operator-home", operator, 0o750)
        state = owned_directory(root / "state", operator, 0o700)
        sockets = owned_directory(root / "sockets", operator, 0o711)
        work = {u.pw_uid: owned_directory(root / u.pw_name, u, 0o700) for u in seats}
        docker = owned_directory(root / "engine", operator, 0o711) / "docker.sock"
        admin = sockets / "admin.sock"
        secret = secrets.token_urlsafe(32)
        secret_file = home / "operator.token"
        secret_file.touch(mode=0o600)
        secret_file.write_text(secret)
        os.chown(secret_file, operator.pw_uid, operator.pw_gid)
        daemon = [sys.executable, "-B", "-m", "lab.daemon.server", "--state", str(state),
                  "--sockets", str(sockets), "--admin-token-file", str(secret_file)]
        template = json.loads((D3 / "examples/seat-algorithm-host-restricted.json").read_bytes())
        creds = {}
        with listening_process(operator, [sys.executable, "-B", "-c", substitute, str(docker)], docker):
            as_user(operator, [sys.executable, "-c",
                                "import socket,sys; socket.socket(socket.AF_UNIX).connect(sys.argv[1])",
                                str(docker)])
            with listening_process(operator, daemon, admin):
                verify_endpoint(admin, operator.pw_uid, operator.pw_gid, 0o600)
                for user in seats:
                    sid = user.pw_name
                    endpoint = sockets / (sid + ".sock")
                    seat = dict(template, seat_id=sid, os_user=sid, endpoint=str(endpoint),
                                workspace=str(work[user.pw_uid]), approval="Approval-" + sid)
                    reply = rpc(operator, admin, secret, "seat.register",
                                dict(seat=seat, socket_gid=user.pw_gid,
                                     expires_utc_ms=time.time_ns() // 1_000_000 + 300_000))
                    assert reply.get("ok"), reply.get("error")
                    creds[sid] = reply["result"]
                    verify_endpoint(endpoint, operator.pw_uid, user.pw_gid, 0o660)

            # Restart from the actual ledger, then inspect the recreated endpoints.
            with listening_process(operator, daemon, admin):
                for user, other in (seats, seats[::-1]):
                    me, them = creds[user.pw_name], creds[other.pw_name]
                    own, foreign = Path(me["endpoint"]), Path(them["endpoint"])
                    verify_endpoint(own, operator.pw_uid, user.pw_gid, 0o660)
                    assert rpc(user, own, me["token"], "task.list", {}, me) == {
                        "ok": True, "result": {"tasks": []}}
                    assert rpc(user, foreign, them["token"], "task.list", {}, them) == {"os_denied": True}
                    assert rpc(user, own, them["token"], "task.list", {}, me)["error"] == "unauthorized"
                    # The operator can connect at the filesystem level. Presenting the
                    # exact right credential still fails the mandatory peer UID check.
                    assert rpc(operator, own, me["token"], "task.list", {}, me)["error"] == "unauthorized"
                    print(f"seat {user.pw_uid}: endpoint {operator.pw_uid}:{user.pw_gid} 0660; "
                          "task.list allowed, foreign endpoint denied, foreign token and wrong peer UID denied",
                          flush=True)
                    verifier = D3.parents[2] / "ops/seat/verify_seat_isolation.sh"
                    verify = [str(verifier), "--seat-user", user.pw_name, "--main-home", str(home),
                              "--l0", str(state / "l0"), "--docker-socket", str(docker),
                              "--own-socket", str(own), "--workspace", str(work[user.pw_uid]),
                              "--other-socket"]
                    as_user(user, [*verify, str(foreign)])
                    if user == seats[0]:
                        missing = subprocess.run([*verify, str(sockets / "missing.sock")], **identity(user),
                                                 capture_output=True, text=True)
                        expected = "FAIL other seat: socket connection denied (ENOENT)"
                        assert missing.returncode == 1 and expected in missing.stdout, missing.stdout
                        print(f"verifier missing-listener control: exit {missing.returncode}, {expected}", flush=True)
    print("PASS: 2 Linux seat UIDs, non-root daemon with no effective capabilities; "
          "both isolation scripts passed; Docker socket was a live permission fixture.")


if __name__ == "__main__":
    main()
