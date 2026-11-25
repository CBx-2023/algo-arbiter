"""Data models, deterministic nbh derivation, and exceptions for ColabDevRunner."""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

# Fixed DNS-derived namespace UUID for sapper-lab Colab notebook hashes (nbh).
COLAB_NBH_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_DNS, "sapper-lab.colab.dev.runner.v1")

JobExecState = Literal[
    "pending",
    "authorized",
    "running",
    "completed",
    "failed",
    "cancelled",
    "expired",
]

VmLeaseState = Literal[
    "wal_pending",
    "allocating",
    "assigned",
    "unknown",
    "releasing",
    "released",
    "lost",
]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_utc_iso(value: str) -> datetime:
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def derive_nbh(job_id: str, attempt: int) -> uuid.UUID:
    """Derive deterministic Colab notebook_hash (nbh) from (job_id, attempt)."""
    if not job_id or not isinstance(job_id, str):
        raise ValueError("job_id must be a non-empty string")
    if not isinstance(attempt, int) or attempt < 1:
        raise ValueError("attempt must be an integer >= 1")
    return uuid.uuid5(COLAB_NBH_NAMESPACE, f"{job_id}:{attempt}")


class ColabRunnerError(RuntimeError):
    """Base error for ColabDevRunner."""


class GuardrailTrippedError(ColabRunnerError):
    """Raised when CU/concurrency/pause/circuit guardrails block allocation."""


class LeaseFencingError(ColabRunnerError):
    """Raised when another worker/reconciler holds the lease or reconciler lock."""


class VersionMismatchError(ColabRunnerError):
    """Raised when installed google-colab-cli does not match the pinned version."""


@dataclass(frozen=True)
class ReuseKey:
    """Canonical reuse key per DESIGN-v1.0 §8.2."""

    code_digest: str
    instance_digest: str
    rules_digest: str
    seed: int
    budget: dict[str, Any]
    env_fingerprint: str

    def canonical_hash(self) -> str:
        payload = {
            "code_digest": self.code_digest,
            "instance_digest": self.instance_digest,
            "rules_digest": self.rules_digest,
            "seed": self.seed,
            "budget": self.budget,
            "env_fingerprint": self.env_fingerprint,
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return "sha256:" + hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class LeaseSpec:
    """Requested Colab machine 4-tuple dimensions (nbh derived from job_id + attempt)."""

    variant: str = "DEFAULT"  # "DEFAULT" | "GPU" | "TPU"
    accelerator: str = "NONE"  # "NONE" | "T4" | "L4" | "A100" | ...
    shape: str = "STANDARD"  # "STANDARD" | "HIGH_RAM"


@dataclass(frozen=True)
class JobSpec:
    """Registration payload for a development job attempt."""

    job_id: str
    attempt: int
    reuse_key: ReuseKey
    deadline_utc: str
    budget_cu_reserve: float = 0.25
    lease_spec: LeaseSpec = field(default_factory=LeaseSpec)
    authorized: bool = True


@dataclass(frozen=True)
class JobRecord:
    """Persisted host-side execution state (separate from vm_leases)."""

    job_id: str
    attempt: int
    reuse_key_hash: str
    exec_state: JobExecState
    authorized: bool
    deadline_utc: str
    budget_cu_reserve: float
    result: dict[str, Any] | None
    late_results: list[dict[str, Any]]
    created_at_utc: str
    updated_at_utc: str


@dataclass(frozen=True)
class LeaseRecord:
    """Persisted VM lease state (separate from jobs)."""

    lease_id: str
    job_id: str
    attempt: int
    nbh: str
    variant: str
    accelerator: str
    shape: str
    vm_state: VmLeaseState
    endpoint: str | None
    proxy_url: str | None
    proxy_token: str | None
    proxy_token_expires_at_utc: str | None
    owner_token: str
    owner_heartbeat_utc: str
    created_at_utc: str
    updated_at_utc: str


@dataclass(frozen=True)
class RemoteAssignment:
    """Normalized assignment view returned by Client.assign() / list_assignments()."""

    endpoint: str
    variant: str
    accelerator: str
    shape: str
    proxy_url: str
    proxy_token: str
    token_expires_at_utc: str


@dataclass(frozen=True)
class CcuStatus:
    """Account compute-unit snapshot from Colab backend."""

    balance_cu: float
    consumption_rate_hourly: float
    assignments_count: int
    observed_at_utc: str = field(default_factory=utc_now_iso)


@dataclass(frozen=True)
class GuardrailConfig:
    """Safety limits enforced before every allocation and retry."""

    max_concurrent_vms: int = 1
    per_job_reserve_cu: float = 0.25
    min_balance_floor_cu: float = 10.0
    max_session_cu_cap: float = 2.0
    max_consecutive_transport_failures: int = 5
    assign_max_retries: int = 3
    assign_retry_backoff_s: float = 1.5
    unassign_verify_timeout_s: float = 30.0
    unassign_poll_interval_s: float = 1.0
    reconciler_lock_ttl_s: float = 30.0


@dataclass(frozen=True)
class ShardSpec:
    """Single executable Python shard submitted to a leased Colab runtime."""

    shard_id: str
    code: str
    timeout_s: float = 60.0


@dataclass(frozen=True)
class ExecutionResult:
    """Outcome of running shards on a leased Colab VM."""

    job_id: str
    attempt: int
    lease_id: str
    endpoint: str
    exec_state: JobExecState
    shard_outputs: dict[str, dict[str, Any]]
    late_rejected: bool = False


@dataclass(frozen=True)
class ReconcileReport:
    """Summary of one reconciliation pass (strictly read-only wrt allocation)."""

    reconciler_id: str
    acquired_lock: bool
    live_remote_endpoints: list[str]
    matched_leases: list[str]
    reclaimed_leases: list[str]
    unknown_leases: list[str]
    foreign_endpoints: list[str]
    allocation_paused: bool
    assign_calls_attempted: int = 0
