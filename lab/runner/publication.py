"""POSIX candidate intake for the trusted local development backend.

A broker installs the native rename observer *before* solver launch. Filesystem
polls consume its durable index instead of guessing publication from a stable size.
After a supported observer reports loss of events, the attempt must fail closed.
"""
from __future__ import annotations

from contextlib import ExitStack
import ctypes as C
import json
import os
from pathlib import Path
import re
import queue
import stat
import struct
import sys
import tempfile
import time


_NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}\.json", re.ASCII)
_INDEX = ".local-publications.json"


def _valid(rel):
    parent, _, name = rel.rpartition("/")
    return rel == "solution.json" or (parent == "candidates" and _NAME.fullmatch(name) is not None)


def _stamp(s):
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def _parent(stack, attempt_dir, relative):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(attempt_dir, flags)
    stack.callback(os.close, fd)
    for part in ("output", *relative.split("/")[:-1]):
        fd = os.open(part, flags, dir_fd=fd)
        stack.callback(os.close, fd)
    return fd


def _stat(attempt_dir, rel):
    with ExitStack() as stack:
        fd = _parent(stack, attempt_dir, rel)
        return os.stat(rel.rsplit("/", 1)[-1], dir_fd=fd, follow_symlinks=False)


def capture(attempt_dir: Path, relative: str, max_bytes: int):
    """Return data, stated size, bytes read, complete. No partial bytes are publishable.

    An oversized regular file has complete=True, a known size, and no payload.
    Name eligibility is established by Backend.snapshot; on the local backend
    this function additionally requires the observed inode/metadata to match.
    """
    if not _valid(relative) or max_bytes < 0:
        raise ValueError("invalid candidate path or size limit")
    nread = 0
    try:
        index = Path(attempt_dir) / _INDEX
        local = (Path(attempt_dir) / ".local").is_dir() or index.is_file()
        approved = json.loads(index.read_bytes()).get(relative) if local else None
        with ExitStack() as stack:
            directory = _parent(stack, attempt_dir, relative)
            name = relative.rsplit("/", 1)[-1]
            listed = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if not stat.S_ISREG(listed.st_mode) or listed.st_nlink != 1:
                return None, None, nread, False
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            stack.callback(os.close, fd)
            s = os.fstat(fd)
            identity = _stamp(s)
            if identity != _stamp(listed) or (local and approved != identity):
                return None, None, nread, False
            data = None
            if s.st_size <= max_bytes:
                parts = []
                while nread < s.st_size:
                    chunk = os.read(fd, min(128 * 1024, s.st_size - nread))
                    if not chunk:
                        return None, None, nread, False
                    parts.append(chunk)
                    nread += len(chunk)
                data = b"".join(parts)
            if _stamp(os.fstat(fd)) != identity or _stamp(_stat(attempt_dir, relative)) != identity:
                return None, None, nread, False
            return data, s.st_size, nread, True
    except (OSError, ValueError):
        return None, None, nread, False


def directory_rejections(attempt_dir: Path) -> list[str]:
    """Classify a replaced output/candidates directory without resolving its target."""
    with ExitStack() as stack:
        try:
            output = _parent(stack, attempt_dir, "solution.json")
        except FileNotFoundError:
            return []
        except OSError:
            return ["."]
        try:
            item = os.stat("candidates", dir_fd=output, follow_symlinks=False)
        except FileNotFoundError:
            return []
        return [] if stat.S_ISDIR(item.st_mode) else ["candidates"]


