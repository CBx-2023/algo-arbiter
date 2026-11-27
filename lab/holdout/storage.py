"""Local, owner-only storage for committed holdout secrets and deliberate retirements."""
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import hmac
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


# L0 layout (R21-M3). Salts and Runner state are disjoint subtrees of the 0700 L0 root:
#   <L0>/ledger/                     holdout control ledger (no salt)
#   <L0>/secrets/<study key>/salt    committed salt (0600) + binding, locks (0700 directories)
#   <L0>/runners/<study key>/        private Runner L0 (never an ancestor of any salt)
# Code that executes a solver must still use Holdout.runner(), which only accepts an
# isolated backend: an unisolated process of the operator UID can read any path.
SECRETS = "secrets"
RUNNERS = "runners"
LEGACY = ("holdout-secrets", "holdout-runners")


def check_layout(root):
    if any(os.path.lexists(Path(root) / name) for name in LEGACY):
        raise StorageError("pre-R21 holdout L0 layout; it is not migrated automatically")


def salt_path(root, study):
    return Path(root) / SECRETS / _study_key(study) / "salt"


def runner_root(root, study):
    return Path(root) / RUNNERS / _study_key(study)


def _study_directory(root, study):
    folder = salt_path(root, study).parent
    _owner_directory(folder.parent)
    _owner_directory(folder)
    return folder


def runner_directory(root, study):
    folder = runner_root(root, study)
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
    if len(set(raw)) < 8:
        # 32 random bytes have fewer than 8 distinct values with probability < 2^-120.
        raise StorageError("committed salt is degenerate")
    return raw


def _durable_write(path, data):
    """Atomically replace a 0600 file (tmp + fsync + rename + directory fsync)."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    _sync_dir(path.parent)


def _check_binding(folder, binding):
    """R21-S1: a salt opens only the preregistration intent it was first bound to."""
    path = folder / "binding"
    try:
        with _private_file(path, os.O_RDONLY) as fd:
            bound = os.read(fd, 128)
    except FileNotFoundError:
        # A salt that the operator provisioned by hand (or a pre-binding salt) is
        # bound to the first preregistration intent that adopts it.
        _durable_write(path, binding.encode("ascii"))
        return
    if not hmac.compare_digest(bound, binding.encode("ascii")):
        raise StorageError("committed salt is bound to a different preregistration; manual recovery required")


def read_salt(root, study, create=False, binding=None):
    """Return the committed salt; with create, draw it if absent. Retries reuse it.

    ``binding`` (the preregistration intent digest) is checked against, or recorded
    beside, the salt. An unpublished ``salt.preparing`` is never adopted (R21-S5).
    """
    if binding is not None and (not isinstance(binding, str) or not binding.isascii() or len(binding) > 128):
        raise StorageError("invalid salt binding")
    path = salt_path(root, study)
    try:
        _owner_directory(path.parent.parent, create=False)
        _owner_directory(path.parent, create=False)
        secret = _load_salt(path)
    except FileNotFoundError:
        if not create:
            raise StorageError("missing committed salt") from None
    else:
        if binding is not None:
            _check_binding(path.parent, binding)
        return secret

    directory = _study_directory(root, study)
    with _private_file(directory / "salt-init.lock", os.O_RDWR | os.O_CREAT) as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        try:
            secret = _load_salt(path)
        except FileNotFoundError:
            pass
        else:
            if binding is not None:
                _check_binding(directory, binding)
            return secret
        # No salt was ever published here, so no commitment to it exists: bind first,
        # then draw all 32 bytes afresh. A staged file from a killed draw is discarded,
        # whatever it contains (a power loss can leave a correctly sized, zeroed file).
        if binding is not None:
            _durable_write(directory / "binding", binding.encode("ascii"))
        pending = directory / "salt.preparing"
        pending.unlink(missing_ok=True)
        fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, secrets.token_bytes(32))
            os.fsync(fd)
        finally:
            os.close(fd)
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


def _stage_prefix(data):
    return ".retirement-" + sha256(data).hexdigest()[:16] + "-"


@contextmanager
def _directory_lock(directory):
    """Serialize exporters within one publication directory (flock on the directory itself)."""
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _discard_stale_stages(target, data):
    """Remove staging copies of exactly this release left by a killed exporter (R21-S6)."""
    for stale in target.parent.glob(_stage_prefix(data) + "*"):
        try:
            info = stale.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid():
            stale.unlink(missing_ok=True)
            _sync_dir(target.parent)


def _matches(target, data):
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    with os.fdopen(fd, "rb") as previous:
        info = os.fstat(fd)
        if not (stat.S_ISREG(info.st_mode) and info.st_size == len(data)
                and previous.read(len(data) + 1) == data):
            return False
        if info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) != 0o644:
            os.fchmod(fd, 0o644)  # an earlier exporter died between link and chmod
            os.fsync(fd)
        return True


def published(root, path, data):
    """True when the destination already holds exactly these bytes (a replay discloses nothing new)."""
    target = release_path(root, path)
    with _directory_lock(target.parent):
        _discard_stale_stages(target, data)
        return _matches(target, data)


def export_release(root, path, data):
    """Atomically publish approved bytes (0644); an existing different file is never replaced.

    The staging copy is 0600 and is unlinked before the destination becomes 0644, so no
    world-readable copy outside the destination exists at any point (R21-S6). Stale staging
    copies of the same release left by a killed exporter are removed first.
    """
    target = release_path(root, path)
    with _directory_lock(target.parent):
        _discard_stale_stages(target, data)
        if os.path.lexists(target):
            if not _matches(target, data):
                raise StorageError("destination already contains a different publication")
            return
        fd, name = tempfile.mkstemp(dir=target.parent, prefix=_stage_prefix(data))
        stage = Path(name)
        try:
            with os.fdopen(fd, "wb") as out:
                os.fchmod(out.fileno(), 0o600)
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
                os.link(stage, target)  # requires an absent destination
                stage.unlink()
                stage = None
                _sync_dir(target.parent)
                os.fchmod(out.fileno(), 0o644)  # the destination inode
                os.fsync(out.fileno())
        finally:
            if stage is not None:
                stage.unlink(missing_ok=True)
                _sync_dir(target.parent)
