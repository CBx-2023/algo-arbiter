"""Host-side solver sandbox lifecycle, cgroup v2 metering, freezing, and snapshots."""
from __future__ import annotations

import errno
import hashlib
import stat
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .docker_api import DockerClient, DockerError
from .spec import (
    DEFAULT_SOLVER_IMAGE,
    SOLVER_GID,
    SOLVER_UID,
    PauseConfirmation,
    PauseRequest,
    ResourceUsage,
    SandboxError,
    SandboxSpec,
    SandboxState,
    SnapshotFile,
    SnapshotResult,
    TerminationReason,
    validate_resource_relpath,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _sha256_file(path: Path) -> tuple[int, str]:
    h = hashlib.sha256()
    total = 0
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            total += len(chunk)
            h.update(chunk)
    return total, "sha256:" + h.hexdigest()


def _dir_size_bytes(root: Path) -> int:
    total = 0
    if not root.exists():
        return 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for fname in filenames:
            p = Path(dirpath) / fname
            try:
                if not p.is_symlink():
                    total += p.stat().st_size
            except OSError:
                continue
    return total



# --- host-side reads of solver-written output never follow symlinks (WP2b) -------------------------------------
# /output is a host directory bind-mounted read-write into the untrusted container. A solver can replace
# `candidates` (or any file) with a symlink to an absolute HOST path; resolving it on the host would copy host files
# into the trusted side. Every read therefore goes through O_NOFOLLOW directory fds and fstat(S_ISREG).
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)


def _open_dir_nofollow(name: str | Path, dir_fd: int | None = None) -> int | None:
    try:
        return os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.ENOENT, errno.EMLINK):
            return None
        raise


def _read_regular_nofollow(dir_fd: int, name: str, limit: int | None = None) -> bytes | None:
    """Read one regular file relative to dir_fd without following links; None if it is not a regular file."""
    try:
        fd = os.open(name, _FILE_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOENT, errno.EISDIR, errno.ENXIO, errno.EMLINK):
            return None
        raise
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks, total = [], 0
        while True:
            b = os.read(fd, 1 << 16)
            if not b:
                break
            total += len(b)
            if limit is not None and total > limit:
                raise SandboxError(f"output file {name!r} exceeds {limit} bytes")
            chunks.append(b)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _scan_regular(dir_fd: int) -> tuple[list[str], list[str]]:
    """(complete regular file names sorted by bytes, rejected names) in the directory behind dir_fd."""
    ok, bad = [], []
    with os.scandir(dir_fd) as it:
        for e in it:
            if not _is_complete_output_name(e.name):
                continue
            if e.is_symlink() or not e.is_file(follow_symlinks=False):
                bad.append(e.name)
            else:
                ok.append(e.name)
    ok.sort(key=lambda n: n.encode("utf-8")); bad.sort(key=lambda n: n.encode("utf-8"))
    return ok, bad

def _is_complete_output_name(name: str) -> bool:
    """Filter out hidden temp files (`.` prefix) and `.tmp` files per §9.2."""
    return bool(name) and not name.startswith(".") and not name.endswith(".tmp")


