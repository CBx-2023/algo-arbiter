"""WP2 adapter: an attempt-scoped host broker owns exactly one SandboxHandle.

Only /input, /solver and /output reach the solver container. Broker IPC and all
ownership/confirmation records live outside those mounts (trusted owner only).
"""

from __future__ import annotations

from contextlib import contextmanager, ExitStack
from dataclasses import asdict
import fcntl
import hashlib
import json
from multiprocessing.connection import Client, Listener
import os
from pathlib import Path
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time

if __name__ == "__main__":
    # The detached worker is launched with -I, with no inherited Python search path.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from lab.runner.backend import BackendError
from lab.runner.docker_contract import solver_env, stage_bundle, validate_entry
from lab.runner.publication import PublicationWatch, published_names
from lab.sandbox import (
    DockerClient,
    DockerError,
    DEFAULT_SOLVER_IMAGE,
    SandboxError,
    SandboxSpec,
    ensure_solver_image,
    launch,
)


def _save(path, data, *, mode=None):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        try:
            file.write(
                json.dumps(data, separators=(",", ":"), allow_nan=False).encode()
            )
            file.flush()
            if mode is not None:
                os.fchmod(file.fileno(), mode)
            os.fsync(file.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        tmp.unlink(missing_ok=True)


def _read(path):
    return json.loads(path.read_bytes())


def _regular_stamp(root: Path, name: str):
    """Size/identity only. Open the two untrusted directories without following links."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        a = os.open(root, flags)
        try:
            b = os.open("candidates", flags, dir_fd=a)
            try:
                s = os.stat(name, dir_fd=b, follow_symlinks=False)
                if stat.S_ISREG(s.st_mode) and s.st_nlink == 1:
                    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns
            finally:
                os.close(b)
        finally:
            os.close(a)
    except (FileNotFoundError, NotADirectoryError):
        pass
    return None


@contextmanager
def _published_only(output, approved):
    """Exclude uncommitted regular candidate bytes BEFORE WP2's snapshot reads.

    The caller has already confirmed the container is frozen or exited. Keep
    a directory fd for every rename/restore; never resolve solver-written paths.
    Symlinks and special files stay in place for WP2's own no-follow rejection.
    """
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    diagnostics = []

    def mask(fd, name, relative, s, stack):
        if stat.S_ISLNK(s.st_mode):
            diagnostics.append({"path": relative, "reason": "symlink"})
        elif not stat.S_ISREG(s.st_mode):
            diagnostics.append({"path": relative, "reason": "non_regular"})
        elif relative not in approved or s.st_nlink != 1:
            reason = "direct_final_name" if s.st_nlink == 1 else "non_regular"
            diagnostics.append({"path": relative, "reason": reason})
            # A hidden placeholder obtained with O_EXCL ensures the rename
            # cannot overwrite an unrelated entry. The WP2 snapshot skips it.
            hidden = ".wp8b-withheld-" + secrets.token_hex(16)
            os.close(
                os.open(hidden, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd)
            )
            try:
                os.rename(name, hidden, src_dir_fd=fd, dst_dir_fd=fd)
            except BaseException:
                os.unlink(hidden, dir_fd=fd)
                raise
            stack.callback(os.rename, hidden, name, src_dir_fd=fd, dst_dir_fd=fd)

    with ExitStack() as stack:
        root = os.open(output, flags)
        stack.callback(os.close, root)
        for name in ("solution.json", "candidates"):
            try:
                item = os.stat(name, dir_fd=root, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if name == "solution.json" or not stat.S_ISDIR(item.st_mode):
                mask(root, name, name, item, stack)
                continue
            fd = os.open(name, flags, dir_fd=root)
            stack.callback(os.close, fd)
            for filename in sorted(os.listdir(fd), key=os.fsencode):
                if filename.startswith(".") or filename.endswith(".tmp"):
                    continue
                item = os.stat(filename, dir_fd=fd, follow_symlinks=False)
                mask(fd, filename, "candidates/" + filename, item, stack)
        yield diagnostics


# Only trusted image stdlib runs before activation. In particular -I -S
# prevents Python startup hooks / code from the bundle from being imported.
_GATE = """
import json, os, shutil, sys, time
from pathlib import Path
tag, argv = sys.argv[1], sys.argv[2:]
for src in Path('/solver').iterdir():
    dst = Path('/work') / src.name
    if src.is_dir():
        shutil.copytree(src, dst)
    else:
        shutil.copy2(src, dst)
if tag != "-":
    root = Path('/output')
    (root / ('.ready-' + tag)).touch(exist_ok=False)
    go = root / ('.go-' + tag)
    while not go.exists():
        time.sleep(0.002)
    os.environ.update(json.loads(go.read_bytes()))
    if time.time_ns() // 1_000_000 >= int(os.environ['LAB_DEADLINE_MS']):
        sys.exit(124)
os.execvp(argv[0], argv)
"""


def _spec(folder, request):
    gated = "preflight" in request
    manifest = request["preflight"] if gated else _read(folder / "manifest.json")
    if not gated and manifest["deadline_ms"] <= time.time_ns() // 1_000_000:
        raise BackendError("deadline elapsed before Docker launch")
    if manifest["artifact"]["entry"] != request["argv"]:
        raise BackendError("Docker argv differs from sealed artifact")
    validate_entry(request["argv"])
    bundle = folder / "solver-bundle"
    stage_bundle(folder / "work", bundle)
    image = ensure_solver_image(request["image"])
    p = manifest["protocol"]
    budget = manifest["budget"]
    res = {
        x["path"]: folder / "input/resources" / x["path"]
        for x in manifest["artifact"]["resources"]
    }
    env = {} if gated else solver_env(folder, manifest, request.get("env", {}))
    gate_tag = _gate_tag(request) if gated else "-"  # SandboxSpec requires every argv element to be nonempty
    return SandboxSpec(
        entry=["python3", "-I", "-S", "-c", _GATE, gate_tag, *request["argv"]],
        image=image,
        input_instance_path=folder / "input/instance.json",
        input_rules_path=folder / "input/rules.json",
        params=_read(folder / "input/params.json"),
        resources=res,
        output_dir=folder / "output",
        solver_bundle_dir=bundle,
        env=env,
        cpu_seconds=budget["cpu_seconds"],
        memory_bytes=budget["mem_mib"] * 1048576,
        cpus=budget["threads"],
        on_budget_exceeded="pause",
        poll_interval_s=0.015,
        # Allow lightweight logs in addition to the accepted-candidate byte quota.
        output_bytes=max(4096, p["max_total_candidate_bytes"] + 2 * 1048576),
        max_single_file_bytes=max(4096, p["max_candidate_bytes"]),
        labels={
            "sapper_lab.run": manifest["run_id"],
            "sapper_lab.attempt": str(manifest["attempt"]),
            "sapper_lab.lease": hashlib.sha256(request["lease"].encode()).hexdigest(),
        },
    )


def _gate_tag(request):
    return hashlib.sha256(request["lease"].encode()).hexdigest()[:24]


def _container_info(client, cid):
    try:
        return client.inspect_container(cid)
    except DockerError as exc:
        if exc.status == 404:
            return None
        raise BackendError(
            f"cannot confirm container ownership/removal: {exc}"
        ) from exc


def _remove_owned(folder, client):
    """Recover cleanup after broker loss only for the exact recorded CID and lease."""
    ctl = folder / ".docker"
    request = _read(ctl / "request.json")
    state = _read(ctl / "state.json")
    manifest = request.get("preflight") or _read(folder / "manifest.json")
    cid = state.get("container_id")
    if not cid:
        if state.get("known_no_container") is True:
            return
        raise BackendError("ambiguous Docker launch: no durable container identity")
    info = _container_info(client, cid)
    if info is None:
        return
    labels = info["Config"]["Labels"]
    expected = {
        "sapper_lab.lease": hashlib.sha256(request["lease"].encode()).hexdigest(),
        "sapper_lab.run": manifest["run_id"],
        "sapper_lab.attempt": str(manifest["attempt"]),
    }
    if (
        info["Id"] != cid
        or info["Image"] != state.get("image")
        or any(labels.get(k) != v for k, v in expected.items())
    ):
        raise BackendError("Docker lease identity mismatch; refusing removal")
    try:
        client.remove_container(cid, force=True, volumes=True)
    except DockerError as exc:
        if exc.status != 404:
            raise BackendError(str(exc)) from exc
    if _container_info(client, cid) is not None:
        raise BackendError("Docker removal has not completed")


class _Owned:
    def __init__(self, folder, handle, deadline_ns, watch):
        self.folder = folder
        self.h = handle
        self.watch = watch
        self.cleanup_due = threading.Event()
        self.lock = threading.RLock()
        # The deadline guard need not wait for a live candidate read or Docker
        # stats RPC. Only competing freezers and final removal share this lock.
        self.freeze_lock = threading.Lock()
        self.times = {}
        self.freeze_trace = {}
        self.snap = None
        self.final = None
        self.closed = threading.Event()
        self.deadline_ns = deadline_ns
        self.activation = None
        self.wall_offset = 0.0

    def activate(self, digest, deadline_ns, env):
        ctl = self.folder / ".docker"
        req = _read(ctl / "request.json")
        manifest_bytes = (self.folder / "manifest.json").read_bytes()
        manifest = json.loads(manifest_bytes)
        if hashlib.sha256(manifest_bytes).hexdigest() != digest or any(
            manifest.get(k) != v for k, v in req["preflight"].items()
        ):
            raise BackendError(
                "activation disagrees with prepared attempt or sealed manifest"
            )
        forward = solver_env(self.folder, manifest, env)
        token = {
            "manifest_sha256": digest,
            "deadline_monotonic_ns": deadline_ns,
            "forward_env": forward,
        }
        if self.activation is not None:
            if token != self.activation:
                raise BackendError("attempt activation changed on replay")
            return
        if not time.monotonic_ns() < deadline_ns <= req["total_deadline_ns"]:
            raise BackendError("invalid or expired prepared deadline")
        self.wall_offset = self.h.usage().wall_seconds
        self.deadline_ns = deadline_ns
        threading.Thread(target=self.guard, daemon=True).start()
        if time.monotonic_ns() >= deadline_ns:
            raise BackendError("deadline expired before opening solver gate")
        _save(self.folder / "output" / (".go-" + _gate_tag(req)), forward, mode=0o444)
        # This receipt is outside all solver mounts. A broker death in the narrow
        # gate→receipt window is ambiguous and must never authorize a second exec.
        _save(ctl / "activation.json", token)
        self.activation = token

    def guard(self):
        # A long Event.wait on Darwin may coalesce by ~5 ms. Re-arm once near
        # D using a shorter interruptible wait; neither wake-up authorizes an
        # early pause. No spinning and no polling during the long interval.
        prewake = self.deadline_ns - time.monotonic_ns() - 12_000_000
        if prewake > 0 and self.closed.wait(prewake / 1_000_000_000):
            return
        while not self.closed.is_set():
            left_ns = self.deadline_ns - time.monotonic_ns()
            if left_ns <= 0:
                try:
                    self.pause(source="guard")
                except (SandboxError, OSError):
                    pass  # Runner will independently confirm or record infra_failure.
                break
            self.closed.wait(left_ns / 1_000_000_000)
        if not self.closed.wait(30):
            # Finalize on the broker thread that owns the native file observer.
            self.cleanup_due.set()

    def pause(self, source="rpc"):
        triggered = time.monotonic_ns()
        with self.freeze_lock:
            # Re-check after acquiring the lock in case cleanup won the race.
            if self.final is not None or self.times.get("confirmed_monotonic_ns"):
                return
            req = self.h.pause()
            pause_return = time.monotonic_ns()
            conf = self.h.confirm_paused()
            confirm_return = time.monotonic_ns()
            self.times = {
                "pause_requested_monotonic_ns": round(req.requested_mono * 1e9),
                "confirmed_monotonic_ns": round(
                    (req.requested_mono + conf.latency_ms / 1000) * 1e9
                ),
            }
            self.freeze_trace.update(
                source=source,
                trigger_ns=triggered,
                docker_request_ns=self.times["pause_requested_monotonic_ns"],
                pause_return_ns=pause_return,
                docker_confirm_ns=self.times["confirmed_monotonic_ns"],
                confirm_return_ns=confirm_return,
            )
            _save(self.folder / ".docker/freeze.json", self.times)

    def usage(self):
        if self.final is not None:
            return self.final["usage"]
        state = self.h.poll()
        usage = asdict(self.h.usage())
        if self.activation is not None:
            usage["container_wall_seconds"] = usage["wall_seconds"]
            usage["wall_seconds"] = max(0.0, usage["wall_seconds"] - self.wall_offset)
        usage.update(self.times)
        usage.update(
            peak_rss_bytes=usage["memory_peak_bytes"],
            freeze_trace=self.freeze_trace.copy(),
            container_id=self.h.container_id,
            image_id=self.h.image_id,
            termination_reason=state.termination_reason,
        )
        limits = {
            "memory_limit": "memory",
            "output_limit": "output",
            "cpu_limit": "cpu",
        }
        if state.termination_reason in limits:
            usage["budget_exhausted"] = limits[state.termination_reason]
        return usage

    def _drain(self, *, final=False):
        error_path = self.folder / ".docker/publication-error.json"
        if error_path.exists():
            raise BackendError(_read(error_path)["error"])
        try:
            self.watch.drain(flush=final)
        except Exception as exc:
            detail = f"publication {'barrier' if final else 'observer'} failed: {exc}"
            _save(error_path, {"error": detail})
            raise BackendError(detail) from exc

    def frozen_snapshot(self):
        if not self.snap:
            # A live list RPC can see Docker already paused while the guard is
            # still confirming it. Complete the same proof before the final fence.
            self.pause(source="snapshot")
            # Drain the boundary's rename events before WP2 opens any complete
            # candidate. A link in place of candidates is never traversed.
            self.freeze_trace["barrier_start_ns"] = time.monotonic_ns()
            self._drain(final=True)
            self.freeze_trace["barrier_end_ns"] = time.monotonic_ns()
            approved = set(published_names(self.folder, "oneshot"))
            if self.h.list_live_candidates():
                approved.update(published_names(self.folder, "anytime"))
            with _published_only(self.h.output_dir, approved) as diagnostics:
                result = self.h.snapshot(self.folder / ".docker/snapshot")
            diagnosed = {x["path"] for x in diagnostics}
            diagnostics += [
                {"path": x, "reason": "unreadable"}
                for x in result.rejected
                if x not in diagnosed
            ]
            self.snap = {
                "files": {
                    f.relpath: f.size_bytes
                    for f in result.candidates + result.other_files
                    if f.relpath in approved
                },
                "rejected": sorted(set(result.rejected) | diagnosed),
                "diagnostics": sorted(
                    diagnostics, key=lambda d: (d["path"], d["reason"])
                ),
                "snapshot_id": result.snapshot_id,
            }
            _save(self.folder / ".docker/snapshot.json", self.snap)
        return self.snap

    def stop(self):
        with self.lock, self.freeze_lock:
            if self.final is not None:
                return self.final
            usage = self.usage()
            ended = self.h.kill()
            # WP2's cleanup is best-effort. Only acknowledge it when the ID
            # is absent; a failed remove remains a recoverable cleanup intent.
            _remove_owned(self.folder, DockerClient())
            self.final = {
                "returncode": ended.exit_code if ended.exit_code is not None else -9,
                "usage": usage,
            }
            _save(self.folder / ".docker/done.json", self.final)
            self.closed.set()
            return self.final

    def call(self, op, args):
        with self.lock:
            if op == "activate":
                return self.activate(*args)
            if op in ("pause", "deadline_freeze"):
                self.pause()
                return self.times.copy() if op == "deadline_freeze" else None
            if op == "kill":
                self.stop()
                return None
            if op == "usage":
                return self.usage()
            if op == "poll":
                st = self.h.poll()
                return st.exit_code if not st.running else None
            if op == "confirm":
                st = self.h.poll()
                if not st.running or st.paused:
                    self.pause()
                    return True
                return False
            if op == "list":
                (mode,) = args
                st = self.h.poll()
                if st.running and not st.paused:
                    if mode != "anytime":
                        return []
                    self._drain()
                    safe = {
                        "candidates/" + p.name for p in self.h.list_live_candidates()
                    }
                    return (
                        [
                            name
                            for name in published_names(self.folder, mode)
                            if name in safe
                        ]
                        if safe
                        else []
                    )
                snap = self.frozen_snapshot()
                return [
                    p
                    for p in snap["files"]
                    if (
                        p.startswith("candidates/")
                        if mode == "anytime"
                        else p == "solution.json"
                    )
                ]
            if op == "read":
                rel, limit = args
                if self.snap and rel in self.snap["files"]:
                    size = self.snap["files"][rel]
                    if size > limit:
                        return None, size, 0, True
                    data = (self.folder / ".docker/snapshot" / rel).read_bytes()
                    return data, len(data), len(data), True
                if not rel.startswith("candidates/") or rel.count("/") != 1:
                    return None, None, 0, False
                name = rel.split("/")[1]
                if name in ("", ".", ".."):
                    return None, None, 0, False
                before = _regular_stamp(self.h.output_dir, name)
                if before is None or rel not in published_names(self.folder, "anytime"):
                    return None, None, 0, False
                if before[2] > limit:
                    return None, before[2], 0, True
                try:
                    data = self.h.read_candidate(name, limit)
                except SandboxError:
                    # A size change after stat cannot qualify as a stable capture.
                    return None, None, 0, False
                if (
                    data is None
                    or len(data) != before[2]
                    or before != _regular_stamp(self.h.output_dir, name)
                ):
                    return None, None, 0, False
                return data, len(data), len(data), True
            raise BackendError("unsupported Docker broker request")


def _broker(folder):
    ctl = folder / ".docker"
    with (ctl / "broker.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if (ctl / "state.json").exists():
            return  # ambiguous previous create: never launch again
        req = _read(ctl / "request.json")
        _save(ctl / "state.json", {"phase": "starting"})
        owned = None
        create_started = False
        watch = None
        try:
            # WP2 stages a single input; keep even this temporary copy inside the
            # trusted attempt rather than the host's world-traversable temp root.
            private_tmp = ctl / "staging"
            private_tmp.mkdir(mode=0o700)
            tempfile.tempdir = str(private_tmp)
            watch = PublicationWatch(folder)
            spec = _spec(folder, req)
            # Absolute wall budget includes staging, container creation, and launch.
            gated = "preflight" in req
            deadline_ns = (
                req.get("total_deadline_ns")
                if gated
                else req.get("deadline_monotonic_ns")
            )
            if deadline_ns is None:  # standalone backend caller / older lease
                deadline_ns = time.monotonic_ns() + (
                    _read(folder / "manifest.json")["deadline_ms"] * 1_000_000
                    - time.time_ns()
                )
            if deadline_ns <= time.monotonic_ns():
                raise BackendError("deadline expired during Docker staging")
            create_started = True
            h = launch(spec)
            owned = _Owned(folder, h, deadline_ns, watch)
            identity = {"container_id": h.container_id, "image": h.image_id}
            _save(ctl / "state.json", {"phase": "connecting", **identity})
            if gated:
                ready = folder / "output" / (".ready-" + _gate_tag(req))
                while not ready.exists():
                    if time.monotonic_ns() >= deadline_ns:
                        raise BackendError(
                            "total deadline expired during Docker preparation"
                        )
                    if not h.poll().running:
                        raise BackendError(
                            "Docker bootstrap exited before the solver gate"
                        )
                    time.sleep(0.005)
            with Listener(
                req["socket"], family="AF_UNIX", authkey=bytes.fromhex(req["lease"])
            ) as listener:
                _save(
                    ctl / "state.json",
                    {
                        "phase": "ready",
                        "ready_monotonic_ns": time.monotonic_ns(),
                        **identity,
                    },
                )
                if not gated:
                    threading.Thread(target=owned.guard, daemon=True).start()
                # select timeout allows a dead controller's deadline guard to shut down the broker.
                import select

                while not owned.closed.is_set():
                    if (
                        gated
                        and owned.activation is None
                        and time.monotonic_ns() >= deadline_ns
                    ):
                        break  # abandoned preparation: no solver code ever received a release
                    if owned.cleanup_due.is_set():
                        owned.frozen_snapshot()
                        break
                    if not select.select([listener._listener._socket], [], [], 0.1)[0]:
                        continue
                    try:
                        with listener.accept() as conn:
                            op, args = json.loads(conn.recv_bytes(32768))
                            try:
                                reply = owned.call(op, args)
                                if op == "read":
                                    data, size, n, ok = reply
                                    conn.send_bytes(
                                        json.dumps(
                                            [True, [data is not None, size, n, ok]]
                                        ).encode()
                                    )
                                    if data is not None:
                                        conn.send_bytes(data)
                                else:
                                    conn.send_bytes(json.dumps([True, reply]).encode())
                            except Exception as exc:
                                conn.send_bytes(json.dumps([False, str(exc)]).encode())
                    except (OSError, EOFError):
                        continue
        except Exception as exc:
            _save(
                ctl / "state.json",
                {
                    **_read(ctl / "state.json"),
                    "phase": "error",
                    "error": str(exc),
                    "known_no_container": not create_started,
                },
            )
        finally:
            try:
                if owned is not None:
                    owned.stop()
            finally:
                if watch is not None:
                    watch.close()
                shutil.rmtree(Path(req["socket"]).parent, ignore_errors=True)


class DockerBackend:
    """Trusted host wrapper over the WP2 sandbox. One lease, broker and container per attempt."""

    def __init__(self, image=DEFAULT_SOLVER_IMAGE):
        self.image = image

    validate_entry = staticmethod(validate_entry)

    def prepare(self, attempt_dir, preflight, total_deadline_ns):
        """Reach a live, trusted bootstrap gate without executing solver code."""
        folder = Path(attempt_dir).resolve()
        argv = preflight["artifact"]["entry"]
        validate_entry(argv)
        self._start_broker(
            folder,
            {
                "argv": list(argv),
                "image": self.image,
                "preflight": preflight,
                "total_deadline_ns": total_deadline_ns,
            },
        )

    def activated(self, attempt_dir):
        """True only with durable evidence that the broker released solver argv."""
        ctl = Path(attempt_dir) / ".docker"
        if not (ctl / "request.json").exists():
            return False
        if "preflight" in _read(ctl / "request.json"):
            return (ctl / "activation.json").is_file()
        state = ctl / "state.json"
        return state.exists() and bool(_read(state).get("container_id"))

    def launch(self, attempt_dir, argv, env):
        folder = Path(attempt_dir).resolve()
        validate_entry(argv)
        manifest_bytes = (folder / "manifest.json").read_bytes()
        manifest = json.loads(manifest_bytes)
        try:
            solver_env(
                folder, manifest, env
            )  # reject unsupported env before any execution
        except ValueError as exc:
            raise BackendError(str(exc)) from exc
        digest = hashlib.sha256(manifest_bytes).hexdigest()
        path = folder / ".docker/request.json"
        if path.exists() and "preflight" in _read(path):
            if argv != manifest["artifact"]["entry"]:
                raise BackendError("Docker argv differs from sealed artifact")
            self._call(
                folder, "activate", digest, int(env["LAB_DEADLINE_MONOTONIC_NS"]), env
            )
            return
        inp = {
            "argv": list(argv),
            "image": self.image,
            "manifest_sha256": digest,
            "env": env,
        }
        if "LAB_DEADLINE_MONOTONIC_NS" in env:
            inp["deadline_monotonic_ns"] = int(env["LAB_DEADLINE_MONOTONIC_NS"])
        self._start_broker(folder, inp)

    def _start_broker(self, folder, inp):
        ctl = folder / ".docker"
        ctl.mkdir(mode=0o700, exist_ok=True)
        with (ctl / "launch.lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = ctl / "request.json"
            if path.exists():
                req = _read(path)
                # Keep an existing legacy lease on its original clock.
                if "env" not in req and "env" in inp:
                    inp.pop("env")
                if "deadline_monotonic_ns" not in req:
                    inp.pop("deadline_monotonic_ns", None)
                if any(req.get(k) != v for k, v in inp.items()):
                    raise BackendError("Docker launch request changed")
            else:
                # Keep the AF_UNIX path comfortably within the Darwin sockaddr limit.
                private = Path(tempfile.mkdtemp(prefix="sl-dk-", dir="/tmp"))
                _save(
                    path,
                    {
                        **inp,
                        "lease": secrets.token_hex(32),
                        "socket": str(private / "ctl.sock"),
                    },
                )
            if (ctl / "done.json").exists():
                return
            if not (ctl / "state.json").exists():
                broker = subprocess.Popen(
                    [sys.executable, "-IB", str(Path(__file__).resolve()), str(folder)],
                    start_new_session=True,
                    close_fds=True,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                threading.Thread(target=broker.wait, daemon=True).start()
            until = (
                inp["total_deadline_ns"] / 1e9
                if "preflight" in inp
                else time.monotonic() + 10
            )
            while time.monotonic() < until:
                if (ctl / "state.json").exists():
                    state = _read(ctl / "state.json")
                    if state["phase"] == "ready":
                        return
                    if state["phase"] == "error":
                        raise BackendError(state["error"])
                time.sleep(0.005)
            raise BackendError("Docker lease did not acknowledge launch")

    def _call(self, folder, op, *args):
        ctl = Path(folder) / ".docker"
        error_path = ctl / "publication-error.json"
        if op != "kill" and error_path.exists():
            raise BackendError(_read(error_path)["error"])
        done = ctl / "done.json"
        if done.exists():
            final = _read(done)
            if op == "activate":
                record = ctl / "activation.json"
                if record.exists() and _read(record)["manifest_sha256"] == args[0]:
                    return (
                        None  # completed, known activation; never start a second solver
                    )
                raise BackendError("prepared attempt was never activated")
            if op == "usage":
                return final["usage"]
            if op == "deadline_freeze":
                return final["usage"]
            if op == "poll":
                return final["returncode"]
            if op == "confirm":
                return True
            if op in ("kill", "pause"):
                return None
            manifest = ctl / "snapshot.json"
            if manifest.exists():
                files = _read(manifest)["files"]
                if op == "list":
                    return [
                        n
                        for n in files
                        if (
                            n.startswith("candidates/")
                            if args[0] == "anytime"
                            else n == "solution.json"
                        )
                    ]
                if op == "read" and args[0] in files:
                    rel, limit = args
                    size = files[rel]
                    if size > limit:
                        return None, size, 0, True
                    data = (ctl / "snapshot" / rel).read_bytes()
                    return data, len(data), len(data), True
            raise BackendError("no confirmed Docker snapshot available")
        try:
            req = _read(ctl / "request.json")
            with Client(
                req["socket"], family="AF_UNIX", authkey=bytes.fromhex(req["lease"])
            ) as conn:
                conn.send_bytes(json.dumps([op, args]).encode())
                if not conn.poll(10):
                    raise BackendError("Docker broker did not reply")
                success, result = json.loads(conn.recv_bytes())
                if not success:
                    raise BackendError(result)
                if op == "read":
                    present, size, n, ok = result
                    return conn.recv_bytes(args[1]) if present else None, size, n, ok
                return result
        except (OSError, EOFError) as exc:
            raise BackendError(f"unavailable Docker attempt {op}: {exc}") from exc

    def poll(self, attempt_dir):
        return self._call(attempt_dir, "poll")

    def pause(self, attempt_dir):
        self._call(attempt_dir, "pause")

    def freeze_deadline(self, attempt_dir):
        """Idempotently request freeze and return *one* authenticated backend Q/F pair."""
        return self._call(attempt_dir, "deadline_freeze")

    def confirm_paused(self, attempt_dir):
        return self._call(attempt_dir, "confirm")

    def snapshot(self, attempt_dir, mode):
        return self._call(attempt_dir, "list", mode)

    def snapshot_rejections(self, attempt_dir):
        path = Path(attempt_dir) / ".docker/snapshot.json"
        return _read(path)["rejected"] if path.exists() else []

    def snapshot_diagnostics(self, attempt_dir):
        path = Path(attempt_dir) / ".docker/snapshot.json"
        return _read(path)["diagnostics"] if path.exists() else []

    def read_candidate(self, attempt_dir, relative, max_bytes):
        return self._call(attempt_dir, "read", relative, max_bytes)

    def kill(self, attempt_dir):
        try:
            self._call(attempt_dir, "kill")
        except BackendError:
            # Never reconstruct a wall/CPU measurement or scoring snapshot
            # from an orphan. Cleanup can still use independently verified ownership.
            try:
                _remove_owned(Path(attempt_dir), DockerClient())
            except (OSError, KeyError) as exc:
                raise BackendError("Docker cleanup identity unavailable") from exc

    def usage(self, attempt_dir):
        return self._call(attempt_dir, "usage")


if __name__ == "__main__":
    _broker(Path(sys.argv[1]))