def ignored_entries(attempt_dir: Path, mode: str, approved_names) -> list[dict]:
    """Classify final names at a frozen frontier via lstat only. Never open their contents."""
    approved = set(approved_names)
    with ExitStack() as stack:
        try:
            out = _parent(stack, attempt_dir, "solution.json")
        except OSError:
            return [{"path": ".", "reason": "unreadable"}]
        if mode == "oneshot":
            fd, names, prefix = out, ["solution.json"], ""
        elif mode == "anytime":
            try:
                st = os.stat("candidates", dir_fd=out, follow_symlinks=False)
                if not stat.S_ISDIR(st.st_mode):
                    reason = "symlink" if stat.S_ISLNK(st.st_mode) else "non_regular"
                    return [{"path": "candidates", "reason": reason}]
                fd = os.open("candidates", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=out)
                stack.callback(os.close, fd)
                names, prefix = os.listdir(fd), "candidates/"
            except FileNotFoundError:
                return []
            except OSError:
                return [{"path": "candidates", "reason": "unreadable"}]
        else:
            raise ValueError("unknown candidate mode")
        rejected = []
        for name in sorted(names, key=os.fsencode):
            rel = prefix + name
            if not _valid(rel):
                continue
            try:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISLNK(st.st_mode):
                    reason = "symlink"
                elif not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                    reason = "non_regular"
                elif rel not in approved:
                    reason = "direct_final_name"
                else:
                    continue
            except FileNotFoundError:
                continue
            except OSError:
                reason = "unreadable"
            rejected.append({"path": rel, "reason": reason})
        return rejected


def published_names(attempt_dir: Path, mode: str):
    if mode not in ("oneshot", "anytime"):
        raise ValueError("unknown candidate mode")
    index = json.loads((Path(attempt_dir) / _INDEX).read_bytes())
    names = []
    for rel, identity in index.items():
        if not _valid(rel) or (mode == "oneshot") != (rel == "solution.json"):
            continue
        try:
            if _stamp(_stat(attempt_dir, rel)) == identity:
                names.append(rel)
        except (FileNotFoundError, NotADirectoryError):
            continue
    return sorted(names, key=os.fsencode)


def _native(lib, symbol, restype, *args):
    f = getattr(lib, symbol)
    f.restype, f.argtypes = restype, list(args)
    return f


