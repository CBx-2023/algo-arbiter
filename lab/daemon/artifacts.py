"""Seal data from an approved seat workspace into the Runner's immutable bundle format."""
import base64
from contextlib import contextmanager, ExitStack
import hashlib
import os
from pathlib import PurePosixPath
import stat
import sys

from lab.ledger import IntegrityError
from .policy import ServiceError, digest


# Bound the host work for one submission and the size of the auditor's reply.
MAX_BYTES = 8 * 1024 * 1024
MAX_ENTRIES = 2048
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
# Opening a named child requires traversal only. Linux O_PATH and Darwin
# O_SEARCH both support openat without reading or listing private ancestors.
TRAVERSE = getattr(os, "O_SEARCH", getattr(os, "O_PATH", os.O_RDONLY)) | os.O_DIRECTORY | os.O_NOFOLLOW


@contextmanager
def opened(path, flags, parent=None):
    fd = os.open(path, flags, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def host_path(value):
    """Accept the system /tmp and /var aliases on macOS; never resolve seat-defined links."""
    path = PurePosixPath(value)
    if not path.is_absolute() or ".." in path.parts or path.root != "/":
        raise ServiceError("invalid_path", "the workspace must be an absolute host path")
    if sys.platform == "darwin" and path.parts[1:2] in (("tmp",), ("var",)):
        return PurePosixPath("/private", *path.parts[1:])
    return path


def location(seat, requested):
    from lab.runner.core import _path

    workspace = host_path(seat["workspace"])
    if not isinstance(requested, str) or not requested or "\0" in requested:
        raise ServiceError("invalid_path", "expected a workspace path")
    if workspace == PurePosixPath("/"):
        raise ServiceError("invalid_path", "a seat workspace must be a dedicated directory")
    path = PurePosixPath(requested)
    if path.is_absolute():
        try:
            path = host_path(requested).relative_to(workspace)
        except ValueError:
            raise ServiceError("denied", "path is outside the registered workspace") from None
    if path.parts:
        _path(str(path))
    return workspace, path


def stamp(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def verify_owner(info, owner_uid, device):
    if info.st_uid != owner_uid or info.st_dev != device:
        raise ServiceError("denied", "workspace entry has a different owner or filesystem")


def changed():
    return ServiceError("workspace_changed", "workspace changed during snapshot; retry")


def walk(workspace, selected, owner_uid, contents):
    """With contents={}, collect bytes. With None, verify names and metadata only."""
    from lab.runner.core import _path

    stamps = {}
    total = 0
    entries = 0

    def inspect(parent, name, relative):
        nonlocal entries, total
        entries += 1
        if entries > MAX_ENTRIES:
            raise ServiceError("bundle_limit", "workspace contains too many entries")
        if relative.parts:
            _path(str(relative))
            str(relative).encode("utf-8")  # CAS manifests use UTF-8 JSON names.
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        verify_owner(info, owner_uid, device)
        stamps[str(relative)] = stamp(info)
        if stat.S_ISDIR(info.st_mode):
            with opened(name, DIRECTORY, parent) as folder:
                if stamp(os.fstat(folder)) != stamp(info):
                    raise changed()
                with os.scandir(folder) as listing:
                    for item in listing:
                        if item.name.startswith(".") or item.name == "__pycache__":
                            entries += 1
                            if entries > MAX_ENTRIES:
                                raise ServiceError("bundle_limit", "workspace contains too many entries")
                            continue
                        inspect(folder, item.name, relative / item.name)
                if stamp(os.fstat(folder)) != stamp(info):
                    raise changed()
        elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            total += info.st_size
            if total > MAX_BYTES:
                raise ServiceError("bundle_limit", "workspace bundle exceeds byte limit")
            if contents is not None:
                with opened(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, parent) as fd:
                    if stamp(os.fstat(fd)) != stamp(info):
                        raise changed()
                    with os.fdopen(fd, "rb", closefd=False) as stream:
                        raw = stream.read(info.st_size + 1)
                    if len(raw) != info.st_size or stamp(os.fstat(fd)) != stamp(info):
                        raise changed()
                    contents[str(relative)] = raw
        else:
            raise ServiceError("denied", "workspace bundle requires ordinary directories and single-link files")

    with ExitStack() as stack:
        fd = stack.enter_context(opened("/", TRAVERSE))
        for part in workspace.parts[1:]:
            fd = stack.enter_context(opened(part, TRAVERSE, fd))
        root = os.fstat(fd)
        device = root.st_dev
        verify_owner(root, owner_uid, device)
        for part in selected.parts[:-1]:
            fd = stack.enter_context(opened(part, TRAVERSE, fd))
            verify_owner(os.fstat(fd), owner_uid, device)
        name = selected.name if selected.parts else "."
        selected_info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        # A directory becomes the bundle root; a selected file keeps its basename.
        relative = PurePosixPath() if stat.S_ISDIR(selected_info.st_mode) else PurePosixPath(name)
        inspect(fd, name, relative)
    return stamps


def snapshot(ledger, seat, path=".", *, owner_uid):
    """Return the CAS digest of a deterministic lab/runner-bundle@1 manifest."""
    # Seat-only deployments may run before the Runner/spec mount is provisioned.
    from lab.runner.intake import frozen

    contents = {}
    try:
        workspace, selected = location(seat, path)
        stamps = walk(workspace, selected, owner_uid, contents)
        if not contents:
            raise ServiceError("invalid_path", "workspace selection contains no files")
        # A second walk also reopens the full registered path, catches renamed
        # parents and checks files read early before publishing any captured bytes.
        if stamps != walk(workspace, selected, owner_uid, None):
            raise changed()
    except ServiceError:
        raise
    except PermissionError as exc:
        raise ServiceError("workspace_unreadable", "the daemon needs workspace traversal and file read "
                           "access through the dedicated seat group") from exc
    except (OSError, ValueError, UnicodeError) as exc:
        raise ServiceError("invalid_path", "cannot snapshot the registered workspace selection") from exc
    files = {name: ledger.put(raw) for name, raw in contents.items()}
    manifest = {"schema": "lab/runner-bundle@1", "files": files}
    return ledger.put(frozen.jcs(manifest))


def report_payload(content):
    if not isinstance(content, str) or not content.strip():
        raise ServiceError("invalid_request", "report content must be nonempty text")
    raw = content.encode("utf-8")
    content_digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    artifact = {"schema": "lab/report@1", "content": content, "content_digest": content_digest}
    checks = {"kind": "report", "content_digest": content_digest, "size_bytes": len(raw)}
    return {"artifact": artifact, "checks": checks}


def _frozen_files(record, artifact):
    # M1-9a operator-supplied fixture receipts may contain arbitrary JSON.
    if (record["kind"] != "freeze_receipt" or not isinstance(artifact, dict)
            or artifact.get("schema") != "lab/runner-bundle@1"):
        return None
    if digest(artifact) != record["artifact"]:
        raise IntegrityError("freeze receipt does not match its bundle")
    files = artifact.get("files")
    if not isinstance(files, dict):
        raise IntegrityError("freeze receipt has no file map")
    return files


def verify_artifact(ledger, record, artifact):
    """Follow a frozen manifest's CAS references before certifying a delivery."""
    files = _frozen_files(record, artifact)
    if files is not None:
        for file_digest in files.values():
            ledger.get(file_digest)


def read_artifact(ledger, record, artifact):
    """Expand only the file map of the delivery authorized by deliverable.read."""
    files = _frozen_files(record, artifact)
    if files is None:
        return {}
    return {"artifact_files": {name: base64.b64encode(ledger.get(file_digest)).decode("ascii")
                               for name, file_digest in files.items()}}
