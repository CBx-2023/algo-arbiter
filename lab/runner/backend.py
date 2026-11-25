"""Development process-group backend for trusted, non-daemonizing POSIX solvers.

The persistent broker owns and reaps the solver. It is the ONLY process sending
signals; while it owns the unread wait status, its child's numeric PID/PGID cannot
be recycled. Other Runner processes use durable, idempotent requests.
"""
from __future__ import annotations

from collections.abc import Mapping
import ctypes
from functools import lru_cache
import importlib.util
import fcntl
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Protocol

import psutil


def _publication():
    # The detached broker runs by absolute path under python -I and deliberately
    # does not inherit cwd or PYTHONPATH for locating trusted code.
    if __package__:
        from . import publication
        return publication
    path = Path(__file__).with_name("publication.py")
    spec = importlib.util.spec_from_file_location("runner_publication", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class BackendError(RuntimeError):
    """Attempt identity, launch, observation, or process control failed."""


class Backend(Protocol):
    def launch(self, attempt_dir: Path, argv: list[str], env: dict[str, str]) -> None: ...
    def poll(self, attempt_dir: Path) -> int | None: ...
    def pause(self, attempt_dir: Path) -> None: ...
    def confirm_paused(self, attempt_dir: Path) -> bool: ...
    def snapshot(self, attempt_dir: Path, mode: str) -> list[str]: ...
    def read_candidate(self, attempt_dir: Path, relative: str, max_bytes: int) -> tuple[bytes | None, int | None, int, bool]: ...
    def snapshot_rejections(self, attempt_dir: Path) -> list[str]: ...
    def snapshot_diagnostics(self, attempt_dir: Path) -> list[dict]: ...
    def kill(self, attempt_dir: Path) -> None: ...
    def usage(self, attempt_dir: Path) -> dict: ...


def _read(folder: Path, name: str) -> dict:
    return json.loads((folder / name).read_bytes())


def _save(folder: Path, name: str, record: Mapping, *, durable: bool = True):
    # The broker alone writes state and telemetry, launch() alone writes the request.
    with tempfile.NamedTemporaryFile(dir=folder, delete=False, mode="w") as f:
        tmp = Path(f.name)
        try:
            json.dump(record, f, separators=(",", ":"), allow_nan=False)
            f.flush()
            if durable:
                os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, folder / name)
        if durable:
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        tmp.unlink(missing_ok=True)


@lru_cache(maxsize=1)
def _darwin_cpu_reader():
    # Darwin psutil does not expose waited children's live CPU counters. The
    # public rusage_info_v1 ABI uses Mach absolute time, including on arm64.
    class RUsageV1(ctypes.Structure):
        _fields_ = [("uuid", ctypes.c_ubyte * 16),
                    ("user", ctypes.c_uint64), ("system", ctypes.c_uint64),
                    ("wakeups_memory_start_exit", ctypes.c_uint64 * 8),
                    ("child_user", ctypes.c_uint64), ("child_system", ctypes.c_uint64),
                    ("child_wakeups_pages_elapsed", ctypes.c_uint64 * 4)]

    fn = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True).proc_pid_rusage
    fn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.POINTER(RUsageV1)]
    fn.restype = ctypes.c_int
    timebase = (ctypes.c_uint32 * 2)()
    if ctypes.CDLL(None).mach_timebase_info(ctypes.byref(timebase)) or not timebase[1]:
        raise BackendError("cannot convert Darwin CPU counters to seconds")
    scale = timebase[0] / timebase[1] / 1e9

    def cpu(pid):
        ru = RUsageV1()
        if fn(pid, 1, ctypes.byref(ru)):
            if not psutil.pid_exists(pid):
                raise psutil.NoSuchProcess(pid)
            raise BackendError("could not measure local solver CPU")
        return (ru.user + ru.system) * scale, (ru.child_user + ru.child_system) * scale
    return cpu


def _cpu(proc):
    if sys.platform == "darwin":
        return _darwin_cpu_reader()(proc.pid)
    times = proc.cpu_times()
    return times.user + times.system, times.children_user + times.children_system


