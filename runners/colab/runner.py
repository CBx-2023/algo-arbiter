"""ColabDevRunner minimal implementation conforming to DESIGN-v1.0 §8.2."""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from typing import Any, Callable

from .backend import ColabBackend, TransientTransportError
from .models import (
    CcuStatus,
    ColabRunnerError,
    ExecutionResult,
    GuardrailConfig,
    GuardrailTrippedError,
    JobRecord,
    JobSpec,
    LeaseFencingError,
    LeaseRecord,
    LeaseSpec,
    ReconcileReport,
    RemoteAssignment,
    ShardSpec,
    parse_utc_iso,
    utc_now,
    utc_now_iso,
)
from .store import ColabStateStore

ShardValidator = Callable[[ShardSpec, dict[str, Any]], bool]


def _default_shard_validator(_shard: ShardSpec, output: dict[str, Any]) -> bool:
    return output.get("status") == "ok"


def _payload_sha256(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


class ColabDevRunner:
    """Host-side coordinator for Colab development jobs with WAL, guardrails, and safe reconciliation."""

    def __init__(
        self,
        *,
        store: ColabStateStore,
        backend: ColabBackend,
        worker_id: str | None = None,
        guardrails: GuardrailConfig | None = None,
        readonly_probe: Any | None = None,
    ):
        self.store = store
        self.backend = backend
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:12]}"
        self.guardrails = guardrails or GuardrailConfig()
        self.readonly_probe = readonly_probe

    # ------------------------------------------------------------------
    # Guardrail / circuit breaker state helpers
    # ------------------------------------------------------------------
    def is_allocation_paused(self) -> bool:
        return self.store.get_meta("allocation_paused", "0") == "1"

    def is_circuit_open(self) -> bool:
        return self.store.get_meta("circuit_open", "0") == "1"

    def set_allocation_paused(self, paused: bool, reason: str = "") -> None:
        self.store.set_meta("allocation_paused", "1" if paused else "0")
        if reason:
            self.store.set_meta("allocation_pause_reason", reason)

    def reset_circuit(self) -> None:
        self.store.set_meta("circuit_open", "0")
        self.store.set_meta("consecutive_transport_failures", "0")

    def _record_transport_success(self) -> None:
        self.store.set_meta("consecutive_transport_failures", "0")

    def _record_transport_failure(self, err: str) -> None:
        cur = int(self.store.get_meta("consecutive_transport_failures", "0") or "0") + 1
        self.store.set_meta("consecutive_transport_failures", str(cur))
        self.store.set_meta("last_transport_error", err)
        if cur >= self.guardrails.max_consecutive_transport_failures:
            self.store.set_meta("circuit_open", "1")

    def _update_ccu_accounting(self, ccu: CcuStatus) -> float:
        """Track session CU spend from first observed balance and enforce cap."""
        base_str = self.store.get_meta("baseline_cu_balance")
        if base_str is None:
            self.store.set_meta("baseline_cu_balance", f"{ccu.balance_cu:.6f}")
            base = ccu.balance_cu
        else:
            base = float(base_str)
        spent = max(0.0, base - ccu.balance_cu)
        self.store.set_meta("last_cu_balance", f"{ccu.balance_cu:.6f}")
        self.store.set_meta("session_cu_spent", f"{spent:.6f}")
        return spent

    # ------------------------------------------------------------------
    # Public lifecycle API
    # ------------------------------------------------------------------
    def register_job(self, spec: JobSpec) -> JobRecord:
        return self.store.register_job(spec)

    def _check_allocation_preflight(
        self, job_id: str, attempt: int, lease_id: str | None = None
    ) -> CcuStatus:
        """Verify all §8.2 preconditions before EVERY assign() attempt or retry."""
        if self.is_allocation_paused():
            raise GuardrailTrippedError(
                f"new allocations paused ({self.store.get_meta('allocation_pause_reason', 'unknown_lease')})"
            )
        if self.is_circuit_open():
            raise GuardrailTrippedError("circuit breaker is open due to repeated transport failures")

        job = self.store.get_job(job_id, attempt)
        if job is None:
            raise ColabRunnerError(f"job ({job_id}, attempt={attempt}) is not registered")
        if not job.authorized or job.exec_state in ("cancelled", "expired", "completed", "failed"):
            raise GuardrailTrippedError(
                f"job ({job_id}, attempt={attempt}) not eligible for allocation: "
                f"authorized={job.authorized}, exec_state={job.exec_state}"
            )
        if utc_now() >= parse_utc_iso(job.deadline_utc):
            self.store.set_job_state(job_id, attempt, "expired", authorized=False)
            raise GuardrailTrippedError(
                f"job ({job_id}, attempt={attempt}) passed deadline {job.deadline_utc}"
            )

        if lease_id is not None:
            lease = self.store.get_lease(lease_id)
            if lease is None or lease.owner_token != self.worker_id:
                raise LeaseFencingError(f"worker {self.worker_id!r} is not the sole owner of lease {lease_id}")

        # Concurrency check across active managed leases excluding this lease itself.
        expected_lease_id = lease_id or f"lease-{job_id}-a{attempt}"
        active_other = [
            l
            for l in self.store.list_leases(active_only=True)
            if l.lease_id != expected_lease_id
            and l.vm_state in ("wal_pending", "allocating", "assigned", "unknown", "releasing")
        ]
        if len(active_other) >= self.guardrails.max_concurrent_vms:
            raise GuardrailTrippedError(
                f"max_concurrent_vms={self.guardrails.max_concurrent_vms} reached by {[l.lease_id for l in active_other]}"
            )

        # Query CU status with circuit-breaker accounting.
        try:
            ccu = self.backend.get_ccu_status()
            self._record_transport_success()
        except TransientTransportError as exc:
            self._record_transport_failure(str(exc))
            raise

        spent = self._update_ccu_accounting(ccu)
        reserve = max(job.budget_cu_reserve, self.guardrails.per_job_reserve_cu)
        if spent >= self.guardrails.max_session_cu_cap:
            raise GuardrailTrippedError(
                f"session CU cap reached: spent={spent:.4f} >= cap={self.guardrails.max_session_cu_cap:.4f}"
            )
        if ccu.balance_cu - reserve < self.guardrails.min_balance_floor_cu:
            raise GuardrailTrippedError(
                f"CU balance floor violation: balance={ccu.balance_cu:.2f}, reserve={reserve:.2f}, "
                f"floor={self.guardrails.min_balance_floor_cu:.2f}"
            )
        return ccu

    def ensure_lease(
        self,
        job_id: str,
        attempt: int,
        lease_spec: LeaseSpec,
        *,
        simulate_drop_receipt_once: bool = False,
    ) -> LeaseRecord:
        """WAL-first allocation via public Client.assign() with bounded SSL retry.

        If `simulate_drop_receipt_once=True`, performs the remote `assign()` call after
        writing the WAL (`vm_state='allocating'`), intentionally drops the returned
        receipt WITHOUT persisting `endpoint`, and raises `TransientTransportError`.
        This exercises the exact 'allocation succeeded on server, receipt lost locally'
        recovery path (§8.2).
        """
        existing = self.store.get_lease_for_job(job_id, attempt)
        if existing is not None and existing.vm_state == "assigned" and existing.endpoint is not None:
            if existing.owner_token != self.worker_id:
                raise LeaseFencingError(
                    f"lease {existing.lease_id} owned by {existing.owner_token!r}, not {self.worker_id!r}"
                )
            return existing

        # Gate allocation BEFORE writing a new WAL row so blocked/paused jobs never leave phantom leases.
        self._check_allocation_preflight(job_id, attempt, lease_id=existing.lease_id if existing else None)

        lease = self.store.prepare_lease_wal(
            job_id=job_id,
            attempt=attempt,
            lease_spec=lease_spec,
            owner_token=self.worker_id,
        )
        lease = self.store.mark_lease_allocating(lease.lease_id, self.worker_id)
        nbh_uuid = uuid.UUID(lease.nbh)
        dropped_once = False

        last_exc: Exception | None = None
        for retry_idx in range(self.guardrails.assign_max_retries + 1):
            # Re-check authorization, deadline, CU guardrails, and lease ownership BEFORE every retry.
            if retry_idx > 0:
                self._check_allocation_preflight(job_id, attempt, lease.lease_id)
            try:
                remote = self.backend.assign(
                    nbh_uuid,
                    variant=lease.variant,
                    accelerator=lease.accelerator,
                    shape=lease.shape,
                )
                self._record_transport_success()
                if simulate_drop_receipt_once and not dropped_once:
                    dropped_once = True
                    raise TransientTransportError(
                        "SIMULATED_LOST_RECEIPT: remote assign succeeded but response was dropped before WAL persist"
                    )
                return self.store.record_lease_assigned(
                    lease.lease_id,
                    owner_token=self.worker_id,
                    endpoint=remote.endpoint,
                    proxy_url=remote.proxy_url,
                    proxy_token=remote.proxy_token,
                    token_expires_at_utc=remote.token_expires_at_utc,
                )
            except TransientTransportError as exc:
                self._record_transport_failure(str(exc))
                last_exc = exc
                if simulate_drop_receipt_once and dropped_once:
                    # Surface simulated crash/drop to caller so caller can inspect WAL & trigger recovery.
                    raise
                if retry_idx >= self.guardrails.assign_max_retries:
                    break
                time.sleep(self.guardrails.assign_retry_backoff_s * (2**retry_idx))

        raise TransientTransportError(
            f"assign failed for lease {lease.lease_id} after {self.guardrails.assign_max_retries + 1} attempts: {last_exc}"
        )

    def refresh_proxy_token(self, lease_id: str) -> LeaseRecord:
        """Refresh proxy token using ONLY public list_assignments() — NEVER assign() (§8.2)."""
        lease = self.store.get_lease(lease_id)
        if lease is None:
            raise KeyError(f"unknown lease {lease_id}")
        if not lease.endpoint:
            raise ColabRunnerError(
                f"cannot refresh token for lease {lease_id}: endpoint is unknown (refusing to call assign())"
            )
        live = self.backend.list_assignments()
        for item in live:
            if item.endpoint == lease.endpoint:
                return self.store.update_lease_token(
                    lease_id,
                    proxy_url=item.proxy_url,
                    proxy_token=item.proxy_token,
                    token_expires_at_utc=item.token_expires_at_utc,
                )
        self.store.set_lease_state(lease_id, "lost", detail={"reason": "absent_during_token_refresh"})
        raise ColabRunnerError(f"lease {lease_id} endpoint {lease.endpoint} no longer present in list_assignments()")

    def execute_shards(
        self,
        job_id: str,
        attempt: int,
        shards: list[ShardSpec],
        *,
        validator: ShardValidator | None = None,
    ) -> ExecutionResult:
        """Execute shards sequentially, pulling, validating, and persisting each shard as it completes."""
        val_fn = validator or _default_shard_validator
        job = self.store.get_job(job_id, attempt)
        if job is None:
            raise KeyError(f"unknown job ({job_id}, attempt={attempt})")
        lease = self.store.get_lease_for_job(job_id, attempt)
        if lease is None or lease.vm_state != "assigned" or not lease.endpoint or not lease.proxy_url or not lease.proxy_token:
            raise ColabRunnerError(f"job ({job_id}, attempt={attempt}) has no active assigned lease")

        if job.exec_state in ("cancelled", "expired", "failed"):
            raise GuardrailTrippedError(f"refusing to execute shards for job in state {job.exec_state}")

        self.store.set_job_state(job_id, attempt, "running")
        outputs: dict[str, dict[str, Any]] = {}
        late_rejected = False

        for shard in shards:
            # Re-read job state before each shard to respect concurrent cancellation or expiry.
            cur_job = self.store.get_job(job_id, attempt)
            assert cur_job is not None
            if cur_job.exec_state in ("cancelled", "expired") or utc_now() >= parse_utc_iso(cur_job.deadline_utc):
                if cur_job.exec_state not in ("cancelled", "expired"):
                    self.store.set_job_state(job_id, attempt, "expired", authorized=False)
                late_rejected = True
                break

            # Refresh proxy token via list_assignments() if nearing expiry.
            cur_lease = self.store.get_lease(lease.lease_id)
            assert cur_lease is not None
            if cur_lease.proxy_token_expires_at_utc:
                exp = parse_utc_iso(cur_lease.proxy_token_expires_at_utc)
                if (exp - utc_now()).total_seconds() < 120.0:
                    cur_lease = self.refresh_proxy_token(cur_lease.lease_id)

            out = self.backend.execute_code(
                proxy_url=cur_lease.proxy_url or "",
                proxy_token=cur_lease.proxy_token or "",
                code=shard.code,
                timeout_s=shard.timeout_s,
            )
            ok = bool(val_fn(shard, out))
            if not ok:
                self.store.record_shard_result(
                    job_id,
                    attempt,
                    shard.shard_id,
                    _payload_sha256(out),
                    out,
                    validated=False,
                )
                self.store.set_job_state(job_id, attempt, "failed", authorized=False)
                return ExecutionResult(
                    job_id=job_id,
                    attempt=attempt,
                    lease_id=cur_lease.lease_id,
                    endpoint=cur_lease.endpoint or "",
                    exec_state="failed",
                    shard_outputs={**outputs, shard.shard_id: out},
                    late_rejected=False,
                )

            accepted = self.store.record_shard_result(
                job_id,
                attempt,
                shard.shard_id,
                _payload_sha256(out),
                out,
                validated=True,
            )
            if not accepted:
                late_rejected = True
                break
            outputs[shard.shard_id] = out

        final_job, promo_rejected = self.store.set_job_state(
            job_id,
            attempt,
            "completed",
            authorized=False,
            result={"shards": outputs},
        )
        return ExecutionResult(
            job_id=job_id,
            attempt=attempt,
            lease_id=lease.lease_id,
            endpoint=lease.endpoint,
            exec_state=final_job.exec_state,
            shard_outputs=outputs,
            late_rejected=late_rejected or promo_rejected,
        )

    def cancel_job(self, job_id: str, attempt: int, *, reason: str = "cancelled") -> tuple[JobRecord, LeaseRecord | None]:
        """Cancel job in strict §8.2 order: local cancel FIRST -> unassign -> verify gone.

        NEVER calls assign(). NEVER touches foreign endpoints.
        """
        job = self.store.mark_job_cancelled(job_id, attempt, reason=reason)
        lease = self.store.get_lease_for_job(job_id, attempt)
        if lease is None:
            return job, None

        if lease.vm_state in ("released", "lost"):
            return job, lease

        if not lease.endpoint:
            # Endpoint unknown (e.g. receipt lost before cancellation): NEVER call assign()!
            lease = self.store.set_lease_state(
                lease.lease_id,
                "unknown",
                detail={"reason": "cancelled_with_unknown_endpoint"},
            )
            self.set_allocation_paused(True, reason=f"unknown_endpoint:{lease.lease_id}")
            return job, lease

        lease = self.store.set_lease_state(lease.lease_id, "releasing", detail={"reason": reason})
        lease = self._unassign_and_verify_gone(lease)
        return job, lease

    def _unassign_and_verify_gone(self, lease: LeaseRecord) -> LeaseRecord:
        assert lease.endpoint is not None
        endpoint = lease.endpoint

        # First check list_assignments(): if VM was already reclaimed externally, do NOT error!
        live = self.backend.list_assignments()
        live_eps = {a.endpoint for a in live}
        if endpoint not in live_eps:
            return self.store.set_lease_state(
                lease.lease_id,
                "released",
                detail={"verified_absent_before_unassign": True},
            )

        # Call unassign(endpoint) on our OWN managed endpoint only.
        try:
            self.backend.unassign(endpoint)
        except Exception as exc:
            # If the VM disappeared concurrently right before unassign, check list_assignments() next.
            self.store.set_meta("last_unassign_warning", str(exc))

        # Poll list_assignments() until endpoint disappears.
        deadline = time.monotonic() + self.guardrails.unassign_verify_timeout_s
        while True:
            live = self.backend.list_assignments()
            if endpoint not in {a.endpoint for a in live}:
                return self.store.set_lease_state(
                    lease.lease_id,
                    "released",
                    detail={"verified_absent_after_unassign": True},
                )
            if time.monotonic() >= deadline:
                raise ColabRunnerError(
                    f"endpoint {endpoint} for lease {lease.lease_id} still listed after "
                    f"{self.guardrails.unassign_verify_timeout_s}s"
                )
            time.sleep(self.guardrails.unassign_poll_interval_s)

    def reconcile(self, *, use_readonly_probe: bool = False) -> ReconcileReport:
        """Reconcile local WAL/leases against remote list_assignments() WITHOUT ever calling assign().

        - Acquires exclusive SQLite reconciler fencing lock (safe under two concurrent reconcilers).
        - Reconciles known endpoints (`assigned` / `releasing`): marks externally-reclaimed VMs as
          `lost` (if job was active) or `released` (if releasing/cancelled).
        - Marks `allocating` leases with `endpoint=None` as `unknown` and PAUSES new allocations
          (unless an explicitly opt-in version-pinned `readonly_probe` attributes the existing assignment).
        - Leaves ALL foreign endpoints untouched (never auto-unassigned).
        """
        acquired = self.store.try_acquire_reconciler_lock(
            self.worker_id, ttl_s=self.guardrails.reconciler_lock_ttl_s
        )
        if not acquired:
            return ReconcileReport(
                reconciler_id=self.worker_id,
                acquired_lock=False,
                live_remote_endpoints=[],
                matched_leases=[],
                reclaimed_leases=[],
                unknown_leases=[],
                foreign_endpoints=[],
                allocation_paused=self.is_allocation_paused(),
                assign_calls_attempted=0,
            )

        try:
            live = self.backend.list_assignments()
            live_by_ep: dict[str, RemoteAssignment] = {a.endpoint: a for a in live}
            known_eps = self.store.known_managed_endpoints()

            matched: list[str] = []
            reclaimed: list[str] = []
            unknown: list[str] = []

            for lease in self.store.list_leases(active_only=True):
                job = self.store.get_job(lease.job_id, lease.attempt)
                job_cancelled_or_expired = (
                    job is None
                    or job.exec_state in ("cancelled", "expired", "completed", "failed")
                    or utc_now() >= parse_utc_iso(job.deadline_utc)
                )

                if lease.endpoint is not None:
                    if lease.endpoint in live_by_ep:
                        item = live_by_ep[lease.endpoint]
                        if lease.vm_state == "releasing" or job_cancelled_or_expired:
                            # Job is already cancelled/expired/releasing: finish unassigning our own VM.
                            self._unassign_and_verify_gone(lease)
                            reclaimed.append(lease.lease_id)
                        else:
                            self.store.update_lease_token(
                                lease.lease_id,
                                proxy_url=item.proxy_url,
                                proxy_token=item.proxy_token,
                                token_expires_at_utc=item.token_expires_at_utc,
                            )
                            matched.append(lease.lease_id)
                    else:
                        # Endpoint disappeared externally (reclaimed by Colab / already unassigned).
                        target_state = "released" if (lease.vm_state == "releasing" or job_cancelled_or_expired) else "lost"
                        self.store.set_lease_state(
                            lease.lease_id,
                            target_state,
                            detail={"reconciled_by": self.worker_id, "remote_absent": True},
                        )
                        reclaimed.append(lease.lease_id)
                else:
                    # Endpoint is unknown (`wal_pending` / `allocating` / `unknown`).
                    # NEVER call assign() here!
                    probed: RemoteAssignment | None = None
                    if use_readonly_probe and self.readonly_probe is not None and lease.vm_state in ("allocating", "unknown"):
                        probed = self.readonly_probe.lookup_existing(
                            uuid.UUID(lease.nbh),
                            variant=lease.variant,
                            accelerator=lease.accelerator,
                            shape=lease.shape,
                        )
                    if probed is not None:
                        known_eps.add(probed.endpoint)
                        recovered = self.store.record_lease_assigned(
                            lease.lease_id,
                            owner_token=None,
                            endpoint=probed.endpoint,
                            proxy_url=probed.proxy_url,
                            proxy_token=probed.proxy_token,
                            token_expires_at_utc=probed.token_expires_at_utc,
                        )
                        if job_cancelled_or_expired:
                            self._unassign_and_verify_gone(recovered)
                            reclaimed.append(lease.lease_id)
                        else:
                            matched.append(lease.lease_id)
                    elif lease.vm_state in ("allocating", "unknown"):
                        self.store.set_lease_state(
                            lease.lease_id,
                            "unknown",
                            detail={"reconciled_by": self.worker_id, "reason": "endpoint_unknown_no_uuid_in_list"},
                        )
                        self.set_allocation_paused(True, reason=f"unknown_lease:{lease.lease_id}")
                        unknown.append(lease.lease_id)

            foreign = sorted(ep for ep in live_by_ep if ep not in known_eps)
            if foreign:
                self.store.set_meta("last_observed_foreign_endpoints", json.dumps(foreign))

            return ReconcileReport(
                reconciler_id=self.worker_id,
                acquired_lock=True,
                live_remote_endpoints=sorted(live_by_ep.keys()),
                matched_leases=matched,
                reclaimed_leases=reclaimed,
                unknown_leases=unknown,
                foreign_endpoints=foreign,
                allocation_paused=self.is_allocation_paused(),
                assign_calls_attempted=0,
            )
        finally:
            self.store.release_reconciler_lock(self.worker_id)
