"""Acceptance tests for ColabDevRunner covering DESIGN-v1.0 §8.2 invariants & 3 recovery scenarios."""
from __future__ import annotations

import shutil
import sys
import tempfile
import threading
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from runners.colab.backend import TransientTransportError  # noqa: E402
from runners.colab.models import (  # noqa: E402
    CcuStatus,
    GuardrailConfig,
    GuardrailTrippedError,
    JobSpec,
    LeaseFencingError,
    LeaseSpec,
    RemoteAssignment,
    ReuseKey,
    ShardSpec,
    derive_nbh,
)
from runners.colab.runner import ColabDevRunner  # noqa: E402
from runners.colab.store import ColabStateStore  # noqa: E402


def _future_iso(seconds: int = 3600) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _past_iso(seconds: int = 60) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _sample_reuse_key(seed: int = 1) -> ReuseKey:
    return ReuseKey(
        code_digest="sha256:code123",
        instance_digest="sha256:inst456",
        rules_digest="sha256:rules789",
        seed=seed,
        budget={"wall_seconds": 30},
        env_fingerprint="colab-cpu-py312",
    )


class FakeColabBackend:
    """Deterministic in-memory simulator of Colab's 4-tuple keyed assign/list/unassign semantics."""

    def __init__(self, *, balance_cu: float = 100.0):
        self._lock = threading.Lock()
        self.balance_cu = balance_cu
        self.rate_hourly = 0.1
        # Maps 4-tuple (str(nbh), variant, accelerator, shape) -> RemoteAssignment
        self.by_tuple: dict[tuple[str, str, str, str], RemoteAssignment] = {}
        # Maps endpoint -> RemoteAssignment (also holds foreign endpoints not in by_tuple)
        self.by_endpoint: dict[str, RemoteAssignment] = {}
        self.assign_calls: int = 0
        self.list_calls: int = 0
        self.unassign_calls: list[str] = []
        self.exec_calls: list[str] = []
        self.fail_next_assign_ssl: int = 0
        self.on_assign_hook: Any | None = None
        self.list_delay_s: float = 0.0
        self._ep_counter = 0

    def add_foreign_endpoint(self, endpoint: str = "m-s-foreign-999") -> RemoteAssignment:
        with self._lock:
            ra = RemoteAssignment(
                endpoint=endpoint,
                variant="GPU",
                accelerator="T4",
                shape="STANDARD",
                proxy_url=f"https://{endpoint}.example.invalid",
                proxy_token="foreign-tok",
                token_expires_at_utc=_future_iso(3600),
            )
            self.by_endpoint[endpoint] = ra
            return ra

    def externally_reclaim(self, endpoint: str) -> None:
        with self._lock:
            self.by_endpoint.pop(endpoint, None)
            for k, v in list(self.by_tuple.items()):
                if v.endpoint == endpoint:
                    del self.by_tuple[k]

    def get_ccu_status(self) -> CcuStatus:
        with self._lock:
            return CcuStatus(
                balance_cu=self.balance_cu,
                consumption_rate_hourly=self.rate_hourly,
                assignments_count=len(self.by_endpoint),
            )

    def list_assignments(self) -> list[RemoteAssignment]:
        if self.list_delay_s > 0:
            time.sleep(self.list_delay_s)
        with self._lock:
            self.list_calls += 1
            # Return refreshed token on each list_assignments() call (mirrors Colab API).
            out = []
            for ep, item in self.by_endpoint.items():
                refreshed = RemoteAssignment(
                    endpoint=item.endpoint,
                    variant=item.variant,
                    accelerator=item.accelerator,
                    shape=item.shape,
                    proxy_url=item.proxy_url,
                    proxy_token=f"{item.proxy_token}-r{self.list_calls}",
                    token_expires_at_utc=_future_iso(3600),
                )
                out.append(refreshed)
            return out

    def assign(
        self,
        nbh: uuid.UUID,
        *,
        variant: str,
        accelerator: str,
        shape: str,
    ) -> RemoteAssignment:
        with self._lock:
            self.assign_calls += 1
            if self.on_assign_hook is not None:
                self.on_assign_hook(self.assign_calls)
            if self.fail_next_assign_ssl > 0:
                self.fail_next_assign_ssl -= 1
                raise TransientTransportError("SSLEOFError: UNEXPECTED_EOF_WHILE_READING")
            key = (str(nbh), variant, accelerator, shape)
            if key in self.by_tuple and self.by_tuple[key].endpoint in self.by_endpoint:
                return self.by_tuple[key]
            self._ep_counter += 1
            ep = f"m-s-sim-{self._ep_counter:04d}"
            ra = RemoteAssignment(
                endpoint=ep,
                variant=variant,
                accelerator=accelerator,
                shape=shape,
                proxy_url=f"https://{ep}.example.invalid",
                proxy_token=f"tok-{self._ep_counter}",
                token_expires_at_utc=_future_iso(3600),
            )
            self.by_tuple[key] = ra
            self.by_endpoint[ep] = ra
            return ra

    def unassign(self, endpoint: str) -> None:
        with self._lock:
            self.unassign_calls.append(endpoint)
            self.by_endpoint.pop(endpoint, None)
            for k, v in list(self.by_tuple.items()):
                if v.endpoint == endpoint:
                    del self.by_tuple[k]

    def execute_code(
        self,
        *,
        proxy_url: str,
        proxy_token: str,
        code: str,
        timeout_s: float = 60.0,
    ) -> dict[str, Any]:
        with self._lock:
            self.exec_calls.append(code)
        return {"status": "ok", "stdout": f"ECHO:{code}", "stderr": "", "errors": [], "raw_outputs_count": 1}


