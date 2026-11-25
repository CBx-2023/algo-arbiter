"""Typed specifications, status models, and security validators for lab.sandbox."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

DEFAULT_SOLVER_IMAGE = "sapper-lab-solver:v1"
SOLVER_UID = 10001
SOLVER_GID = 10001

TerminationReason = Literal[
    "exited",
    "wall_limit",
    "cpu_limit",
    "memory_limit",
    "output_limit",
    "killed",
    "paused",
]


class SandboxError(RuntimeError):
    """Base error for sandbox operations."""


class SandboxSecurityError(SandboxError):
    """Raised when a SandboxSpec violates isolation or path boundaries."""


def validate_resource_relpath(relpath: str) -> Path:
    """Validate `/input/resources/<path>` per d2v3-schema.md §12.

    Relative path, no leading `/`, no segment starting with `.`, no `..`,
    no empty segments, at most 16 segments.
    """
    if not isinstance(relpath, str) or not relpath:
        raise SandboxSecurityError("resource path must be a non-empty string")
    if relpath.startswith("/") or "\\" in relpath or "\x00" in relpath:
        raise SandboxSecurityError(f"illegal resource path: {relpath!r}")
    parts = relpath.split("/")
    if len(parts) > 16:
        raise SandboxSecurityError(f"resource path exceeds 16 segments: {relpath!r}")
    for seg in parts:
        if not seg or seg.startswith(".") or seg == "..":
            raise SandboxSecurityError(f"illegal resource path segment {seg!r} in {relpath!r}")
    return Path(*parts)


def _check_not_forbidden_host_path(path: Path, *, field_name: str, forbidden_roots: tuple[Path, ...]) -> None:
    resolved = path.resolve()
    name_str = str(resolved)
    if name_str.endswith("docker.sock") or "/.docker/" in name_str:
        raise SandboxSecurityError(f"{field_name} must not reference Docker socket/config: {resolved}")
    home = Path.home().resolve()
    if resolved == home:
        raise SandboxSecurityError(f"{field_name} must not mount host home directory: {resolved}")
    for root in forbidden_roots:
        f_res = root.resolve()
        if resolved == f_res or f_res in resolved.parents or resolved in f_res.parents:
            raise SandboxSecurityError(f"{field_name} overlaps forbidden L0 path {f_res}: {resolved}")


@dataclass(frozen=True)
class SandboxSpec:
    """Declarative specification for launching one isolated solver container."""

    entry: list[str]
    input_instance_path: Path
    input_rules_path: Path
    output_dir: Path
    params: dict[str, Any] = field(default_factory=dict)
    resources: dict[str, Path] = field(default_factory=dict)
    solver_bundle_dir: Path | None = None
    image: str = DEFAULT_SOLVER_IMAGE
    cpu_seconds: float | None = None
    wall_seconds: float | None = None
    memory_bytes: int = 512 * 1024 * 1024
    cpus: float = 1.0
    work_bytes: int = 64 * 1024 * 1024
    output_bytes: int = 64 * 1024 * 1024
    max_single_file_bytes: int | None = None
    tmp_bytes: int = 16 * 1024 * 1024
    pids_limit: int = 64
    env: dict[str, str] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    auto_enforce: bool = True
    on_budget_exceeded: Literal["pause", "kill"] = "kill"
    poll_interval_s: float = 0.025
    forbidden_l0_roots: tuple[Path, ...] = ()
    docker_socket: str | None = None

    def validate(self) -> None:
        if not self.entry or not all(isinstance(a, str) and a for a in self.entry):
            raise SandboxSecurityError("entry must be a non-empty list of non-empty strings (argv)")
        if not self.image or not isinstance(self.image, str):
            raise SandboxError("image must be a non-empty string")
        if self.cpus <= 0:
            raise SandboxError("cpus must be > 0")
        if self.memory_bytes < 4 * 1024 * 1024:
            raise SandboxError("memory_bytes must be >= 4 MiB")
        if self.work_bytes < 1024 * 1024:
            raise SandboxError("work_bytes must be >= 1 MiB")
        if self.output_bytes < 4096:
            raise SandboxError("output_bytes must be >= 4 KiB")
        if self.pids_limit < 4:
            raise SandboxError("pids_limit must be >= 4")
        if self.cpu_seconds is not None and self.cpu_seconds <= 0:
            raise SandboxError("cpu_seconds must be > 0 when set")
        if self.wall_seconds is not None and self.wall_seconds <= 0:
            raise SandboxError("wall_seconds must be > 0 when set")
        if self.poll_interval_s <= 0:
            raise SandboxError("poll_interval_s must be > 0")

        inst = Path(self.input_instance_path)
        rules = Path(self.input_rules_path)
        out = Path(self.output_dir)
        if not inst.is_file():
            raise SandboxError(f"input_instance_path does not exist or is not a file: {inst}")
        if not rules.is_file():
            raise SandboxError(f"input_rules_path does not exist or is not a file: {rules}")

        _check_not_forbidden_host_path(inst, field_name="input_instance_path", forbidden_roots=self.forbidden_l0_roots)
        _check_not_forbidden_host_path(rules, field_name="input_rules_path", forbidden_roots=self.forbidden_l0_roots)
        _check_not_forbidden_host_path(out, field_name="output_dir", forbidden_roots=self.forbidden_l0_roots)

        if self.solver_bundle_dir is not None:
            bundle = Path(self.solver_bundle_dir)
            if not bundle.is_dir():
                raise SandboxError(f"solver_bundle_dir is not a directory: {bundle}")
            _check_not_forbidden_host_path(
                bundle, field_name="solver_bundle_dir", forbidden_roots=self.forbidden_l0_roots
            )

        seen_rels: set[str] = set()
        for rel, src in self.resources.items():
            norm = str(validate_resource_relpath(rel))
            if norm in seen_rels:
                raise SandboxSecurityError(f"duplicate resource path: {norm!r}")
            seen_rels.add(norm)
            src_path = Path(src)
            if not src_path.is_file():
                raise SandboxError(f"resource {rel!r} does not exist or is not a file: {src_path}")
            _check_not_forbidden_host_path(
                src_path, field_name=f"resources[{rel!r}]", forbidden_roots=self.forbidden_l0_roots
            )


@dataclass(frozen=True)
class SandboxState:
    """Point-in-time lifecycle status of a sandboxed solver container."""

    container_id: str
    status: str
    running: bool
    paused: bool
    exit_code: int | None
    oom_killed: bool
    termination_reason: TerminationReason | None
    started_at_utc: str
    finished_at_utc: str | None
    elapsed_wall_s: float


@dataclass(frozen=True)
class ResourceUsage:
    """Authoritative host-side cgroup v2 resource measurements."""

    cpu_seconds: float
    user_cpu_seconds: float
    system_cpu_seconds: float
    throttled_seconds: float
    memory_current_bytes: int
    memory_peak_bytes: int
    memory_limit_bytes: int
    wall_seconds: float
    pids_current: int
    output_bytes: int
    oom_killed: bool
    samples: int
    source: str = "cgroup_v2_cpu_stat"


@dataclass(frozen=True)
class PauseRequest:
    """Record emitted when host issues cgroup freezer pause."""

    container_id: str
    requested_at_utc: str
    requested_mono: float
    already_stopped: bool


@dataclass(frozen=True)
class PauseConfirmation:
    """Record emitted once Docker confirms cgroup freeze (or prior exit)."""

    container_id: str
    requested_at_utc: str
    confirmed_at_utc: str
    latency_ms: float
    basis: Literal["cgroup_freezer", "already_exited"]
    paused: bool
    running: bool


@dataclass(frozen=True)
class SnapshotFile:
    """Metadata for one complete file captured by snapshot()."""

    relpath: str
    dest_path: Path
    size_bytes: int
    raw_sha256: str


@dataclass(frozen=True)
class SnapshotResult:
    """Deterministic snapshot of `/output` taken after freeze confirmation."""

    snapshot_id: str
    taken_at_utc: str
    dest_dir: Path
    container_paused: bool
    candidates: list[SnapshotFile]
    other_files: list[SnapshotFile]
    # Names refused because they were symlinks / non-regular files, or because `candidates` itself was not a real
    # directory. A non-empty list means the solver tampered with /output; the Runner should record it.
    rejected: tuple[str, ...] = ()