def _group(pgid: int):
    """Only members of the solver's group; excludes broker, Runner and unrelated jobs."""
    members = []
    for pid in psutil.pids():
        try:
            if os.getpgid(pid) == pgid:
                proc = psutil.Process(pid)
                if proc.status() not in (psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD):
                    members.append(proc)
        except (ProcessLookupError, psutil.NoSuchProcess):
            continue
        except PermissionError:
            # Darwin may deny inspecting unrelated system processes. getpgid for
            # our own same-user children is permitted.
            continue
    return members


def _signal_owned_group(pgid: int, sig: int):
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        pass


def _publication_drain(watch, *, final=False):
    try:
        watch.drain(flush=final)
    except Exception as exc:
        raise BackendError(f"publication {'barrier' if final else 'observer'} failed: {exc}") from exc


def _supervise(folder: Path):
    """A Runner crash neither reapplies a launch nor gives the solver a fresh clock."""
    ctl = folder / ".local"
    lease = (ctl / "broker.lock").open("a+")
    try:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    if (ctl / "state.json").exists():
        return
    request = _read(ctl, "request.json")
    owner = {"broker_pid": os.getpid(), "broker_birth": psutil.Process().create_time()}
    started = time.monotonic()
    facts = dict(cpu_seconds=0.0, wall_seconds=0.0, peak_rss_bytes=0)
    child = None
    watch = None
    try:
        _save(ctl, "state.json", dict(phase="starting", **owner))
        deadline_ms = int(request["env"].get("LAB_DEADLINE_MS", "0"))
        cpu_limit = float(request["env"].get("LAB_CPU_SECONDS", "inf"))
        if math.isnan(cpu_limit) or cpu_limit <= 0:
            raise BackendError("local CPU limit must be positive")
        epoch_ms = time.time_ns() // 1_000_000
        if deadline_ms and epoch_ms >= deadline_ms:
            raise BackendError("attempt deadline elapsed before launch")
        deadline = started + (deadline_ms - epoch_ms) / 1000 if deadline_ms else float("inf")
        watch = _publication().PublicationWatch(folder)
        if time.monotonic() >= deadline:
            raise BackendError("attempt deadline elapsed during launch preparation")
        child = subprocess.Popen(
            request["argv"], env=request["env"], cwd=folder / "work",
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            close_fds=True, process_group=0,
        )
        owner["solver_pid"] = child.pid
        _save(ctl, "state.json", dict(phase="running", **owner))
        cpu_by_identity = {}
        previous_save = float("-inf")
        sent_stop = False
        paused = False
        while True:
            tick = time.monotonic()
            _publication_drain(watch)
            members = _group(child.pid)
            if not members:
                break
            rss = 0
            live_inclusive = 0.0
            # Sample older ancestors before their live children, so a wait during
            # collection cannot add a child's entire lifetime twice.
            members.sort(key=lambda proc: (proc.create_time(), proc.pid))
            for proc in members:
                try:
                    own, waited = _cpu(proc)
                    live_inclusive += own + waited
                    identity = (proc.pid, proc.create_time())
                    cpu_by_identity[identity] = max(cpu_by_identity.get(identity, 0), own)
                    rss += proc.memory_info().rss
                except psutil.NoSuchProcess:
                    continue
            facts.update(cpu_seconds=max(facts["cpu_seconds"], live_inclusive, sum(cpu_by_identity.values())),
                         wall_seconds=tick-started,
                         peak_rss_bytes=max(facts["peak_rss_bytes"], rss))
            cpu_hit = facts["cpu_seconds"] >= cpu_limit
            first_cpu_hit = cpu_hit and "budget_exhausted" not in facts
            if cpu_hit:
                facts["budget_exhausted"] = "cpu"
            if first_cpu_hit or tick - previous_save >= .025:
                _save(ctl, "usage.json", facts, durable=first_cpu_hit)
                previous_save = tick
            if cpu_hit or (ctl / "kill").exists() or tick >= deadline + 30:
                _signal_owned_group(child.pid, signal.SIGKILL)
            elif (ctl / "pause").exists() or tick >= deadline:
                if not sent_stop:
                    owner["pause_requested_monotonic_ns"] = time.monotonic_ns()
                if not sent_stop or not paused:
                    _signal_owned_group(child.pid, signal.SIGSTOP)
                if sent_stop and not paused:
                    try:
                        paused = all(proc.status() == psutil.STATUS_STOPPED for proc in members)
                    except psutil.NoSuchProcess:
                        paused = False
                    if paused:
                        owner["confirmed_monotonic_ns"] = time.monotonic_ns()
                        owner["confirmed_at_ms"] = time.time_ns() // 1_000_000
                        _save(ctl, "state.json", dict(phase="paused", publications_ready=False, **owner))
                        _publication_drain(watch, final=True)
                        _save(ctl, "state.json", dict(phase="paused", publications_ready=True, **owner))
                sent_stop = True
            time.sleep(.005 if sent_stop and not paused else .010)

        # Preserve the instant the group was observed stopped, separate from the
        # time needed to drain filesystem notifications for that frozen directory.
        owner.setdefault("confirmed_monotonic_ns", time.monotonic_ns())
        owner.setdefault("confirmed_at_ms", time.time_ns() // 1_000_000)
        _, status, ru = os.wait4(child.pid, 0)
        child.returncode = os.waitstatus_to_exitcode(status)
        # wait4 accounts the direct solver and descendants it waited for; sampled
        # lifetimes also include observed orphaned descendants. Never add both totals.
        facts["cpu_seconds"] = max(facts["cpu_seconds"], ru.ru_utime + ru.ru_stime)
        facts["wall_seconds"] = time.monotonic() - started
        if facts["cpu_seconds"] >= cpu_limit:
            facts["budget_exhausted"] = "cpu"
        rss_bytes = ru.ru_maxrss if sys.platform == "darwin" else ru.ru_maxrss * 1024
        facts["peak_rss_bytes"] = max(facts["peak_rss_bytes"], rss_bytes)
        _save(ctl, "usage.json", facts)
        terminal = dict(phase="done", returncode=child.returncode, **owner)
        _save(ctl, "state.json", dict(publications_ready=False, **terminal))
        if not paused:
            _publication_drain(watch, final=True)
        watch.close()
        watch = None
        _save(ctl, "state.json", dict(publications_ready=True, **terminal))
    except BaseException as exc:
        # A failed observer cannot certify a complete output boundary. Preserve
        # its actual cause even after cleanup, including if the controller died.
        failure = dict(phase="failed", error=str(exc), cleanup_confirmed=False, **owner)
        _save(ctl, "state.json", failure)
        if child is not None and child.returncode is None:
            _signal_owned_group(child.pid, signal.SIGKILL)
            until = time.monotonic() + 5
            while _group(child.pid):
                if time.monotonic() >= until:
                    return  # preserve the original error and outstanding cleanup obligation
                time.sleep(.01)
            child.wait()
        # No child was started, or the owning broker proved the group stopped
        # before reaping its leader. A future kill() must never signal this PID.
        _save(ctl, "state.json", dict(failure, cleanup_confirmed=True))
    finally:
        if watch is not None:
            watch.close()
        lease.close()


class LocalProcessBackend:
    """Trusted development only: no filesystem/network isolation or containment of setsid()."""

    def _state(self, folder: Path):
        ctl = folder / ".local"
        try:
            record = _read(ctl, "state.json")
        except FileNotFoundError as exc:
            raise BackendError("attempt launch not yet acknowledged") from exc
        if record["phase"] == "failed":
            raise BackendError(record["error"])
        if record["phase"] != "done":
            try:
                proc = psutil.Process(record["broker_pid"])
                if proc.create_time() == record["broker_birth"] and proc.status() != psutil.STATUS_ZOMBIE:
                    return record
            except psutil.NoSuchProcess:
                pass
            # The broker may have completed between the read and the identity check.
            record = _read(ctl, "state.json")
            if record["phase"] != "done":
                raise BackendError("lost local broker; refusing to control an unverified process group")
        return record

    def launch(self, attempt_dir: Path, argv: list[str], env: dict[str, str]) -> None:
        folder = Path(attempt_dir).resolve(strict=True)
        ctl = folder / ".local"
        ctl.mkdir(mode=0o700, exist_ok=True)
        request = {"argv": list(argv), "env": dict(env)}
        if not argv or not all(isinstance(v, str) for v in argv):
            raise ValueError("expected a nonempty argv")
        # Persist intent first. If the caller dies around spawning, either broker
        # can win the lease, but a solver starts at most once for the same intent.
        with (ctl / "launch.lock").open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if (ctl / "request.json").exists():
                if _read(ctl, "request.json") != request:
                    raise BackendError("different launch request for existing attempt")
            else:
                _save(ctl, "request.json", request)
            if not (ctl / "state.json").exists():
                broker = subprocess.Popen(
                    [sys.executable, "-IB", str(Path(__file__).resolve()), str(folder)],
                    start_new_session=True, close_fds=True, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                threading.Thread(target=broker.wait, daemon=True).start()
            until = time.monotonic() + 5
            while time.monotonic() < until:
                if (ctl / "state.json").exists() and self._state(folder)["phase"] != "starting":
                    return
                time.sleep(.005)
            raise BackendError("local broker failed to acknowledge launch")

    def poll(self, attempt_dir: Path) -> int | None:
        state = self._state(attempt_dir)
        return state["returncode"] if state["phase"] == "done" else None

    def pause(self, attempt_dir: Path) -> None:
        if self._state(attempt_dir)["phase"] not in ("done", "paused"):
            (attempt_dir / ".local/pause").touch(exist_ok=True)

    def confirm_paused(self, attempt_dir: Path) -> bool:
        return self._state(attempt_dir)["phase"] in ("done", "paused")

    def kill(self, attempt_dir: Path) -> None:
        ctl = attempt_dir / ".local"
        until = time.monotonic() + 5
        while time.monotonic() < until:
            record = _read(ctl, "state.json")
            if record["phase"] == "failed":
                if record.get("cleanup_confirmed"):
                    return  # the original broker verified cleanup
                time.sleep(.01)
                continue
            state = self._state(attempt_dir)
            if state["phase"] == "done" and state["publications_ready"]:
                return
            if state["phase"] != "done":
                (ctl / "kill").touch(exist_ok=True)
            time.sleep(.01)
        raise BackendError("could not confirm local process group termination")

    def usage(self, attempt_dir: Path) -> dict:
        state = self._state(attempt_dir)
        try:
            facts = _read(attempt_dir / ".local", "usage.json")
        except FileNotFoundError:
            facts = {"cpu_seconds": 0.0, "wall_seconds": 0.0, "peak_rss_bytes": 0}
        for field in ("pause_requested_monotonic_ns", "confirmed_monotonic_ns", "confirmed_at_ms"):
            if field in state:
                facts[field] = state[field]
        return facts

    def read_candidate(self, attempt_dir: Path, relative: str, max_bytes: int):
        return _publication().capture(attempt_dir, relative, max_bytes)

    def snapshot_diagnostics(self, attempt_dir: Path) -> list[dict]:
        mode = json.loads((attempt_dir / "manifest.json").read_bytes())["protocol"]["mode"]
        pub = _publication()
        return pub.ignored_entries(attempt_dir, mode, pub.published_names(attempt_dir, mode))

    def snapshot_rejections(self, attempt_dir: Path) -> list[str]:
        return _publication().directory_rejections(attempt_dir)

    def snapshot(self, attempt_dir: Path, mode: str) -> list[str]:
        # Once the process group is frozen/exited, require the observer's
        # completion fence. While running, return its currently durable prefix.
        until = time.monotonic() + 5
        while not self._state(attempt_dir).get("publications_ready", True):
            if time.monotonic() >= until:
                raise BackendError("publication observer did not finish its frozen snapshot")
            time.sleep(.002)
        return _publication().published_names(attempt_dir, mode)


if __name__ == "__main__":
    _supervise(Path(sys.argv[1]))