class _Inotify:
    """MOVED_TO survives between polls. Treat CREATE/DELETE after a move as revocation."""
    def __init__(self, output):
        self.output = output
        libc = C.CDLL(None, use_errno=True)
        self.fd = _native(libc, "inotify_init1", C.c_int, C.c_int)(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(C.get_errno(), "inotify_init1")
        add = _native(libc, "inotify_add_watch", C.c_int, C.c_int, C.c_char_p, C.c_uint32)
        self.prefix = {}
        try:
            for path, prefix in ((output, ""), (output / "candidates", "candidates/")):
                # IN_MOVED_TO / CREATE / DELETE / MOVED_FROM / MOVE_SELF / DELETE_SELF
                wd = add(self.fd, os.fsencode(path), 0x80 | 0x100 | 0x200 | 0x40 | 0x800 | 0x400)
                if wd < 0:
                    raise OSError(C.get_errno(), f"inotify_add_watch({path})")
                self.prefix[wd] = prefix
        except BaseException:
            self.close()
            raise

    def events(self, flush):
        changes = []
        while True:
            try:
                block = os.read(self.fd, 64 * 1024)
            except BlockingIOError:
                return changes
            at = 0
            while at < len(block):
                wd, mask, _, size = struct.unpack_from("iIII", block, at)
                at += 16
                name = os.fsdecode(block[at:at+size].split(b"\x00", 1)[0])
                at += size
                if mask & (0x4000 | 0x8000 | 0x800 | 0x400):
                    raise RuntimeError("publication monitor lost events or its watched directory")
                rel = self.prefix[wd] + name
                moved = bool(mask & 0x80)
                inode = None
                if moved and _valid(rel):
                    try:
                        # Capture file identity before checking for a subsequent
                        # queued CREATE/DELETE. A move event has no inode on Linux.
                        inode = os.stat(self.output / rel, follow_symlinks=False).st_ino
                    except (FileNotFoundError, NotADirectoryError):
                        moved = False
                changes.append((rel, moved, inode))

    def close(self):
        os.close(self.fd)


class _FSEvents:
    """Darwin file-level events carry the fileID of the renamed object.

    Use an owned serial dispatch queue. Each callback is handed off as one
    batch, including any loss indication. The callback never raises across C.
    """
    def __init__(self, output):
        self.output = os.fsencode(output) + b"/"
        self.inbox = queue.SimpleQueue()
        cf = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        fs = C.CDLL("/System/Library/Frameworks/CoreServices.framework/Frameworks/FSEvents.framework/FSEvents")
        lib = C.CDLL(None)
        ptr, long, u32 = C.c_void_p, C.c_long, C.c_uint32
        string = _native(cf, "CFStringCreateWithCString", ptr, ptr, C.c_char_p, u32)
        utf8 = 0x08000100
        self.cf_release = _native(cf, "CFRelease", None, ptr)
        path = string(None, os.fsencode(output), utf8)
        self.pathkey = string(None, b"path", utf8)
        self.inokey = string(None, b"fileID", utf8)
        arr = _native(cf, "CFArrayCreate", ptr, ptr, C.POINTER(ptr), long, ptr)
        paths = arr(None, (ptr * 1)(path), 1, None)
        idx = _native(cf, "CFArrayGetValueAtIndex", ptr, ptr, long)
        get = _native(cf, "CFDictionaryGetValue", ptr, ptr, ptr)
        number = _native(cf, "CFNumberGetValue", C.c_bool, ptr, long, ptr)
        cstr = _native(cf, "CFStringGetCString", C.c_bool, ptr, ptr, long, u32)
        fun = C.CFUNCTYPE(None, ptr, ptr, C.c_size_t, ptr, C.POINTER(u32), C.POINTER(C.c_uint64))

        @fun
        def callback(_stream, _context, n, items, flags, _ids):
            try:
                buf = C.create_string_buffer(4096)
                changes = []
                for i in range(n):
                    flag = flags[i]
                    if flag & (0x1 | 0x2 | 0x4 | 0x20 | 0x80):  # scan required, drop, root or unmount
                        raise RuntimeError("publication stream lost event history")
                    if not flag & 0x10000 or not flag & (0x800 | 0x100 | 0x200):
                        continue
                    item = idx(items, i)
                    cp, ci = get(item, self.pathkey), get(item, self.inokey)
                    if not cp or not cstr(cp, buf, len(buf), utf8):
                        raise RuntimeError("publication event path unavailable")
                    pathbytes = buf.value
                    if not pathbytes.startswith(self.output):
                        continue
                    inode = C.c_int64()
                    if not ci or not number(ci, 4, C.byref(inode)):  # kCFNumberSInt64Type
                        raise RuntimeError("publication fileID unavailable")
                    rel = os.fsdecode(pathbytes[len(self.output):])
                    changes.append((rel, bool(flag & 0x800), inode.value))
                if changes:
                    self.inbox.put(changes)
            except BaseException as exc:
                self.inbox.put(exc)

        self.callback = callback
        create = _native(fs, "FSEventStreamCreate", ptr, ptr, fun, ptr, ptr, C.c_uint64, C.c_double, u32)
        self.stream = create(None, callback, None, paths, 2**64-1, .005, 0x1 | 0x2 | 0x4 | 0x10 | 0x40)
        self.cf_release(paths)
        # Keep the string alive: paths was built without CF retain/release callbacks.
        self.path = path
        self.started = False
        self.dispatch = _native(lib, "dispatch_queue_create", ptr, C.c_char_p, ptr)(b"sapper-publications", None)
        self.release_queue = _native(lib, "dispatch_release", None, ptr)
        self.flush = _native(fs, "FSEventStreamFlushSync", None, ptr)
        self.stop = _native(fs, "FSEventStreamStop", None, ptr)
        self.invalidate = _native(fs, "FSEventStreamInvalidate", None, ptr)
        self.release_stream = _native(fs, "FSEventStreamRelease", None, ptr)
        if not self.stream or not self.dispatch:
            self.close()
            raise RuntimeError("could not create publication event stream")
        _native(fs, "FSEventStreamSetDispatchQueue", None, ptr, ptr)(self.stream, self.dispatch)
        self.started = _native(fs, "FSEventStreamStart", C.c_bool, ptr)(self.stream)
        if not self.started:
            self.close()
            raise RuntimeError("could not start publication event stream")

    @staticmethod
    def _extend(out, batch):
        if isinstance(batch, BaseException):
            raise batch
        out.extend(batch)

    def _fence(self, out):
        # FlushSync can drain fseventsd's current queue before the kernel has
        # delivered our filesystem operation. Confirm a positive file-ID rename
        # on this exact stream. One missed startup marker must not consume the
        # whole timeout: re-rename the same closed file to a fresh private name.
        # All qualifying markers are later than the frontier being certified.
        directory = os.fsdecode(self.output)
        fd, path = tempfile.mkstemp(dir=directory, prefix=".fence-")
        try:
            inode = os.fstat(fd).st_ino
        finally:
            os.close(fd)
        first = path
        witnesses = set()
        deadline = time.monotonic() + 2
        retry = 0
        try:
            while time.monotonic() < deadline:
                next_path = first + f"-{retry}"
                os.rename(path, next_path)
                path = next_path
                witnesses.add(os.path.basename(path))
                retry += 1
                self.flush(self.stream)
                # Consume entire callback batches without re-flushing once for
                # every unrelated event. File paths alone are not fence proof.
                until = min(deadline, time.monotonic() + .10)
                while True:
                    try:
                        batch = self.inbox.get(timeout=max(0, until - time.monotonic()))
                    except queue.Empty:
                        break
                    self._extend(out, batch)
                    if any(name in witnesses and moved and fid == inode
                           for name, moved, fid in batch):
                        self.flush(self.stream)
                        return
                    if time.monotonic() >= until:
                        break
            raise RuntimeError(f"filesystem publication barrier timed out ({retry} rename probes)")
        finally:
            os.unlink(path)

    def events(self, flush):
        out = []
        if flush:
            self._fence(out)
        while True:
            try:
                self._extend(out, self.inbox.get_nowait())
            except queue.Empty:
                return out

    def close(self):
        if self.stream:
            if self.started:
                self.stop(self.stream)
            self.invalidate(self.stream)
            self.release_stream(self.stream)
        if self.dispatch:
            self.release_queue(self.dispatch)
        for item in (self.path, self.pathkey, self.inokey):
            self.cf_release(item)


class PublicationWatch:
    """One producer per attempt, created in the durable broker before launching the solver."""
    def __init__(self, attempt_dir: Path):
        self.root = Path(attempt_dir).resolve()
        self.index = {}
        output = self.root / "output"
        if sys.platform == "darwin":
            self.monitor = _FSEvents(output)
        elif sys.platform.startswith("linux"):
            self.monitor = _Inotify(output)
        else:
            raise RuntimeError("local publication monitoring requires Darwin or Linux")
        try:
            self._save()
            # Confirm the watcher is receiving events before solver startup.
            self.drain(flush=True)
        except BaseException:
            self.monitor.close()
            raise

    def _save(self):
        with tempfile.NamedTemporaryFile("w", dir=self.root, delete=False) as f:
            tmp = Path(f.name)
            try:
                json.dump(self.index, f, separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
        try:
            os.replace(tmp, self.root / _INDEX)
            fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            tmp.unlink(missing_ok=True)

    def drain(self, flush=False):
        changes = self.monitor.events(flush)
        dirty = False
        for rel, moved, inode in changes:
            if not _valid(rel):
                continue
            try:
                s = _stat(self.root, rel)
            except (FileNotFoundError, NotADirectoryError):
                s = None
            if s and inode is not None and inode != s.st_ino:
                continue  # old inode: rename in or deletion with superseded path
            if moved and s and stat.S_ISREG(s.st_mode) and s.st_nlink == 1:
                identity = _stamp(s)
                if self.index.get(rel) != identity:
                    self.index[rel] = identity
                    dirty = True
            elif rel in self.index:
                del self.index[rel]
                dirty = True
        if dirty:
            self._save()

    def close(self):
        self.monitor.close()
