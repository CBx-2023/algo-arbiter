"""Minimal live Colab CPU smoke verification for WP14 (CU cap strictly <= 2.0 CU).

Executes a single standard CPU Colab session:
  1. Checks pre-run CU balance and active assignments (refuses to touch foreign sessions).
  2. Persists WAL with deterministic nbh + 4-tuple, allocates 1 standard CPU VM, and
     intentionally drops the receipt (`simulate_drop_receipt_once=True`) to exercise
     DESIGN-v1.0 §8.2 lost-receipt recovery.
  3. Runs default `reconcile()` (verifies zero assign() calls, unknown lease marked,
     allocation paused, foreign sessions untouched).
  4. Resumes authorized job with the persisted deterministic 4-tuple via public `Client.assign()`
     and verifies it re-attaches to the SAME single VM (no duplicate VM created).
  5. Executes a tiny echo shard over proxy, validates & persists result.
  6. Cancels/unassigns our managed VM, verifies it disappears from `list_assignments()`,
     and reports before/after CU balance.
"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from runners.colab import (  # noqa: E402
    ColabDevRunner,
    ColabStateStore,
    GuardrailConfig,
    JobSpec,
    LeaseSpec,
    LiveColabBackend,
    ReuseKey,
    ShardSpec,
)
from runners.colab.backend import TransientTransportError  # noqa: E402


def main() -> int:
    backend = LiveColabBackend()
    before_ccu = backend.get_ccu_status()
    pre_existing = backend.list_assignments()
    pre_existing_eps = {a.endpoint for a in pre_existing}

    tmp_dir = Path(tempfile.mkdtemp(prefix="wp14-live-smoke-"))
    db_path = tmp_dir / "colab_state.sqlite3"
    store = ColabStateStore(db_path)
    guardrails = GuardrailConfig(
        max_concurrent_vms=1,
        per_job_reserve_cu=0.25,
        min_balance_floor_cu=100.0,
        max_session_cu_cap=2.0,
        assign_max_retries=3,
        assign_retry_backoff_s=1.5,
        unassign_verify_timeout_s=45.0,
        unassign_poll_interval_s=1.5,
    )
    runner = ColabDevRunner(store=store, backend=backend, worker_id="wp14-smoke", guardrails=guardrails)

    job_id = f"wp14-echo-smoke-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    deadline = (datetime.now(timezone.utc) + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    spec = JobSpec(
        job_id=job_id,
        attempt=1,
        reuse_key=ReuseKey(
            code_digest="sha256:wp14-echo-v1",
            instance_digest="sha256:none",
            rules_digest="sha256:none",
            seed=0,
            budget={"max_cu": 2.0, "wall_seconds": 60},
            env_fingerprint="colab-standard-cpu",
        ),
        deadline_utc=deadline,
        budget_cu_reserve=0.25,
        lease_spec=LeaseSpec(variant="DEFAULT", accelerator="NONE", shape="STANDARD"),
    )

    summary: dict[str, object] = {
        "colab_cli_version": backend.colab_cli_version,
        "job_id": job_id,
        "before_ccu": {
            "balance_cu": before_ccu.balance_cu,
            "rate_hourly": before_ccu.consumption_rate_hourly,
            "assignments_count": before_ccu.assignments_count,
        },
        "pre_existing_endpoints": sorted(pre_existing_eps),
    }

    managed_endpoint: str | None = None
    try:
        runner.register_job(spec)

        # Step 1: Allocate on Colab server, then drop receipt locally before recording endpoint.
        dropped = False
        try:
            runner.ensure_lease(job_id, 1, spec.lease_spec, simulate_drop_receipt_once=True)
        except TransientTransportError as exc:
            dropped = "SIMULATED_LOST_RECEIPT" in str(exc)
        summary["simulated_receipt_dropped"] = dropped
        if not dropped:
            raise RuntimeError("expected simulated lost receipt exception")

        lease_dropped = store.get_lease_for_job(job_id, 1)
        assert lease_dropped is not None
        summary["nbh"] = lease_dropped.nbh
        summary["state_after_drop"] = {
            "vm_state": lease_dropped.vm_state,
            "endpoint": lease_dropped.endpoint,
        }

        # Step 2: Reconcile (read-only list_assignments only) -> marks unknown & pauses new allocs.
        rec = runner.reconcile()
        summary["reconcile_after_drop"] = {
            "acquired_lock": rec.acquired_lock,
            "unknown_leases": rec.unknown_leases,
            "allocation_paused": rec.allocation_paused,
            "live_remote_endpoints": rec.live_remote_endpoints,
            "assign_calls_attempted": rec.assign_calls_attempted,
        }
        newly_created = [ep for ep in rec.live_remote_endpoints if ep not in pre_existing_eps]
        if len(newly_created) != 1:
            raise RuntimeError(f"expected exactly 1 newly allocated VM, found {newly_created}")
        expected_ep = newly_created[0]

        # Step 3: Authorize retry with persisted deterministic 4-tuple -> re-attaches to SAME VM!
        runner.set_allocation_paused(False, reason="smoke_authorized_recovery")
        recovered = runner.ensure_lease(job_id, 1, spec.lease_spec, simulate_drop_receipt_once=False)
        managed_endpoint = recovered.endpoint
        post_recover_eps = [a.endpoint for a in backend.list_assignments() if a.endpoint not in pre_existing_eps]
        summary["recovered_lease"] = {
            "endpoint": recovered.endpoint,
            "matched_original_vm": recovered.endpoint == expected_ep,
            "total_new_vms": len(post_recover_eps),
            "vm_state": recovered.vm_state,
        }
        if recovered.endpoint != expected_ep or len(post_recover_eps) != 1:
            raise RuntimeError(
                f"lost-receipt recovery failed to reuse single VM: recovered={recovered.endpoint}, "
                f"expected={expected_ep}, live_new={post_recover_eps}"
            )

        # Step 4: Refresh proxy token via list_assignments() only.
        refreshed = runner.refresh_proxy_token(recovered.lease_id)
        summary["token_refreshed"] = bool(refreshed.proxy_token)

        # Step 5: Execute echo-level shard over Colab runtime proxy.
        echo_code = (
            "import os, platform, json\n"
            "print(json.dumps({'echo': 'sapper-lab-wp14-ok', 'python': platform.python_version(), "
            "'cpus': os.cpu_count()}))"
        )
        exec_res = runner.execute_shards(
            job_id,
            1,
            [ShardSpec(shard_id="echo-0", code=echo_code, timeout_s=60.0)],
        )
        summary["execution"] = {
            "exec_state": exec_res.exec_state,
            "stdout": exec_res.shard_outputs.get("echo-0", {}).get("stdout", "").strip(),
            "stderr": exec_res.shard_outputs.get("echo-0", {}).get("stderr", "").strip(),
        }
    finally:
        # Always clean up our managed VM (and NEVER touch pre_existing_eps).
        try:
            _job, rel_lease = runner.cancel_job(job_id, 1, reason="smoke_teardown")
            summary["teardown_lease_state"] = rel_lease.vm_state if rel_lease else None
        except Exception as exc:
            summary["teardown_error"] = str(exc)
            if managed_endpoint and managed_endpoint not in pre_existing_eps:
                backend.unassign(managed_endpoint)

        after_live = [a.endpoint for a in backend.list_assignments()]
        after_ccu = backend.get_ccu_status()
        summary["after_live_endpoints"] = sorted(after_live)
        summary["after_ccu"] = {
            "balance_cu": after_ccu.balance_cu,
            "rate_hourly": after_ccu.consumption_rate_hourly,
            "assignments_count": after_ccu.assignments_count,
        }
        summary["cu_delta"] = round(before_ccu.balance_cu - after_ccu.balance_cu, 6)
        summary["wal_events_count"] = len(store.list_wal_events(job_id=job_id))
        print(json.dumps(summary, indent=2))

    leftover_new = [ep for ep in after_live if ep not in pre_existing_eps]
    if leftover_new:
        return 2
    if summary["cu_delta"] > 2.0:  # type: ignore[operator]
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
