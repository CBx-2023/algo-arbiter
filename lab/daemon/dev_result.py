"""Public failure projection shared by queued and Runner-backed outcomes."""
LOG_LIMIT = 16 * 1024


def failure(reason, *, started=None, result=None):
    record = dict(result or {})
    record.pop("detail", None)
    usage = record.get("usage")
    if started is False:
        usage = {"cpu_seconds": 0, "wall_seconds": 0}
    logs = {"progress": "", "truncated": False, "limit_bytes": LOG_LIMIT}
    logs.update(record.get("logs") or {})
    return {**record, "status": "failed", "reason": reason, "attempt_started": started,
            "runner_run_id": record.get("runner_run_id"),
            "runner_state": record.get("runner_state", "infra_failure"),
            "verdict": "infra_failure", "objective": None,
            "selection_digest": record.get("selection_digest"), "verdict_digest": record.get("verdict_digest"),
            "selection": record.get("selection"), "selected_seq": record.get("selected_seq"),
            "usage": usage, "logs": logs}


def projection(record):
    if record["status"] != "failed":
        return record
    reason = record.get("reason") or record.get("detail") or "runner_infrastructure_failure"
    if reason == "card deadline before launch":
        reason = "deadline_before_launch"
    return failure(reason, started=record.get("attempt_started"), result=record)
