#!/bin/sh
# Run as the seat, using explicit paths supplied by the operator.
set -eu
exec python3 - "$@" <<'PY'
import argparse
import errno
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
    if path.stat().st_uid != os.geteuid():
        raise OSError(errno.EINVAL, "workspace is not owned by the seat")
    payload = os.urandom(32)
    with tempfile.NamedTemporaryFile(dir=path, prefix=".seat-check-") as created:
        created.write(payload)
        created.flush()
        with open(created.name, "rb") as reader:
            if reader.read() != payload:
                raise OSError(errno.EIO, "workspace readback differs")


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
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
PY
