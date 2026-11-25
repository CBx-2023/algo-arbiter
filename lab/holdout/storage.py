"""Local, owner-only storage for committed holdout secrets and deliberate retirements."""
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile

from lab.ledger.store import _sync_dir


class StorageError(ValueError):
    """A storage precondition failed. Error messages contain no secret bytes."""


def _local_path(value):
    path = Path(value).expanduser().absolute()
    # Accept the platform-provided /tmp and /var spellings on Darwin.
    if sys.platform == "darwin" and path.parts[1:2] in (("tmp",), ("var",)):
        path = Path("/private", *path.parts[1:])
    if path.is_symlink() or any(p.is_symlink() for p in path.parents):
        raise StorageError("holdout path must not use symbolic links")
    path = path.resolve()
    for p in (path, *path.parents):
        name = p.name.casefold()
        if (name == ".git" or os.path.lexists(p / ".git")
                or ((p / "HEAD").is_file() and (p / "objects").is_dir() and (p / "refs").is_dir())):
            raise StorageError("holdout path must be outside git")
        cloud_prefixes = ("dropbox", "onedrive", "googledrive", "google drive", "icloud drive")
        if (name.startswith(cloud_prefixes) or name in {"cloudstorage", "mobile documents",
                                                        "iclouddrive", "synologydrive", "nextcloud"}
                or (p / ".dropbox").exists() or (p / ".stfolder").exists()):
            raise StorageError("holdout path must be outside synchronized storage")
    # The service reopens its L0 by pathname. Ancestors must not permit another
    # user to rename the owned directory out from underneath it (/tmp is sticky).
    for parent in path.parents:
        if parent.exists():
            info = parent.stat()
            if info.st_uid not in (0, os.geteuid()) or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX):
                raise StorageError("holdout location has an untrusted parent directory")
    return path


def _owner_directory(path, *, create=True):
    if create:
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
        else:
            _sync_dir(path.parent)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise StorageError("holdout directory must be a real operator-owned 0700 directory")


def private_root(path):
    """Create a fresh private L0, or verify an existing one without broadening its access."""
    root = _local_path(path)
    if root == Path(root.anchor) or root == Path.home().resolve():
        raise StorageError("choose a dedicated L0 directory")
    # Create missing intermediate directories privately too.
    missing = []
    parent = root.parent
    while not parent.exists():
        missing.append(parent)
        parent = parent.parent
    for directory in reversed(missing):
        _owner_directory(directory)
    _owner_directory(root)
    return root


def _study_key(study):
    if not isinstance(study, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,63}", study, re.ASCII):
        raise StorageError("invalid study ID")
    return sha256(study.encode("ascii")).hexdigest()


def salt_path(root, study):
    return Path(root) / "holdout-secrets" / _study_key(study) / "salt"


def _study_directory(root, study):
    folder = salt_path(root, study).parent
    _owner_directory(folder.parent)
    _owner_directory(folder)
    return folder


@contextmanager
def _private_file(path, flags):
    # NONBLOCK allows a malformed FIFO to be rejected by fstat.
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise StorageError("invalid private file ownership, mode or link count")
        yield fd
    finally:
        os.close(fd)


@contextmanager
def study_lock(root, study):
    """Serialize a study's ledger and registration work; process death releases flock."""
    directory = _study_directory(root, study)
    with _private_file(directory / "study.lock", os.O_RDWR | os.O_CREAT) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield


def _load_salt(path):
    with _private_file(path, os.O_RDONLY) as fd:
        raw = os.read(fd, 33)
    if len(raw) != 32:
        raise StorageError("invalid committed salt file length")
    return raw


def read_salt(root, study, create=False):
    """A complete salt is published before its commitment; retries reuse it."""
    path = salt_path(root, study)
    try:
        _owner_directory(path.parent.parent, create=False)
        _owner_directory(path.parent, create=False)
        return _load_salt(path)
    except FileNotFoundError:
        if not create:
            raise StorageError("missing committed salt") from None

    directory = _study_directory(root, study)
    with _private_file(directory / "salt-init.lock", os.O_RDWR | os.O_CREAT) as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        try:
            return _load_salt(path)
        except FileNotFoundError:
            pass
        pending = directory / "salt.preparing"
        with _private_file(pending, os.O_RDWR | os.O_CREAT) as fd:
            # A crash before publication can leave a prefix. Keep it and complete
            # the draw. A crash after publication always finds the same full salt.
            prefix = os.read(fd, 33)
            if len(prefix) > 32:
                raise StorageError("invalid staged salt length")
            tail = secrets.token_bytes(32 - len(prefix))
            with os.fdopen(os.dup(fd), "r+b") as stream:
                stream.write(tail)
                stream.flush()
                os.fsync(stream.fileno())
        os.replace(pending, path)
        _sync_dir(directory)
        return _load_salt(path)


def release_path(root, path):
    target = _local_path(path)
    if target == root or target.is_relative_to(root):
        raise StorageError("publish retirement to a distinct location outside private L0")
    if not target.parent.is_dir():
        raise StorageError("publication directory does not exist")
    return target


def export_release(root, path, data):
    """Atomically publish approved bytes (0644); an existing different file is never replaced."""
    target = release_path(root, path)
    stage = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".retirement-", delete=False) as out:
            stage = Path(out.name)
            out.write(data)
            out.flush()
            os.fchmod(out.fileno(), 0o644)
            os.fsync(out.fileno())
        try:
            # link() requires an absent destination, including across concurrent exporters.
            os.link(stage, target)
        except FileExistsError:
            fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as previous:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_size != len(data)
                        or previous.read(len(data) + 1) != data):
                    raise StorageError("destination already contains a different publication")
    finally:
        if stage is not None:
            stage.unlink(missing_ok=True)
            _sync_dir(target.parent)
