"""SQLite WAL state store separating `jobs` and `vm_leases` with fencing locks."""
from __future__ import annotations

import json
import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

from .models import (
    JobExecState,
    JobRecord,
    JobSpec,
    LeaseFencingError,
    LeaseRecord,
    LeaseSpec,
    VmLeaseState,
    derive_nbh,
    parse_utc_iso,
    utc_now,
    utc_now_iso,
)

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = FULL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    reuse_key_hash TEXT NOT NULL,
    exec_state TEXT NOT NULL,
    authorized INTEGER NOT NULL,
    deadline_utc TEXT NOT NULL,
    budget_cu_reserve REAL NOT NULL,
    result_json TEXT,
    late_results_json TEXT NOT NULL DEFAULT '[]',
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL,
    PRIMARY KEY (job_id, attempt)
);

CREATE TABLE IF NOT EXISTS vm_leases (
    lease_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    nbh TEXT NOT NULL,
    variant TEXT NOT NULL,
    accelerator TEXT NOT NULL,
    shape TEXT NOT NULL,
    vm_state TEXT NOT NULL,
    endpoint TEXT,
    proxy_url TEXT,
    proxy_token TEXT,
    proxy_token_expires_at_utc TEXT,
    owner_token TEXT NOT NULL,
    owner_heartbeat_utc TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL,
    UNIQUE (job_id, attempt),
    FOREIGN KEY (job_id, attempt) REFERENCES jobs(job_id, attempt)
);

CREATE TABLE IF NOT EXISTS shard_results (
    job_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    shard_id TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    validated INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    PRIMARY KEY (job_id, attempt, shard_id),
    FOREIGN KEY (job_id, attempt) REFERENCES jobs(job_id, attempt)
);

CREATE TABLE IF NOT EXISTS wal_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_utc TEXT NOT NULL,
    lease_id TEXT,
    job_id TEXT,
    attempt INTEGER,
    event_type TEXT NOT NULL,
    detail_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runner_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
