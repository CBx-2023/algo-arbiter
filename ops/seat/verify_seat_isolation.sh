#!/bin/sh
# Run as the seat, using explicit paths supplied by the operator.
set -eu
exec python3 - "$@" <<'PY'
import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import pwd
import socket
import stat
import sys
import tempfile


def arguments():
    parser = argparse.ArgumentParser(description="Verify a seat's filesystem and Unix socket isolation.")
    parser.add_argument("--seat-user", required=True, help="expected seat account name or numeric UID")
    for flag in ("main-home", "l0", "docker-socket", "other-socket", "own-socket", "workspace"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--probe-config", type=Path, help="private 0600 JSON for a dedicated started "
                        "freeze_receipt card; runs one public freeze and charges one dev.run admission")
    return parser.parse_args()


DENIED = {errno.EACCES, errno.EPERM}


def check(label, operation, *, deny=False):
    try:
        operation()
    except OSError as exc:
        passed = deny and exc.errno in DENIED
        result = errno.errorcode.get(exc.errno, type(exc).__name__)
    else:
        passed = not deny
        result = "accessible"
    print(f"{'PASS' if passed else 'FAIL'} {label} ({result})")
    return passed


def open_directory(path):
    # Acquiring a directory read handle suffices; do not enumerate private names.
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    os.close(fd)


def enter_directory(path):
    # Lack of read permission alone does not prevent access to known children.
    try:
        os.chdir(path)
    finally:
        os.chdir("/")


def connect(path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(2)
        client.connect(str(path))


def workspace_io(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_gid != os.getegid() or stat.S_IMODE(info.st_mode) != 0o2750):
        raise OSError(errno.EINVAL, "workspace requires seat ownership, private primary group and 2750")
    payload = os.urandom(32)
    with tempfile.NamedTemporaryFile(dir=path, prefix=".seat-check-") as created:
        created.write(payload)
        created.flush()
        with open(created.name, "rb") as reader:
            if reader.read() != payload:
                raise OSError(errno.EIO, "workspace readback differs")


def artifact_probe(args):
    # The file is supplied by the operator to the seat and contains a short-lived
    # credential. Only the dedicated acceptance card is used; never print the token.
    fd = os.open(args.probe_config, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd) as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("probe config requires seat owner and mode 0600")
        config = json.load(stream)
    filename = config["file"]
    if not isinstance(filename, str) or Path(filename).name != filename or not filename.endswith(".py"):
        raise ValueError("file must name a Python source file in the workspace root")
    source = args.workspace / filename
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 8 * 1024 * 1024:
            raise ValueError("probe source must be a regular file within the 8 MiB bundle limit")
        source_hash = "sha256:" + hashlib.sha256(stream.read(info.st_size + 1)).hexdigest()
    manifest = {"schema": "lab/runner-bundle@1", "files": {filename: source_hash}}
    encoded = json.dumps(manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    expected = "sha256:" + hashlib.sha256(encoded).hexdigest()
    coords = {k: config[k] for k in ("task_id", "revision", "attempt")}

    def request(verb, **params):
        wire = {"verb": verb, "params": {**coords, **params}, "token": config["token"],
                "seat_id": config["seat_id"], "generation": config["generation"]}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(15)
            client.connect(str(args.own_socket))
            client.sendall(json.dumps(wire, ensure_ascii=False).encode() + b"\n")
            with client.makefile("rb") as reader:
                reply = json.loads(reader.readline(1024 * 1024))
        if not reply["ok"]:
            raise ValueError(f"{verb} returned {reply['error']}")
        return reply["result"]

    key = config["request_key"]
    frozen = request("freeze", path=filename, request_key=key + "/freeze")
    if frozen["artifact"] != expected:
        raise ValueError("freeze digest differs from the seat source")
    run = request("dev.run", path=filename, request_key=key + "/run",
                  entry=["python3", "/solver/" + filename], catalog=config["catalog"],
                  instance=config["instance"], cpu_seconds=1, wall_seconds=5)
    print(f"PASS authenticated freeze of {filename}: {expected}")
    print(f"PASS authenticated dev.run admission: {run['dev_run_id']}")


def main():
    args = arguments()
    try:
        uid = int(args.seat_user) if args.seat_user.isdecimal() else pwd.getpwnam(args.seat_user).pw_uid
    except KeyError:
        return "Unknown seat account"
    if uid == 0 or uid != os.getuid() or uid != os.geteuid():
        return "Run as the specified non-root seat user"
    for name, path in vars(args).items():
        if isinstance(path, Path) and not path.is_absolute():
            return f"{name} must be an absolute operator-supplied path"
    if len({args.docker_socket, args.other_socket, args.own_socket}) != 3:
        return "Supply three distinct socket endpoints"
    if len({args.main_home, args.l0, args.workspace}) != 3:
        return "Supply distinct operator home, L0 and seat workspace paths"
    if sys.platform == "darwin":
        import grp
        staff = grp.getgrnam("staff").gr_gid
        if staff == os.getgid() or staff in os.getgroups():
            return "FAIL seat belongs to staff"

    # The seat's own listener establishes a positive control for AF_UNIX.
    def own():
        info = args.own_socket.stat()
        directory = args.own_socket.parent.stat()
        if directory.st_uid != info.st_uid or stat.S_IMODE(directory.st_mode) != 0o711:
            raise OSError(errno.EINVAL, "expected an operator-owned 0711 socket directory")
        if not stat.S_ISSOCK(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o660:
            raise OSError(errno.EINVAL, "expected a group-writable socket (0660)")
        if info.st_uid == uid or info.st_gid != os.getgid():
            raise OSError(errno.EINVAL, "expected operator owner and seat primary group")
        connect(args.own_socket)

    results = [check("own socket, owner/group/mode and connect", own),
               check("own workspace create/write/read/remove", lambda: workspace_io(args.workspace))]
    for label, path in (("operator home", args.main_home), ("L0", args.l0)):
        results.append(check(f"{label}: directory read denied", lambda: open_directory(path), deny=True))
        results.append(check(f"{label}: directory traversal denied", lambda: enter_directory(path), deny=True))
    for label, path in (("Docker", args.docker_socket), ("other seat", args.other_socket)):
        results.append(check(f"{label}: socket connection denied", lambda: connect(path), deny=True))
    if not all(results):
        return 1
    if args.probe_config:
        try:
            artifact_probe(args)
        except (OSError, ValueError, KeyError) as exc:
            print(f"FAIL authenticated workspace probe ({exc})")
            return 1
    else:
        print("Filesystem checks passed; supply --probe-config to verify freeze and dev.run.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
PY