class FakeReadOnlyProbe:
    """Strictly GET-only 4-tuple probe simulator (never increments assign_calls or creates VMs)."""

    def __init__(self, backend: FakeColabBackend):
        self.backend = backend
        self.probe_calls = 0

    def lookup_existing(
        self,
        nbh: uuid.UUID,
        *,
        variant: str,
        accelerator: str,
        shape: str,
    ) -> RemoteAssignment | None:
        self.probe_calls += 1
        key = (str(nbh), variant, accelerator, shape)
        item = self.backend.by_tuple.get(key)
        if item and item.endpoint in self.backend.by_endpoint:
            return item
        return None


class TestColabDevRunner(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="wp14-test-"))
        self.store = ColabStateStore(self.tmp_dir / "state.sqlite3")
        self.backend = FakeColabBackend(balance_cu=100.0)
        self.guardrails = GuardrailConfig(
            max_concurrent_vms=1,
            per_job_reserve_cu=0.25,
            min_balance_floor_cu=10.0,
            max_session_cu_cap=2.0,
            assign_max_retries=2,
            assign_retry_backoff_s=0.01,
            unassign_verify_timeout_s=5.0,
            unassign_poll_interval_s=0.01,
            reconciler_lock_ttl_s=10.0,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_scenario1_alloc_succeeded_receipt_lost_recovery_and_reconcile(self) -> None:
        """§8.2 Scenario 1: Server allocated VM, local receipt dropped before persist."""
        foreign = self.backend.add_foreign_endpoint("m-s-foreign-user")
        runner = ColabDevRunner(
            store=self.store,
            backend=self.backend,
            worker_id="w1",
            guardrails=self.guardrails,
        )
        spec = JobSpec(
            job_id="job-lost-rcpt",
            attempt=1,
            reuse_key=_sample_reuse_key(),
            deadline_utc=_future_iso(600),
        )
        runner.register_job(spec)

        # Step A: Server assigns VM #1, but local process drops receipt before persisting endpoint.
        with self.assertRaises(TransientTransportError):
            runner.ensure_lease("job-lost-rcpt", 1, LeaseSpec(), simulate_drop_receipt_once=True)

        lease_after_drop = self.store.get_lease_for_job("job-lost-rcpt", 1)
        assert lease_after_drop is not None
        self.assertEqual(lease_after_drop.vm_state, "allocating")
        self.assertIsNone(lease_after_drop.endpoint)
        self.assertEqual(lease_after_drop.nbh, str(derive_nbh("job-lost-rcpt", 1)))
        self.assertEqual(len(self.backend.by_endpoint), 2)  # foreign + our unrecorded VM

        # Step B: Default reconcile() MUST NOT call assign(), MUST NOT touch foreign endpoint,
        # MUST mark unknown lease as `unknown` and PAUSE new allocations!
        assigns_before = self.backend.assign_calls
        rep = runner.reconcile()
        self.assertTrue(rep.acquired_lock)
        self.assertEqual(self.backend.assign_calls, assigns_before)  # ZERO assign calls!
        self.assertEqual(rep.assign_calls_attempted, 0)
        self.assertEqual(rep.unknown_leases, [lease_after_drop.lease_id])
        self.assertTrue(rep.allocation_paused)
        self.assertIn(foreign.endpoint, rep.foreign_endpoints)
        self.assertEqual(self.backend.unassign_calls, [])  # foreign untouched!

        # New allocations are blocked while paused.
        runner.register_job(
            JobSpec(job_id="job-other", attempt=1, reuse_key=_sample_reuse_key(2), deadline_utc=_future_iso(600))
        )
        with self.assertRaises(GuardrailTrippedError):
            runner.ensure_lease("job-other", 1, LeaseSpec())

        # Step C: Recovery path 1 — explicit authorized retry using the persisted deterministic 4-tuple
        # re-attaches to the SAME existing server VM without spawning a second VM!
        runner.set_allocation_paused(False, reason="operator_authorized_retry")
        recovered = runner.ensure_lease("job-lost-rcpt", 1, LeaseSpec())
        self.assertEqual(recovered.vm_state, "assigned")
        self.assertEqual(recovered.endpoint, "m-s-sim-0001")
        self.assertEqual(len(self.backend.by_endpoint), 2)  # Still only foreign + m-s-sim-0001 (no duplicate!)

        # Cleanup our managed job; foreign MUST remain untouched.
        job, rel_lease = runner.cancel_job("job-lost-rcpt", 1)
        self.assertEqual(job.exec_state, "cancelled")
        assert rel_lease is not None
        self.assertEqual(rel_lease.vm_state, "released")
        self.assertEqual(self.backend.unassign_calls, ["m-s-sim-0001"])
        self.assertIn(foreign.endpoint, self.backend.by_endpoint)

    def test_scenario1b_cancelled_lost_receipt_readonly_probe(self) -> None:
        """Optional version-pinned GET-only probe recovers a cancelled unknown lease without assign()."""
        probe = FakeReadOnlyProbe(self.backend)
        runner = ColabDevRunner(
            store=self.store,
            backend=self.backend,
            worker_id="w1",
            guardrails=self.guardrails,
            readonly_probe=probe,
        )
        runner.register_job(
            JobSpec(job_id="job-cancel-rcpt", attempt=1, reuse_key=_sample_reuse_key(), deadline_utc=_future_iso(600))
        )
        with self.assertRaises(TransientTransportError):
            runner.ensure_lease("job-cancel-rcpt", 1, LeaseSpec(), simulate_drop_receipt_once=True)

        # Cancel while endpoint is still unknown -> MUST NOT call assign().
        assigns_before = self.backend.assign_calls
        job, lease = runner.cancel_job("job-cancel-rcpt", 1)
        self.assertEqual(job.exec_state, "cancelled")
        assert lease is not None
        self.assertEqual(lease.vm_state, "unknown")
        self.assertEqual(self.backend.assign_calls, assigns_before)

        # Reconcile with opt-in GET-only probe finds the orphaned VM and unassigns it safely.
        rep = runner.reconcile(use_readonly_probe=True)
        self.assertEqual(self.backend.assign_calls, assigns_before)  # STILL zero assign() calls!
        self.assertEqual(probe.probe_calls, 1)
        self.assertEqual(rep.reclaimed_leases, [lease.lease_id])
        self.assertEqual(len(self.backend.by_endpoint), 0)

    def test_scenario2_cancelled_after_vm_already_reclaimed(self) -> None:
        """§8.2 Scenario 2: VM reclaimed externally before cancellation; late results rejected."""
        runner = ColabDevRunner(store=self.store, backend=self.backend, worker_id="w1", guardrails=self.guardrails)
        runner.register_job(
            JobSpec(job_id="job-reclaimed", attempt=1, reuse_key=_sample_reuse_key(), deadline_utc=_future_iso(600))
        )
        lease = runner.ensure_lease("job-reclaimed", 1, LeaseSpec())
        assert lease.endpoint is not None

        # Simulate Colab reclaiming the VM externally.
        self.backend.externally_reclaim(lease.endpoint)
        assigns_before = self.backend.assign_calls

        # Cancel locally first, then verify absent cleanly (no assign, no crash).
        job, rel_lease = runner.cancel_job("job-reclaimed", 1)
        self.assertEqual(job.exec_state, "cancelled")
        self.assertFalse(job.authorized)
        assert rel_lease is not None
        self.assertEqual(rel_lease.vm_state, "released")
        self.assertEqual(self.backend.assign_calls, assigns_before)
        self.assertEqual(self.backend.unassign_calls, [])  # already absent

        # Late result arriving after cancellation MUST NOT promote to valid result.
        updated_job, late_rejected = self.store.set_job_state(
            "job-reclaimed", 1, "completed", result={"score": 12.3}
        )
        self.assertTrue(late_rejected)
        self.assertEqual(updated_job.exec_state, "cancelled")
        self.assertIsNone(updated_job.result)
        self.assertEqual(len(updated_job.late_results), 1)

    def test_scenario3_two_concurrent_reconcilers(self) -> None:
        """§8.2 Scenario 3: Two reconcilers start concurrently; SQLite fencing ensures exactly one executes."""
        self.backend.list_delay_s = 0.15
        r1 = ColabDevRunner(store=self.store, backend=self.backend, worker_id="rec-A", guardrails=self.guardrails)
        r2 = ColabDevRunner(store=self.store, backend=self.backend, worker_id="rec-B", guardrails=self.guardrails)

        r1.register_job(
            JobSpec(job_id="job-conc", attempt=1, reuse_key=_sample_reuse_key(), deadline_utc=_future_iso(600))
        )
        lease = r1.ensure_lease("job-conc", 1, LeaseSpec())
        assert lease.endpoint is not None
        self.store.mark_job_cancelled("job-conc", 1, reason="test")

        reports: list[Any] = []
        barrier = threading.Barrier(2)

        def _run(rec: ColabDevRunner) -> None:
            barrier.wait()
            reports.append(rec.reconcile())

        t1 = threading.Thread(target=_run, args=(r1,))
        t2 = threading.Thread(target=_run, args=(r2,))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        acquired_flags = sorted(r.acquired_lock for r in reports)
        self.assertEqual(acquired_flags, [False, True])
        self.assertEqual(self.backend.unassign_calls, [lease.endpoint])  # exactly once!

    def test_ssl_retry_aborts_if_job_cancelled_mid_retry(self) -> None:
        """Outer SSLError retry MUST re-check job authorization before every retry (§8.2)."""
        runner = ColabDevRunner(store=self.store, backend=self.backend, worker_id="w1", guardrails=self.guardrails)
        runner.register_job(
            JobSpec(job_id="job-ssl-cancel", attempt=1, reuse_key=_sample_reuse_key(), deadline_utc=_future_iso(600))
        )
        self.backend.fail_next_assign_ssl = 2

        def _cancel_on_first_attempt(call_n: int) -> None:
            if call_n == 1:
                self.store.mark_job_cancelled("job-ssl-cancel", 1, reason="mid_retry_cancel")

        self.backend.on_assign_hook = _cancel_on_first_attempt
        with self.assertRaises(GuardrailTrippedError):
            runner.ensure_lease("job-ssl-cancel", 1, LeaseSpec())
        self.assertEqual(self.backend.assign_calls, 1)  # Did NOT retry after cancel!

    def test_token_refresh_never_calls_assign_and_new_attempt_requires_disposal(self) -> None:
        """refresh_proxy_token() uses list_assignments() only; attempt 2 blocked until attempt 1 released."""
        runner = ColabDevRunner(store=self.store, backend=self.backend, worker_id="w1", guardrails=self.guardrails)
        spec1 = JobSpec(job_id="job-att", attempt=1, reuse_key=_sample_reuse_key(), deadline_utc=_future_iso(600))
        runner.register_job(spec1)
        lease1 = runner.ensure_lease("job-att", 1, LeaseSpec())
        old_tok = lease1.proxy_token

        # Token refresh via list_assignments() only.
        assigns_before = self.backend.assign_calls
        refreshed = runner.refresh_proxy_token(lease1.lease_id)
        self.assertEqual(self.backend.assign_calls, assigns_before)
        self.assertNotEqual(refreshed.proxy_token, old_tok)

        # Registering attempt 2 while attempt 1 lease is still active MUST fail (§8.2).
        spec2 = JobSpec(job_id="job-att", attempt=2, reuse_key=_sample_reuse_key(), deadline_utc=_future_iso(600))
        with self.assertRaises(LeaseFencingError):
            runner.register_job(spec2)

        # Execute shard on attempt 1, then release, then attempt 2 is permitted.
        res = runner.execute_shards("job-att", 1, [ShardSpec(shard_id="s0", code="print('hi')")])
        self.assertEqual(res.exec_state, "completed")
        runner.cancel_job("job-att", 1)
        rec2 = runner.register_job(spec2)
        self.assertEqual(rec2.attempt, 2)

        # Attempting to overwrite superseded attempt 1 with a late completion MUST be quarantined.
        _, late_rej = self.store.set_job_state("job-att", 1, "completed", result={"cheating_best": 1})
        self.assertTrue(late_rej)

    def test_cu_guardrails_and_deadline_enforcement(self) -> None:
        runner = ColabDevRunner(store=self.store, backend=self.backend, worker_id="w1", guardrails=self.guardrails)

        # Expired job blocked before assign.
        runner.register_job(
            JobSpec(job_id="job-exp", attempt=1, reuse_key=_sample_reuse_key(), deadline_utc=_past_iso(10))
        )
        with self.assertRaises(GuardrailTrippedError):
            runner.ensure_lease("job-exp", 1, LeaseSpec())
        self.assertEqual(self.backend.assign_calls, 0)

        # Balance floor guardrail blocks assign.
        self.backend.balance_cu = 10.1  # floor=10.0, reserve=0.25 -> 10.1 - 0.25 < 10.0
        runner.register_job(
            JobSpec(job_id="job-lowcu", attempt=1, reuse_key=_sample_reuse_key(3), deadline_utc=_future_iso(600))
        )
        with self.assertRaises(GuardrailTrippedError):
            runner.ensure_lease("job-lowcu", 1, LeaseSpec())
        self.assertEqual(self.backend.assign_calls, 0)


if __name__ == "__main__":
    unittest.main()
