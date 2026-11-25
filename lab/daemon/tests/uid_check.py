"""Run the scheme (b) acceptance in the disposable Linux fixture from M1-10-prep.md."""
import argparse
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
    path.chmod(mode & 0o777)
    os.chown(path, user.pw_uid, user.pw_gid)
    if mode & stat.S_ISGID:
        as_user(user, [sys.executable, "-c", "import os,sys; os.chmod(sys.argv[1], int(sys.argv[2]))",
                       str(path), str(mode)])
    return path


@contextlib.contextmanager
def listening_process(user, argv, endpoint, *, env=None):
    proc = subprocess.Popen(argv, **identity(user), env=env)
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
        code = proc.wait(timeout=10)
        if code not in (0, -15):
            raise RuntimeError(f"{endpoint.name} process exited with {code}")


def verify_endpoint(path, owner, gid, mode):
    info = path.stat()
    assert (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (owner, gid, mode), path


def example(name):
    return json.loads((D3 / "examples" / (name + ".json")).read_bytes())


def prepare_probe(operator, admin, operator_secret, user, credential, work, private_home, pi_id):
    package = D3.parents[2] / "packages/scheduling"
    catalog = json.loads((package / "releases.lock.json").read_bytes())["releases"]["tiny-v1.1"]["catalog"]
    case = json.loads((package / catalog["path"]).read_bytes())["entries"][0]["instance"]["sha256"]
    coords = {"task_id": "Workspace-" + user.pw_name, "revision": 1, "attempt": 1}
    card = dict(example("task-card-example"), **coords, issued_by=pi_id, seat_id=credential["seat_id"],
                inputs=[{"kind": "dataset", "digest": catalog["sha256"]}],
                deadline_utc_ms=time.time_ns() // 1_000_000 + 180_000)
    card["budget"]["tokens"]["enforcement"] = "advisory"
    result = rpc(operator, admin, operator_secret, "card.issue", {"card": card})
    assert result["ok"], result.get("error")
    for seq, verb in enumerate(("task.ack", "task.start"), start=1):
        result = rpc(user, credential["endpoint"], credential["token"], verb,
                     dict(coords, request_key=verb, expected_seq=seq), credential)
        assert result["ok"], result.get("error")
    config = {**coords, "catalog": catalog["sha256"], "instance": case, "token": credential["token"],
              "seat_id": credential["seat_id"], "generation": credential["generation"],
              "file": "workspace_probe.py", "request_key": "read-workspace"}
    path = private_home / "workspace-probe.json"
    write = """
import os, sys
from pathlib import Path
workspace, config = map(Path, sys.argv[1:])
with os.fdopen(os.open(config, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
    f.write(sys.stdin.read())
(workspace / "workspace_probe.py").write_text("print('workspace snapshot probe')\\n")
"""
    as_user(user, [sys.executable, "-c", write, str(work), str(path)], umask=0o027,
            text=True, input=json.dumps(config))
    assert stat.S_IMODE((work / config["file"]).stat().st_mode) == 0o640
    return path, coords["task_id"]


def verify_probe_admission(operator, state, task_id, user, me):
    code = """
from pathlib import Path
import sys
from lab.ledger import Ledger
ledger = Ledger(Path(sys.argv[1]) / "l0")
delivery, = [r for r in ledger.records("task-deliveries") if r["task_id"] == sys.argv[2]]
job, = [r for r in ledger.records("dev-admissions") if r["task_id"] == sys.argv[2]]
assert job["bundle"] == delivery["artifact"]
print(job["dev_run_id"])
"""
    job = as_user(operator, [sys.executable, "-B", "-c", code, str(state), task_id],
                  capture_output=True, text=True).stdout.strip()
    params = {"task_id": task_id, "revision": 1, "attempt": 1, "dev_run_id": job}
    for _ in range(200):
        reply = rpc(user, me["endpoint"], me["token"], "dev.result", params, me)
        assert reply["ok"], reply.get("error")
        result = reply["result"]
        if result["status"] == "failed":
            assert result["verdict"] == "infra_failure", result
            break
        assert result["status"] in ("running", "queued"), result
        time.sleep(.05)
    else:
        raise RuntimeError("expected a terminal infrastructure result from the socket fixture")
    print("PASS identical admitted and frozen bundle; dev.result reports the intentional engine outage")


def main():
    if sys.platform != "linux" or os.geteuid() != 0:
        raise SystemExit("Run in the disposable Linux container described in M1-10-prep.md")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace-probe", action="store_true", help="exercise freeze and dev.run "
                        "with the full ops/seat Linux fixture")
    args = parser.parse_args()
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
        with connection:
            if connection.recv(4096):
                connection.sendall(b"HTTP/1.1 503 No solver engine in identity fixture\\r\\n"
                                   b"Content-Length: 0\\r\\nConnection: close\\r\\n\\r\\n")
"""
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="d3-uid-") as tmp:
        root = Path(tmp)
        root.chmod(0o711)
        home = owned_directory(root / "operator-home", operator, 0o750)
        state = owned_directory(root / "state", operator, 0o700)
        sockets = owned_directory(root / "sockets", operator, 0o711)
        if args.workspace_probe:
            private_homes = {u.pw_uid: Path(u.pw_dir) for u in seats}
            for u in seats:
                info = private_homes[u.pw_uid].stat()
                assert info.st_uid == u.pw_uid and stat.S_IMODE(info.st_mode) == 0o700
        work = {u.pw_uid: owned_directory(root / u.pw_name, u, 0o2750) for u in seats}
        docker = owned_directory(root / "engine", operator, 0o711) / "docker.sock"
        admin = sockets / "admin.sock"
        daemon_env = {**os.environ, "DOCKER_HOST": "unix://" + str(docker)}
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
            with listening_process(operator, daemon, admin, env=daemon_env):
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
            with listening_process(operator, daemon, admin, env=daemon_env):
                if args.workspace_probe:
                    pi = pwd.getpwnam("fixturepi")
                    pi_seat = dict(example("seat-pi-1"), seat_id=pi.pw_name, approval="Approval-PI",
                                   endpoint=str(sockets / (pi.pw_name + ".sock")))
                    result = rpc(operator, admin, secret, "seat.register", dict(
                        seat=pi_seat, owner_uid=pi.pw_uid, socket_gid=pi.pw_gid,
                        expires_utc_ms=time.time_ns() // 1_000_000 + 300_000))
                    assert result["ok"], result.get("error")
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
                    check_args = [*verify, str(foreign)]
                    if args.workspace_probe:
                        probe_path, task_id = prepare_probe(operator, admin, secret, user, me,
                                                            work[user.pw_uid], private_homes[user.pw_uid],
                                                            pi.pw_name)
                        check_args.extend(["--probe-config", str(probe_path)])
                    as_user(user, check_args, umask=0o027)
                    if args.workspace_probe:
                        verify_probe_admission(operator, state, task_id, user, me)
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