def _stage_single_input(spec: SandboxSpec) -> Path:
    """Create a private host staging directory holding ONLY this single instance."""
    staging_root = Path(tempfile.mkdtemp(prefix="sapper-sandbox-in-"))
    os.chmod(staging_root, 0o755)
    try:
        shutil.copyfile(spec.input_instance_path, staging_root / "instance.json")
        shutil.copyfile(spec.input_rules_path, staging_root / "rules.json")
        params_bytes = json.dumps(spec.params, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
        (staging_root / "params.json").write_bytes(params_bytes)

        if spec.resources:
            res_root = staging_root / "resources"
            res_root.mkdir(mode=0o755, parents=True, exist_ok=True)
            for rel, src in spec.resources.items():
                rel_path = validate_resource_relpath(rel)
                dst = res_root / rel_path
                dst.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                os.chmod(dst, 0o444)

        for f in (staging_root / "instance.json", staging_root / "rules.json", staging_root / "params.json"):
            os.chmod(f, 0o444)
        return staging_root
    except Exception:
        shutil.rmtree(staging_root, ignore_errors=True)
        raise


def _prepare_output_dir(output_dir: Path) -> Path:
    """Ensure output_dir and output_dir/candidates exist and are writable by UID 10001."""
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    cand_dir = output_dir / "candidates"
    cand_dir.mkdir(parents=True, exist_ok=True)
    # On macOS Docker Desktop VirtioFS, UID 10001 maps to non-owner unless mode permits write.
    os.chmod(output_dir, 0o777)
    os.chmod(cand_dir, 0o777)
    return output_dir


def build_solver_image(tag: str = DEFAULT_SOLVER_IMAGE, dockerfile_dir: Path | None = None) -> str:
    """Build the hardened solver image and return its image ID."""
    if dockerfile_dir is None:
        # Repo layout: <repo>/lab/sandbox/runtime.py -> <repo>/sandbox
        dockerfile_dir = Path(__file__).resolve().parents[2] / "sandbox"
    dockerfile = dockerfile_dir / "Dockerfile"
    if not dockerfile.is_file():
        raise SandboxError(f"Dockerfile not found at {dockerfile}")
    subprocess.run(
        ["docker", "build", "-t", tag, "-f", str(dockerfile), str(dockerfile_dir)],
        check=True,
        capture_output=True,
        text=True,
    )
    client = DockerClient()
    return str(client.inspect_image(tag)["Id"])


_BUILD_LOCK = threading.Lock()
_IMAGE_IDS: dict[str, str] = {}   # tag or id -> id, for the default client only


def ensure_solver_image(tag: str = DEFAULT_SOLVER_IMAGE, client: DockerClient | None = None) -> str:
    """Return the existing image ID; build the solver image only if the tag is genuinely absent (HTTP 404).

    Any other Docker error (a transient 500, a timeout) propagates and becomes the attempt's infra_failure: it must
    never rebuild and so mutate the evaluation environment in the middle of a study (MVP real-1, D-015). An image ID
    (``sha256:...``) is never "built". Builds are serialized within the process.
    """
    if client is None and tag in _IMAGE_IDS:     # resolved once per process: no inspect after the seal (D-017)
        return _IMAGE_IDS[tag]
    cli = client or DockerClient()
    try:
        image_id = str(cli.inspect_image(tag)["Id"])
        if client is None:
            _IMAGE_IDS[tag] = _IMAGE_IDS[image_id] = image_id
        return image_id
    except DockerError as exc:
        if exc.status != 404 or tag.startswith("sha256:"):
            raise
    with _BUILD_LOCK:
        try:                                    # another worker may have built it while we waited
            return str(cli.inspect_image(tag)["Id"])
        except DockerError as exc:
            if exc.status != 404:
                raise
        return build_solver_image(tag=tag)


class SandboxHandle:
    """Live controller for a single isolated solver container."""

    def __init__(
        self,
        *,
        spec: SandboxSpec,
        client: DockerClient,
        container_id: str,
        image_id: str,
        staging_input_dir: Path,
        output_dir: Path,
        started_at_utc: str,
        started_mono: float,
    ):
        self.spec = spec
        self._client = client
        self.container_id = container_id
        self.image_id = image_id
        self._staging_input_dir = staging_input_dir
        self.output_dir = output_dir
        self._started_at_utc = started_at_utc
        self._started_mono = started_mono

        self._lock = threading.Lock()
        self._stop_monitor = threading.Event()
        self._removed = False

        # Monotonic cgroup v2 usage cache (survives natural container exit)
        self._cpu_seconds: float = 0.0
        self._user_cpu_seconds: float = 0.0
        self._system_cpu_seconds: float = 0.0
        self._throttled_seconds: float = 0.0
        self._memory_current_bytes: int = 0
        self._memory_peak_bytes: int = 0
        self._memory_limit_bytes: int = spec.memory_bytes
        self._pids_current: int = 0
        self._output_bytes: int = 0
        self._samples: int = 0

        # Lifecycle state
        self._status: str = "running"
        self._running: bool = True
        self._paused: bool = False
        self._exit_code: int | None = None
        self._oom_killed: bool = False
        self._termination_reason: TerminationReason | None = None
        self._finished_at_utc: str | None = None
        self._finished_mono: float | None = None
        self._frozen_mono: float | None = None
        self._pause_request: PauseRequest | None = None
        self._pause_confirmation: PauseConfirmation | None = None
        self._internal_prekill_pause: bool = False
        self._cached_logs: tuple[bytes, bytes] | None = None

        # Initial sample immediately after start
        self._sample_once()

        self._monitor_thread = threading.Thread(
            target=self._monitor_loop,
            name=f"sandbox-mon-{container_id[:12]}",
            daemon=True,
        )
        self._monitor_thread.start()

    def __enter__(self) -> "SandboxHandle":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            self.kill(force=True, remove=True)
        except Exception:
            pass

    def _update_from_stats(self, stats: dict[str, Any]) -> None:
        cpu_usage = (stats.get("cpu_stats") or {}).get("cpu_usage") or {}
        total_ns = int(cpu_usage.get("total_usage") or 0)
        user_ns = int(cpu_usage.get("usage_in_usermode") or 0)
        sys_ns = int(cpu_usage.get("usage_in_kernelmode") or 0)
        throttled_ns = int(((stats.get("cpu_stats") or {}).get("throttling_data") or {}).get("throttled_time") or 0)

        mem_stats = stats.get("memory_stats") or {}
        mem_cur = int(mem_stats.get("usage") or 0)
        mem_max = int(mem_stats.get("max_usage") or 0)
        mem_lim = int(mem_stats.get("limit") or self.spec.memory_bytes)
        pids_cur = int((stats.get("pids_stats") or {}).get("current") or 0)

        with self._lock:
            if total_ns > 0:
                self._cpu_seconds = max(self._cpu_seconds, total_ns / 1e9)
                self._user_cpu_seconds = max(self._user_cpu_seconds, user_ns / 1e9)
                self._system_cpu_seconds = max(self._system_cpu_seconds, sys_ns / 1e9)
                self._throttled_seconds = max(self._throttled_seconds, throttled_ns / 1e9)
                self._samples += 1
            if mem_cur > 0:
                self._memory_current_bytes = mem_cur
                self._memory_peak_bytes = max(self._memory_peak_bytes, mem_cur, mem_max)
            if mem_lim > 0:
                self._memory_limit_bytes = mem_lim
            self._pids_current = pids_cur

    def _update_from_inspect(self, insp: dict[str, Any]) -> bool:
        st = insp.get("State") or {}
        running = bool(st.get("Running", False))
        paused = bool(st.get("Paused", False))
        status = str(st.get("Status") or "unknown")
        oom = bool(st.get("OOMKilled", False))
        exit_code = int(st["ExitCode"]) if (not running and "ExitCode" in st) else None

        with self._lock:
            self._status = status
            self._running = running
            self._paused = paused
            if oom:
                self._oom_killed = True
            if not running:
                self._exit_code = exit_code
                if self._finished_mono is None:
                    self._finished_mono = time.monotonic()
                    self._finished_at_utc = _utc_now_iso()
                if self._termination_reason is None:
                    if oom:
                        self._termination_reason = "memory_limit"
                    else:
                        self._termination_reason = "exited"
        return running

    def _sample_once(self) -> bool:
        """Read container state, cgroup v2 stats, and output size."""
        with self._lock:
            if self._removed:
                return False
        try:
            insp = self._client.inspect_container(self.container_id)
        except DockerError:
            return False

        running = self._update_from_inspect(insp)
        if running:
            try:
                stats = self._client.stats_oneshot(self.container_id)
                self._update_from_stats(stats)
            except DockerError:
                pass
        out_bytes = _dir_size_bytes(self.output_dir)
        with self._lock:
            self._output_bytes = out_bytes
        return running

    def _enforce_budgets(self) -> None:
        if not self.spec.auto_enforce:
            return
        now = time.monotonic()
        with self._lock:
            if not self._running or self._paused or self._termination_reason is not None:
                return
            wall_s = now - self._started_mono
            cpu_s = self._cpu_seconds
            out_b = self._output_bytes

        reason: TerminationReason | None = None
        if self.spec.wall_seconds is not None and wall_s >= self.spec.wall_seconds:
            reason = "wall_limit"
        elif self.spec.cpu_seconds is not None and cpu_s >= self.spec.cpu_seconds:
            reason = "cpu_limit"
        elif out_b > self.spec.output_bytes:
            reason = "output_limit"

        if reason is None:
            return

        with self._lock:
            if self._termination_reason is not None:
                return
            self._termination_reason = reason

        if self.spec.on_budget_exceeded == "pause":
            try:
                self.pause()
                self.confirm_paused(timeout_s=5.0)
            except SandboxError:
                pass
        else:
            # Pause briefly to capture authoritative frozen cgroup cpu.stat before kill.
            # Mark internal_prekill_pause so wait()/poll() do not mistake this brief pause
            # for an intentional user/budget pause.
            with self._lock:
                self._internal_prekill_pause = True
            try:
                try:
                    self._client.pause_container(self.container_id)
                    stats = self._client.stats_oneshot(self.container_id)
                    self._update_from_stats(stats)
                except DockerError:
                    pass
                try:
                    self._client.unpause_container(self.container_id)
                except DockerError:
                    pass
                try:
                    self._client.kill_container(self.container_id, signal="SIGKILL")
                except DockerError:
                    pass
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    if not self._sample_once():
                        break
                    time.sleep(0.01)
            finally:
                with self._lock:
                    self._internal_prekill_pause = False

    def _monitor_loop(self) -> None:
        while not self._stop_monitor.is_set():
            running = self._sample_once()
            if not running:
                break
            self._enforce_budgets()
            self._stop_monitor.wait(self.spec.poll_interval_s)

    def _active_end_mono(self) -> float:
        """Return monotonic timestamp when solver execution stopped (exit, freeze, or now)."""
        if self._frozen_mono is not None and self._finished_mono is not None:
            return min(self._frozen_mono, self._finished_mono)
        if self._finished_mono is not None:
            return self._finished_mono
        if self._frozen_mono is not None:
            return self._frozen_mono
        return time.monotonic()

    def poll(self) -> SandboxState:
        """Query current lifecycle status of the sandbox."""
        self._sample_once()
        with self._lock:
            end_mono = self._active_end_mono()
            return SandboxState(
                container_id=self.container_id,
                status=self._status,
                running=self._running,
                paused=self._paused,
                exit_code=self._exit_code,
                oom_killed=self._oom_killed,
                termination_reason=self._termination_reason,
                started_at_utc=self._started_at_utc,
                finished_at_utc=self._finished_at_utc,
                elapsed_wall_s=max(0.0, end_mono - self._started_mono),
            )

    def wait(self, timeout_s: float | None = None) -> SandboxState:
        """Block until the container exits or is intentionally paused (e.g. budget pause)."""
        deadline = (time.monotonic() + timeout_s) if timeout_s is not None else None
        while True:
            st = self.poll()
            with self._lock:
                intentional_pause = st.paused and not self._internal_prekill_pause and self._pause_confirmation is not None
            if not st.running or intentional_pause:
                return st
            if deadline is not None and time.monotonic() >= deadline:
                return st
            time.sleep(min(self.spec.poll_interval_s, 0.05))

    def pause(self) -> PauseRequest:
        """Freeze the entire container process tree via cgroup v2 freezer."""
        with self._lock:
            if self._pause_request is not None:
                return self._pause_request
            req_utc = _utc_now_iso()
            req_mono = time.monotonic()

        already_stopped = False
        try:
            self._client.pause_container(self.container_id)
        except DockerError as exc:
            # 409 means container is not running (already exited) or already paused.
            if exc.status == 409:
                insp = self._client.inspect_container(self.container_id)
                running = self._update_from_inspect(insp)
                already_stopped = not running
            else:
                raise SandboxError(f"failed to pause container {self.container_id}: {exc}") from exc

        req = PauseRequest(
            container_id=self.container_id,
            requested_at_utc=req_utc,
            requested_mono=req_mono,
            already_stopped=already_stopped,
        )
        with self._lock:
            self._pause_request = req
            if not already_stopped and self._termination_reason is None:
                self._termination_reason = "paused"
        return req

    def confirm_paused(self, timeout_s: float = 10.0) -> PauseConfirmation:
        """Confirm container process tree is frozen (or exited) and record latency."""
        with self._lock:
            if self._pause_confirmation is not None:
                return self._pause_confirmation
            req = self._pause_request
        if req is None:
            req = self.pause()

        deadline = time.monotonic() + timeout_s
        while True:
            insp = self._client.inspect_container(self.container_id)
            running = self._update_from_inspect(insp)
            st = insp.get("State") or {}
            paused = bool(st.get("Paused", False))

            if paused or not running:
                conf_mono = time.monotonic()
                conf_utc = _utc_now_iso()
                # Ensure causal non-negative ordering even if wall clock stepped.
                if conf_utc < req.requested_at_utc:
                    conf_utc = req.requested_at_utc
                if paused:
                    try:
                        frozen_stats = self._client.stats_oneshot(self.container_id)
                        self._update_from_stats(frozen_stats)
                    except DockerError:
                        pass
                conf = PauseConfirmation(
                    container_id=self.container_id,
                    requested_at_utc=req.requested_at_utc,
                    confirmed_at_utc=conf_utc,
                    latency_ms=max(0.0, (conf_mono - req.requested_mono) * 1000.0),
                    basis="cgroup_freezer" if paused else "already_exited",
                    paused=paused,
                    running=running,
                )
                with self._lock:
                    self._pause_confirmation = conf
                    if paused and self._frozen_mono is None:
                        self._frozen_mono = conf_mono
                return conf

            if time.monotonic() >= deadline:
                raise SandboxError(
                    f"timed out after {timeout_s:.2f}s waiting for container {self.container_id} to pause"
                )
            time.sleep(0.002)

    def _candidate_dir_fd(self) -> tuple[int | None, int | None, list[str]]:
        """(root_fd, candidates_fd, rejected) opened without following symlinks; caller closes the fds."""
        root_fd = _open_dir_nofollow(self.output_dir)
        if root_fd is None:
            return None, None, ["."]
        cand_fd = _open_dir_nofollow("candidates", dir_fd=root_fd)
        rejected = []
        if cand_fd is None:
            try:
                os.stat("candidates", dir_fd=root_fd, follow_symlinks=False)
                rejected.append("candidates")          # exists but is not a real directory (e.g. a symlink)
            except FileNotFoundError:
                pass
        return root_fd, cand_fd, rejected

    def list_live_candidates(self) -> list[Path]:
        """Complete regular candidate files visible now in `/output/candidates/`, sorted by byte name.
        Symlinks and non-regular entries are never returned; if `candidates` itself is not a real directory, []."""
        root_fd, cand_fd, _ = self._candidate_dir_fd()
        try:
            if cand_fd is None:
                return []
            names, _bad = _scan_regular(cand_fd)
            return [self.output_dir / "candidates" / n for n in names]
        finally:
            for fd in (cand_fd, root_fd):
                if fd is not None:
                    os.close(fd)

    def read_candidate(self, name: str, limit: int | None = None) -> bytes | None:
        """Read one candidate by name, without following any symlink (use this instead of opening the Path)."""
        if "/" in name or not _is_complete_output_name(name):
            raise SandboxError(f"bad candidate name {name!r}")
        root_fd, cand_fd, _ = self._candidate_dir_fd()
        try:
            return None if cand_fd is None else _read_regular_nofollow(cand_fd, name, limit)
        finally:
            for fd in (cand_fd, root_fd):
                if fd is not None:
                    os.close(fd)

    def snapshot(self, dest_dir: Path, *, allow_live: bool = False) -> SnapshotResult:
        """Atomically copy complete output files into `dest_dir` in byte-sorted order."""
        st = self.poll()
        if st.running and not st.paused and not allow_live:
            raise SandboxError("snapshot() requires the container to be paused or exited (call pause + confirm_paused)")

        dest_dir = Path(dest_dir).resolve()
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_cands = dest_dir / "candidates"
        dest_cands.mkdir(parents=True, exist_ok=True)

        def _store(data: bytes, dst: Path) -> SnapshotFile:
            tmp = dst.parent / f".{dst.name}.{uuid.uuid4().hex[:8]}.tmp"
            with open(tmp, "wb") as fh:
                fh.write(data); fh.flush(); os.fsync(fh.fileno())
            os.replace(tmp, dst)
            return SnapshotFile(relpath=str(dst.relative_to(dest_dir)), dest_path=dst, size_bytes=len(data),
                                raw_sha256="sha256:" + hashlib.sha256(data).hexdigest())

        candidates: list[SnapshotFile] = []
        other_files: list[SnapshotFile] = []
        root_fd, cand_fd, rejected = self._candidate_dir_fd()
        try:
            if cand_fd is not None:
                names, bad = _scan_regular(cand_fd)
                rejected += [f"candidates/{n}" for n in bad]
                for n in names:
                    data = _read_regular_nofollow(cand_fd, n)
                    if data is None:                     # swapped between scan and open
                        rejected.append(f"candidates/{n}"); continue
                    candidates.append(_store(data, dest_cands / n))
            if root_fd is not None:
                names, bad = _scan_regular(root_fd)
                rejected += [n for n in bad if n != "candidates"]
                for n in names:
                    data = _read_regular_nofollow(root_fd, n)
                    if data is None:
                        rejected.append(n); continue
                    other_files.append(_store(data, dest_dir / n))
        finally:
            for fd in (cand_fd, root_fd):
                if fd is not None:
                    os.close(fd)

        return SnapshotResult(
            snapshot_id=f"snap-{uuid.uuid4().hex[:16]}",
            taken_at_utc=_utc_now_iso(),
            dest_dir=dest_dir,
            container_paused=st.paused,
            candidates=candidates,
            other_files=other_files,
            rejected=tuple(sorted(set(rejected))),
        )

    def read_logs(self, *, max_bytes: int = 65536) -> tuple[bytes, bytes]:
        """Return bounded (stdout, stderr) diagnostic logs."""
        with self._lock:
            if self._cached_logs is not None:
                out, err = self._cached_logs
                return out[:max_bytes], err[:max_bytes]
            if self._removed:
                return b"", b""
        try:
            out, err = self._client.container_logs(self.container_id)
            return out[:max_bytes], err[:max_bytes]
        except DockerError:
            return b"", b""

    def usage(self) -> ResourceUsage:
        """Return host-side cgroup v2 CPU, peak memory, and wall-clock measurements."""
        with self._lock:
            if not self._removed and self._running:
                should_sample = True
            else:
                should_sample = False
        if should_sample:
            self._sample_once()

        with self._lock:
            end_mono = self._active_end_mono()
            return ResourceUsage(
                cpu_seconds=self._cpu_seconds,
                user_cpu_seconds=self._user_cpu_seconds,
                system_cpu_seconds=self._system_cpu_seconds,
                throttled_seconds=self._throttled_seconds,
                memory_current_bytes=self._memory_current_bytes,
                memory_peak_bytes=self._memory_peak_bytes,
                memory_limit_bytes=self._memory_limit_bytes,
                wall_seconds=max(0.0, end_mono - self._started_mono),
                pids_current=self._pids_current,
                output_bytes=self._output_bytes,
                oom_killed=self._oom_killed,
                samples=self._samples,
            )

    def kill(self, *, force: bool = True, remove: bool = True) -> SandboxState:
        """Terminate container, cache logs/final stats, and clean up input staging."""
        self._stop_monitor.set()
        if self._monitor_thread.is_alive() and threading.current_thread() is not self._monitor_thread:
            self._monitor_thread.join(timeout=2.0)

        with self._lock:
            already_removed = self._removed

        if not already_removed:
            # Capture one last cgroup sample before killing if still alive.
            self._sample_once()
            with self._lock:
                was_running = self._running
                was_paused = self._paused
            if was_running:
                if was_paused:
                    try:
                        self._client.unpause_container(self.container_id)
                    except DockerError:
                        pass
                try:
                    self._client.kill_container(self.container_id, signal="SIGKILL" if force else "SIGTERM")
                except DockerError:
                    pass
                # Wait briefly for Docker state to settle to exited.
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    if not self._sample_once():
                        break
                    time.sleep(0.02)
                with self._lock:
                    if self._termination_reason is None:
                        self._termination_reason = "killed"
            try:
                self._cached_logs = self._client.container_logs(self.container_id)
            except DockerError:
                pass
            if remove:
                try:
                    self._client.remove_container(self.container_id, force=True, volumes=True)
                except DockerError:
                    pass
                with self._lock:
                    self._removed = True

        # Always delete host single-instance staging directory (keep output_dir for caller).
        shutil.rmtree(self._staging_input_dir, ignore_errors=True)

        with self._lock:
            end_mono = self._active_end_mono()
            return SandboxState(
                container_id=self.container_id,
                status="removed" if self._removed else self._status,
                running=False,
                paused=False,
                exit_code=self._exit_code,
                oom_killed=self._oom_killed,
                termination_reason=self._termination_reason,
                started_at_utc=self._started_at_utc,
                finished_at_utc=self._finished_at_utc or _utc_now_iso(),
                elapsed_wall_s=max(0.0, end_mono - self._started_mono),
            )


def launch(spec: SandboxSpec) -> SandboxHandle:
    """Validate `spec`, stage the single instance, and launch an isolated container."""
    spec.validate()
    client = DockerClient(socket_path=spec.docker_socket)
    image_id = ensure_solver_image(tag=spec.image, client=client)

    staging_input_dir = _stage_single_input(spec)
    output_dir = _prepare_output_dir(spec.output_dir)

    fsize = spec.max_single_file_bytes if spec.max_single_file_bytes is not None else spec.output_bytes
    mounts: list[dict[str, Any]] = [
        {
            "Type": "bind",
            "Source": str(staging_input_dir),
            "Target": "/input",
            "ReadOnly": True,
        },
        {
            "Type": "bind",
            "Source": str(output_dir),
            "Target": "/output",
            "ReadOnly": False,
        },
    ]
    if spec.solver_bundle_dir is not None:
        mounts.append(
            {
                "Type": "bind",
                "Source": str(Path(spec.solver_bundle_dir).resolve()),
                "Target": "/solver",
                "ReadOnly": True,
            }
        )

    tmpfs_cfg: dict[str, str] = {
        "/work": f"rw,nosuid,nodev,mode=1777,size={spec.work_bytes}",
        "/tmp": f"rw,noexec,nosuid,nodev,mode=1777,size={spec.tmp_bytes}",
    }

    env_map = {
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "HOME": "/work",
        "TMPDIR": "/tmp",
        **spec.env,
    }
    labels = {
        "sapper_lab.managed": "true",
        "sapper_lab.component": "wp2-sandbox",
        **spec.labels,
    }

    container_cfg: dict[str, Any] = {
        "Image": spec.image,
        "User": f"{SOLVER_UID}:{SOLVER_GID}",
        "WorkingDir": "/work",
        "Entrypoint": [spec.entry[0]],
        "Cmd": list(spec.entry[1:]),
        "Env": [f"{k}={v}" for k, v in env_map.items()],
        "Labels": labels,
        "NetworkDisabled": True,
        "AttachStdout": False,
        "AttachStderr": False,
        "Tty": False,
        "OpenStdin": False,
        "HostConfig": {
            "NetworkMode": "none",
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges:true"],
            "PidsLimit": spec.pids_limit,
            "Memory": spec.memory_bytes,
            "MemorySwap": spec.memory_bytes,
            "NanoCpus": int(spec.cpus * 1e9),
            "Ulimits": [
                {"Name": "fsize", "Soft": fsize, "Hard": fsize},
            ],
            "Tmpfs": tmpfs_cfg,
            "Mounts": mounts,
        },
    }

    cid: str | None = None
    try:
        cid = client.create_container(container_cfg)
        started_mono = time.monotonic()
        started_at_utc = _utc_now_iso()
        client.start_container(cid)
        return SandboxHandle(
            spec=spec,
            client=client,
            container_id=cid,
            image_id=image_id,
            staging_input_dir=staging_input_dir,
            output_dir=output_dir,
            started_at_utc=started_at_utc,
            started_mono=started_mono,
        )
    except Exception:
        if cid is not None:
            try:
                client.remove_container(cid, force=True, volumes=True)
            except DockerError:
                pass
        shutil.rmtree(staging_input_dir, ignore_errors=True)
        raise