"""


def _row_to_job(row: sqlite3.Row) -> JobRecord:
    return JobRecord(
        job_id=row["job_id"],
        attempt=int(row["attempt"]),
        reuse_key_hash=row["reuse_key_hash"],
        exec_state=row["exec_state"],
        authorized=bool(row["authorized"]),
        deadline_utc=row["deadline_utc"],
        budget_cu_reserve=float(row["budget_cu_reserve"]),
        result=json.loads(row["result_json"]) if row["result_json"] is not None else None,
        late_results=json.loads(row["late_results_json"]),
        created_at_utc=row["created_at_utc"],
        updated_at_utc=row["updated_at_utc"],
    )


def _row_to_lease(row: sqlite3.Row) -> LeaseRecord:
    return LeaseRecord(
        lease_id=row["lease_id"],
        job_id=row["job_id"],
        attempt=int(row["attempt"]),
        nbh=row["nbh"],
        variant=row["variant"],
        accelerator=row["accelerator"],
        shape=row["shape"],
        vm_state=row["vm_state"],
        endpoint=row["endpoint"],
        proxy_url=row["proxy_url"],
        proxy_token=row["proxy_token"],
        proxy_token_expires_at_utc=row["proxy_token_expires_at_utc"],
        owner_token=row["owner_token"],
        owner_heartbeat_utc=row["owner_heartbeat_utc"],
        created_at_utc=row["created_at_utc"],
        updated_at_utc=row["updated_at_utc"],
    )


class ColabStateStore:
    """Durable SQLite WAL store for ColabDevRunner."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        return conn

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(SCHEMA_SQL)
        finally:
            conn.close()

    def _append_wal(
        self,
        conn: sqlite3.Connection,
        event_type: str,
        detail: dict[str, Any],
        *,
        lease_id: str | None = None,
        job_id: str | None = None,
        attempt: int | None = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO wal_events (ts_utc, lease_id, job_id, attempt, event_type, detail_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                utc_now_iso(),
                lease_id,
                job_id,
                attempt,
                event_type,
                json.dumps(detail, sort_keys=True, separators=(",", ":")),
            ),
        )

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT value FROM runner_meta WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row is not None else default
        finally:
            conn.close()

    def set_meta(self, key: str, value: str) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO runner_meta (key, value, updated_at_utc)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at_utc=excluded.updated_at_utc
                """,
                (key, value, utc_now_iso()),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def list_wal_events(self, *, job_id: str | None = None) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            if job_id is None:
                rows = conn.execute("SELECT * FROM wal_events ORDER BY seq ASC").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM wal_events WHERE job_id = ? ORDER BY seq ASC", (job_id,)
                ).fetchall()
            return [
                {
                    "seq": int(r["seq"]),
                    "ts_utc": r["ts_utc"],
                    "lease_id": r["lease_id"],
                    "job_id": r["job_id"],
                    "attempt": r["attempt"],
                    "event_type": r["event_type"],
                    "detail": json.loads(r["detail_json"]),
                }
                for r in rows
            ]
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Reconciler fencing lock (prevents two reconcilers running at once)
    # ------------------------------------------------------------------
    def try_acquire_reconciler_lock(self, reconciler_id: str, ttl_s: float = 30.0) -> bool:
        now = utc_now()
        now_iso = now.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        expires_iso = (now + timedelta(seconds=ttl_s)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT value FROM runner_meta WHERE key = 'reconciler_lock'").fetchone()
            if row is not None:
                cur = json.loads(row["value"])
                cur_owner = cur.get("owner")
                cur_exp = parse_utc_iso(cur["expires_at_utc"])
                if cur_owner != reconciler_id and cur_exp > now:
                    conn.execute("COMMIT")
                    return False
            payload = json.dumps({"owner": reconciler_id, "expires_at_utc": expires_iso})
            conn.execute(
                """
                INSERT INTO runner_meta (key, value, updated_at_utc)
                VALUES ('reconciler_lock', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at_utc=excluded.updated_at_utc
                """,
                (payload, now_iso),
            )
            self._append_wal(conn, "reconciler.lock_acquired", {"owner": reconciler_id, "expires_at_utc": expires_iso})
            conn.execute("COMMIT")
            return True
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def release_reconciler_lock(self, reconciler_id: str) -> None:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT value FROM runner_meta WHERE key = 'reconciler_lock'").fetchone()
            if row is not None:
                cur = json.loads(row["value"])
                if cur.get("owner") == reconciler_id:
                    conn.execute("DELETE FROM runner_meta WHERE key = 'reconciler_lock'")
                    self._append_wal(conn, "reconciler.lock_released", {"owner": reconciler_id})
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Jobs table operations
    # ------------------------------------------------------------------
    def register_job(self, spec: JobSpec) -> JobRecord:
        now_iso = utc_now_iso()
        reuse_hash = spec.reuse_key.canonical_hash()
        exec_state: JobExecState = "authorized" if spec.authorized else "pending"
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            # If attempt > 1, enforce §8.2: previous attempt's lease MUST be disposed first.
            if spec.attempt > 1:
                active_prev = conn.execute(
                    """
                    SELECT lease_id, attempt, vm_state FROM vm_leases
                    WHERE job_id = ? AND attempt < ? AND vm_state NOT IN ('released', 'lost')
                    """,
                    (spec.job_id, spec.attempt),
                ).fetchall()
                if active_prev:
                    details = [(r["lease_id"], r["attempt"], r["vm_state"]) for r in active_prev]
                    raise LeaseFencingError(
                        f"cannot register attempt {spec.attempt} for job {spec.job_id}: "
                        f"prior lease(s) still active/unresolved: {details}"
                    )

            existing = conn.execute(
                "SELECT * FROM jobs WHERE job_id = ? AND attempt = ?", (spec.job_id, spec.attempt)
            ).fetchone()
            if existing is not None:
                if existing["reuse_key_hash"] != reuse_hash:
                    raise ValueError(
                        f"reuse key mismatch for existing ({spec.job_id}, attempt={spec.attempt}): "
                        f"{existing['reuse_key_hash']} != {reuse_hash}"
                    )
                conn.execute("COMMIT")
                return _row_to_job(existing)

            conn.execute(
                """
                INSERT INTO jobs (
                    job_id, attempt, reuse_key_hash, exec_state, authorized,
                    deadline_utc, budget_cu_reserve, result_json, late_results_json,
                    created_at_utc, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, '[]', ?, ?)
                """,
                (
                    spec.job_id,
                    spec.attempt,
                    reuse_hash,
                    exec_state,
                    1 if spec.authorized else 0,
                    spec.deadline_utc,
                    float(spec.budget_cu_reserve),
                    now_iso,
                    now_iso,
                ),
            )
            self._append_wal(
                conn,
                "job.registered",
                {
                    "reuse_key_hash": reuse_hash,
                    "exec_state": exec_state,
                    "authorized": spec.authorized,
                    "deadline_utc": spec.deadline_utc,
                    "budget_cu_reserve": spec.budget_cu_reserve,
                },
                job_id=spec.job_id,
                attempt=spec.attempt,
            )
            row = conn.execute(
                "SELECT * FROM jobs WHERE job_id = ? AND attempt = ?", (spec.job_id, spec.attempt)
            ).fetchone()
            conn.execute("COMMIT")
            return _row_to_job(row)
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def get_job(self, job_id: str, attempt: int) -> JobRecord | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM jobs WHERE job_id = ? AND attempt = ?", (job_id, attempt)
            ).fetchone()
            return _row_to_job(row) if row is not None else None
        finally:
            conn.close()

    def mark_job_cancelled(self, job_id: str, attempt: int, reason: str) -> JobRecord:
        now_iso = utc_now_iso()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM jobs WHERE job_id = ? AND attempt = ?", (job_id, attempt)
            ).fetchone()
            if row is None:
                raise KeyError(f"unknown job ({job_id}, attempt={attempt})")
            # Always revoke authorization and mark cancelled BEFORE touching remote VM.
            new_state = row["exec_state"] if row["exec_state"] in ("completed",) else "cancelled"
            conn.execute(
                """
                UPDATE jobs
                SET exec_state = ?, authorized = 0, updated_at_utc = ?
                WHERE job_id = ? AND attempt = ?
                """,
                (new_state, now_iso, job_id, attempt),
            )
            self._append_wal(
                conn,
                "job.cancelled_local",
                {"previous_state": row["exec_state"], "new_state": new_state, "reason": reason},
                job_id=job_id,
                attempt=attempt,
            )
            updated = conn.execute(
                "SELECT * FROM jobs WHERE job_id = ? AND attempt = ?", (job_id, attempt)
            ).fetchone()
            conn.execute("COMMIT")
            return _row_to_job(updated)
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def set_job_state(
        self,
        job_id: str,
        attempt: int,
        exec_state: JobExecState,
        *,
        authorized: bool | None = None,
        result: dict[str, Any] | None = None,
    ) -> tuple[JobRecord, bool]:
        """Update job execution state.

        Returns `(record, late_rejected)`. If the job is already cancelled/expired/failed
        and a caller tries to promote a `completed` result, it is quarantined into
        `late_results_json` and NEVER promoted to `result_json` (§8.2).
        """
        now_iso = utc_now_iso()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM jobs WHERE job_id = ? AND attempt = ?", (job_id, attempt)
            ).fetchone()
            if row is None:
                raise KeyError(f"unknown job ({job_id}, attempt={attempt})")

            cur_state = row["exec_state"]
            # Check if a newer attempt already exists for this job_id (forbid cross-attempt promotion).
            newer = conn.execute(
                "SELECT MAX(attempt) AS max_att FROM jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            is_superseded = newer is not None and int(newer["max_att"]) > attempt

            if exec_state == "completed" and (cur_state in ("cancelled", "expired", "failed") or is_superseded):
                late_list = json.loads(row["late_results_json"])
                late_list.append(
                    {
                        "recorded_at_utc": now_iso,
                        "cur_state": cur_state,
                        "superseded": is_superseded,
                        "payload": result,
                    }
                )
                conn.execute(
                    "UPDATE jobs SET late_results_json = ?, updated_at_utc = ? WHERE job_id = ? AND attempt = ?",
                    (json.dumps(late_list, sort_keys=True), now_iso, job_id, attempt),
                )
                self._append_wal(
                    conn,
                    "job.late_result_quarantined",
                    {"cur_state": cur_state, "superseded": is_superseded},
                    job_id=job_id,
                    attempt=attempt,
                )
                updated = conn.execute(
                    "SELECT * FROM jobs WHERE job_id = ? AND attempt = ?", (job_id, attempt)
                ).fetchone()
                conn.execute("COMMIT")
                return _row_to_job(updated), True

            new_auth = int(row["authorized"]) if authorized is None else (1 if authorized else 0)
            res_json = row["result_json"] if result is None else json.dumps(result, sort_keys=True)
            conn.execute(
                """
                UPDATE jobs
                SET exec_state = ?, authorized = ?, result_json = ?, updated_at_utc = ?
                WHERE job_id = ? AND attempt = ?
                """,
                (exec_state, new_auth, res_json, now_iso, job_id, attempt),
            )
            self._append_wal(
                conn,
                "job.state_changed",
                {"from": cur_state, "to": exec_state, "authorized": bool(new_auth)},
                job_id=job_id,
                attempt=attempt,
            )
            updated = conn.execute(
                "SELECT * FROM jobs WHERE job_id = ? AND attempt = ?", (job_id, attempt)
            ).fetchone()
            conn.execute("COMMIT")
            return _row_to_job(updated), False
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def record_shard_result(
        self,
        job_id: str,
        attempt: int,
        shard_id: str,
        payload_sha256: str,
        payload: dict[str, Any],
        *,
        validated: bool,
    ) -> bool:
        """Persist one validated shard result if the job is still authorized/running.

        Returns False and quarantines as late reply if job was cancelled/expired/superseded.
        """
        now_iso = utc_now_iso()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM jobs WHERE job_id = ? AND attempt = ?", (job_id, attempt)
            ).fetchone()
            if row is None:
                raise KeyError(f"unknown job ({job_id}, attempt={attempt})")
            newer = conn.execute(
                "SELECT MAX(attempt) AS max_att FROM jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            is_superseded = newer is not None and int(newer["max_att"]) > attempt

            if row["exec_state"] in ("cancelled", "expired", "failed") or is_superseded:
                late_list = json.loads(row["late_results_json"])
                late_list.append(
                    {
                        "recorded_at_utc": now_iso,
                        "shard_id": shard_id,
                        "cur_state": row["exec_state"],
                        "superseded": is_superseded,
                        "payload": payload,
                    }
                )
                conn.execute(
                    "UPDATE jobs SET late_results_json = ?, updated_at_utc = ? WHERE job_id = ? AND attempt = ?",
                    (json.dumps(late_list, sort_keys=True), now_iso, job_id, attempt),
                )
                self._append_wal(
                    conn,
                    "shard.late_quarantined",
                    {"shard_id": shard_id, "cur_state": row["exec_state"]},
                    job_id=job_id,
                    attempt=attempt,
                )
                conn.execute("COMMIT")
                return False

            conn.execute(
                """
                INSERT INTO shard_results (
                    job_id, attempt, shard_id, payload_sha256, validated, payload_json, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id, attempt, shard_id) DO UPDATE SET
                    payload_sha256 = excluded.payload_sha256,
                    validated = excluded.validated,
                    payload_json = excluded.payload_json
                """,
                (
                    job_id,
                    attempt,
                    shard_id,
                    payload_sha256,
                    1 if validated else 0,
                    json.dumps(payload, sort_keys=True),
                    now_iso,
                ),
            )
            self._append_wal(
                conn,
                "shard.persisted",
                {"shard_id": shard_id, "payload_sha256": payload_sha256, "validated": validated},
                job_id=job_id,
                attempt=attempt,
            )
            conn.execute("COMMIT")
            return True
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # vm_leases table operations (WAL-first before any remote assign)
    # ------------------------------------------------------------------
    def prepare_lease_wal(
        self,
        *,
        job_id: str,
        attempt: int,
        lease_spec: LeaseSpec,
        owner_token: str,
    ) -> LeaseRecord:
        """Persist deterministic (nbh, variant, accelerator, shape) BEFORE calling Client.assign()."""
        now_iso = utc_now_iso()
        nbh = str(derive_nbh(job_id, attempt))
        lease_id = f"lease-{job_id}-a{attempt}"
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT * FROM vm_leases WHERE lease_id = ?", (lease_id,)).fetchone()
            if existing is not None:
                # Single lease holder fencing check.
                if existing["owner_token"] != owner_token:
                    raise LeaseFencingError(
                        f"lease {lease_id} owned by {existing['owner_token']!r}, not {owner_token!r}"
                    )
                if (
                    existing["nbh"] != nbh
                    or existing["variant"] != lease_spec.variant
                    or existing["accelerator"] != lease_spec.accelerator
                    or existing["shape"] != lease_spec.shape
                ):
                    raise ValueError(f"lease 4-tuple mismatch for existing {lease_id}")
                conn.execute(
                    "UPDATE vm_leases SET owner_heartbeat_utc = ?, updated_at_utc = ? WHERE lease_id = ?",
                    (now_iso, now_iso, lease_id),
                )
                row = conn.execute("SELECT * FROM vm_leases WHERE lease_id = ?", (lease_id,)).fetchone()
                conn.execute("COMMIT")
                return _row_to_lease(row)

            conn.execute(
                """
                INSERT INTO vm_leases (
                    lease_id, job_id, attempt, nbh, variant, accelerator, shape,
                    vm_state, endpoint, proxy_url, proxy_token, proxy_token_expires_at_utc,
                    owner_token, owner_heartbeat_utc, created_at_utc, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'wal_pending', NULL, NULL, NULL, NULL, ?, ?, ?, ?)
                """,
                (
                    lease_id,
                    job_id,
                    attempt,
                    nbh,
                    lease_spec.variant,
                    lease_spec.accelerator,
                    lease_spec.shape,
                    owner_token,
                    now_iso,
                    now_iso,
                    now_iso,
                ),
            )
            self._append_wal(
                conn,
                "lease.wal_prepared",
                {
                    "nbh": nbh,
                    "variant": lease_spec.variant,
                    "accelerator": lease_spec.accelerator,
                    "shape": lease_spec.shape,
                    "owner_token": owner_token,
                },
                lease_id=lease_id,
                job_id=job_id,
                attempt=attempt,
            )
            row = conn.execute("SELECT * FROM vm_leases WHERE lease_id = ?", (lease_id,)).fetchone()
            conn.execute("COMMIT")
            return _row_to_lease(row)
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def mark_lease_allocating(self, lease_id: str, owner_token: str) -> LeaseRecord:
        now_iso = utc_now_iso()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM vm_leases WHERE lease_id = ?", (lease_id,)).fetchone()
            if row is None:
                raise KeyError(f"unknown lease {lease_id}")
            if row["owner_token"] != owner_token:
                raise LeaseFencingError(f"lease {lease_id} owned by {row['owner_token']!r}, not {owner_token!r}")
            conn.execute(
                """
                UPDATE vm_leases
                SET vm_state = 'allocating', owner_heartbeat_utc = ?, updated_at_utc = ?
                WHERE lease_id = ?
                """,
                (now_iso, now_iso, lease_id),
            )
            self._append_wal(
                conn,
                "lease.allocating",
                {
                    "nbh": row["nbh"],
                    "variant": row["variant"],
                    "accelerator": row["accelerator"],
                    "shape": row["shape"],
                },
                lease_id=lease_id,
                job_id=row["job_id"],
                attempt=int(row["attempt"]),
            )
            updated = conn.execute("SELECT * FROM vm_leases WHERE lease_id = ?", (lease_id,)).fetchone()
            conn.execute("COMMIT")
            return _row_to_lease(updated)
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def record_lease_assigned(
        self,
        lease_id: str,
        *,
        owner_token: str | None,
        endpoint: str,
        proxy_url: str,
        proxy_token: str,
        token_expires_at_utc: str,
    ) -> LeaseRecord:
        now_iso = utc_now_iso()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM vm_leases WHERE lease_id = ?", (lease_id,)).fetchone()
            if row is None:
                raise KeyError(f"unknown lease {lease_id}")
            if owner_token is not None and row["owner_token"] != owner_token:
                raise LeaseFencingError(f"lease {lease_id} owned by {row['owner_token']!r}, not {owner_token!r}")
            conn.execute(
                """
                UPDATE vm_leases
                SET vm_state = 'assigned',
                    endpoint = ?,
                    proxy_url = ?,
                    proxy_token = ?,
                    proxy_token_expires_at_utc = ?,
                    owner_heartbeat_utc = ?,
                    updated_at_utc = ?
                WHERE lease_id = ?
                """,
                (endpoint, proxy_url, proxy_token, token_expires_at_utc, now_iso, now_iso, lease_id),
            )
            self._append_wal(
                conn,
                "lease.assigned",
                {"endpoint": endpoint, "proxy_url": proxy_url, "expires_at_utc": token_expires_at_utc},
                lease_id=lease_id,
                job_id=row["job_id"],
                attempt=int(row["attempt"]),
            )
            updated = conn.execute("SELECT * FROM vm_leases WHERE lease_id = ?", (lease_id,)).fetchone()
            conn.execute("COMMIT")
            return _row_to_lease(updated)
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def update_lease_token(
        self,
        lease_id: str,
        *,
        proxy_url: str,
        proxy_token: str,
        token_expires_at_utc: str,
    ) -> LeaseRecord:
        now_iso = utc_now_iso()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM vm_leases WHERE lease_id = ?", (lease_id,)).fetchone()
            if row is None:
                raise KeyError(f"unknown lease {lease_id}")
            conn.execute(
                """
                UPDATE vm_leases
                SET proxy_url = ?, proxy_token = ?, proxy_token_expires_at_utc = ?, updated_at_utc = ?
                WHERE lease_id = ?
                """,
                (proxy_url, proxy_token, token_expires_at_utc, now_iso, lease_id),
            )
            self._append_wal(
                conn,
                "lease.token_refreshed",
                {"endpoint": row["endpoint"], "expires_at_utc": token_expires_at_utc},
                lease_id=lease_id,
                job_id=row["job_id"],
                attempt=int(row["attempt"]),
            )
            updated = conn.execute("SELECT * FROM vm_leases WHERE lease_id = ?", (lease_id,)).fetchone()
            conn.execute("COMMIT")
            return _row_to_lease(updated)
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def set_lease_state(
        self,
        lease_id: str,
        vm_state: VmLeaseState,
        *,
        detail: dict[str, Any] | None = None,
        endpoint: str | None = None,
    ) -> LeaseRecord:
        now_iso = utc_now_iso()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM vm_leases WHERE lease_id = ?", (lease_id,)).fetchone()
            if row is None:
                raise KeyError(f"unknown lease {lease_id}")
            ep = endpoint if endpoint is not None else row["endpoint"]
            conn.execute(
                "UPDATE vm_leases SET vm_state = ?, endpoint = ?, updated_at_utc = ? WHERE lease_id = ?",
                (vm_state, ep, now_iso, lease_id),
            )
            self._append_wal(
                conn,
                f"lease.{vm_state}",
                {"from": row["vm_state"], "to": vm_state, "endpoint": ep, **(detail or {})},
                lease_id=lease_id,
                job_id=row["job_id"],
                attempt=int(row["attempt"]),
            )
            updated = conn.execute("SELECT * FROM vm_leases WHERE lease_id = ?", (lease_id,)).fetchone()
            conn.execute("COMMIT")
            return _row_to_lease(updated)
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def get_lease(self, lease_id: str) -> LeaseRecord | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM vm_leases WHERE lease_id = ?", (lease_id,)).fetchone()
            return _row_to_lease(row) if row is not None else None
        finally:
            conn.close()

    def get_lease_for_job(self, job_id: str, attempt: int) -> LeaseRecord | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM vm_leases WHERE job_id = ? AND attempt = ?", (job_id, attempt)
            ).fetchone()
            return _row_to_lease(row) if row is not None else None
        finally:
            conn.close()

    def list_leases(self, *, active_only: bool = False) -> list[LeaseRecord]:
        conn = self._connect()
        try:
            if active_only:
                rows = conn.execute(
                    "SELECT * FROM vm_leases WHERE vm_state NOT IN ('released', 'lost') ORDER BY created_at_utc ASC"
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM vm_leases ORDER BY created_at_utc ASC").fetchall()
            return [_row_to_lease(r) for r in rows]
        finally:
            conn.close()

    def known_managed_endpoints(self) -> set[str]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT endpoint FROM vm_leases WHERE endpoint IS NOT NULL").fetchall()
            return {str(r["endpoint"]) for r in rows}
        finally:
            conn.close()
