"""Approved D3 dev inputs and execution of one immutable, isolated Docker child."""
import json
from pathlib import Path, PurePosixPath
import re

from jsonschema import ValidationError

from lab.dataset.verify import sha
from .policy import ServiceError, digest

# The M1-8 benchmark also consumes these pinned input identifiers and bytes.
from .catalogs import GEN_CATALOG, GEN_DEV, input_bytes as _inputs

LOG_LIMIT = 16 * 1024


def resolve_input(card, catalog, instance):
    if {"kind": "dataset", "digest": catalog} not in card["inputs"]:
        raise ServiceError("denied", "development catalog is not bound to the card")
    _, data, rules = _inputs(catalog, instance)
    return {"catalog": catalog, "instance": sha(data), "rules": sha(rules)}


def _runspec(job):
    return {
        "schema": "lab/runspec@4", "idempotency_key": job["dev_run_id"],
        "package": job["catalog"], "rules": job["rules"], "instances": [job["instance"]],
        "artifact": {"bundle": job["bundle"], "entry": job["entry"], "resources": []},
        "params": job["params"], "seeds": [job["seed"]], "design": "cross",
        "protocol": {"mode": "oneshot", "selection": "best_valid_before_deadline",
                     "max_candidates": 1, "min_interval_ms": 0, "max_candidate_bytes": 4 * 1048576,
                     "max_total_candidate_bytes": 4 * 1048576, "max_rejections": 16,
                     "close_tolerance_ms": 150},
        "budget": {"scope": "per_child_run", "cpu_seconds": job["cpu_seconds"],
                   "wall_seconds": job["wall_seconds"], "total_wall_seconds": job["wall_seconds"],
                   "mem_mib": 256, "threads": 1, "counted_phases": ["load", "solve"]},
    }


def validate_run_options(source_ledger, bundle, entry, params, seed):
    """Check client-controlled runspec fields and bind the executable to the captured bundle."""
    from lab.runner.core import validators
    from lab.runner.intake import frozen
    schema = validators()["lab/runspec@4"]
    try:
        for key, value in (("artifact", {"bundle": bundle, "entry": entry, "resources": []}),
                           ("params", params), ("seeds", [seed])):
            schema.evolve(schema=schema.schema["properties"][key]).validate(value)
        frozen.strict_loads(frozen.jcs(params))
        if type(seed) is not int:
            raise ValueError("expected integer seed")
    except (ValueError, TypeError, ValidationError) as exc:
        raise ServiceError("invalid_request", "invalid entry, parameters or seed") from exc

    files = json.loads(source_ledger.get(bundle))["files"]
    # A binary or script with a shebang may be run directly from the bundle.
    # Require a path for direct execution so PATH cannot select a system binary.
    executable = entry[0]
    for prefix in ("/solver/", "/work/", "./"):
        if executable.startswith(prefix) and executable[len(prefix):] in files:
            return
    if executable != "python3":
        raise ServiceError("invalid_entry", "entry must name a workspace executable or Python module/script")
    args = iter(entry[1:])
    arg = next(args, None)
    isolated = False
    while arg in ("-B", "-I", "-S"):
        isolated |= arg == "-I"
        arg = next(args, None)
    if arg == "-m" and not isolated:
        module = next(args, "")
        if re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", module, re.ASCII):
            path = module.replace(".", "/")
            if path + ".py" in files or path + "/__main__.py" in files:
                return
    elif arg and not arg.startswith("-"):
        name = arg.removeprefix("/solver/") if arg.startswith("/solver/") else arg.removeprefix("/work/")
        if not PurePosixPath(name).is_absolute() and name in files and name.endswith(".py"):
            return
    raise ServiceError("invalid_entry", "entry must name a Python file or module in this bundle")


def _logs(folder):
    # WP2 freezes the output and copies only regular files into daemon-owned L0.
    # Read a fixed name in that snapshot, never the live solver mount.
    log = folder / ".docker/snapshot/progress.jsonl"
    try:
        with log.open("rb") as f:
            raw = f.read(LOG_LIMIT + 1)
    except FileNotFoundError:
        raw = b""
    return {"progress": raw[:LOG_LIMIT].decode("utf-8", errors="ignore"),
            "truncated": len(raw) > LOG_LIMIT, "limit_bytes": LOG_LIMIT}


def execute(l0, source_ledger, job, *, recovering=False):
    """Blocking worker. Every dev ID owns a private Runner L0 and exactly one attempt."""
    from lab.cli.__main__ import judge_run
    from lab.runner import Runner
    from lab.runner.docker_backend import DockerBackend

    runner = Runner(l0, backend=DockerBackend())
    if recovering:
        # The original daemon thread is dead. Only the detached Docker broker
        # can persist. Never submit another run or create a fresh attempt here.
        runner.recover()
        outcomes = runner.ledger.records("run-outcomes")
        if not outcomes:
            if runner.ledger.records("attempt-plans"):
                raise RuntimeError("Runner attempt remains unsettled after recovery")
            # A plan durably precedes provisioning. Its absence proves this
            # admission never reached an attempt; no CPU, wall or run was spent.
            return {"status": "failed", "reason": "interrupted_before_runner_attempt", "attempt_started": False,
                    "runner_run_id": None, "verdict": "infra_failure", "objective": None,
                    "selection_digest": None, "verdict_digest": None,
                    "usage": {"cpu_seconds": 0, "wall_seconds": 0}, "logs": {"progress": "", "truncated": False, "limit_bytes": LOG_LIMIT}}
        outcome, = outcomes
        rid = outcome["run_id"]
    else:
        raw_catalog, inst, rules = _inputs(job["catalog"], job["instance"])
        if runner.ledger.put(raw_catalog) != job["catalog"]:
            raise RuntimeError("catalog changed after admission")
        if runner.register(json.loads(inst), json.loads(rules)) != (job["instance"], job["rules"]):
            raise RuntimeError("registered input differs from admitted input")
        manifest = source_ledger.get(job["bundle"])
        for expected in json.loads(manifest)["files"].values():
            if runner.ledger.put(source_ledger.get(expected)) != expected:
                raise RuntimeError("copied bundle member digest mismatch")
        if runner.ledger.put(manifest) != job["bundle"]:
            raise RuntimeError("copied bundle digest mismatch")
        submitted = runner.submit(_runspec(job))
        if submitted["errors"]:
            raise RuntimeError("sealed runspec failed Runner admission")
        rid, = submitted["new"] + submitted["reused"]
        outcome = runner.run(rid)

    result = {"runner_run_id": rid, "runner_state": outcome["state"],
              "selection_digest": None, "verdict_digest": None,
              "budget_exhausted": outcome.get("budget_exhausted"),
              "usage": None, "logs": _logs(runner.root / "attempts" / rid / "1")}
    if outcome.get("usage"):
        use = outcome["usage"]
        result["usage"] = {k: use[k] for k in
                           ("cpu_seconds", "wall_seconds", "memory_peak_bytes", "output_bytes", "source")}
    closes = runner.ledger.records("attempt-close")
    if not closes:
        return dict(result, status="failed", verdict="infra_failure", objective=None,
                    reason="runner_failed_before_attempt_close")
    if result["usage"] is not None:
        # Docker reports solver-side elapsed time after releasing the gate.
        # The card also pays for staging/provisioning under total_wall_seconds.
        plan, = runner.ledger.records("attempt-plans")
        close, = closes
        result["usage"]["solver_wall_seconds"] = result["usage"]["wall_seconds"]
        result["usage"]["wall_seconds"] = (close["confirmed_ms"] - plan["start_ms"]) / 1000
        if outcome["state"] == "completed" and close["kind"] == "exit":
            # Q follows the trusted observation of a natural exit; Q..F is
            # the cost of confirming closure rather than further solver work.
            result["usage"]["wall_to_exit_seconds"] = (close["requested_ms"] - plan["start_ms"]) / 1000

    # The referee derives verdicts and the signed selection from captured bytes.
    judge_run(l0, rid)
    selection, = runner.ledger.records("selections")
    # Preserve the actual Referee publications in the daemon CAS as well as
    # the per-run ledger. A freeze receipt can reference these exact bytes.
    result["selection_digest"] = source_ledger.put(runner.ledger.get(digest(selection)))
    seq = selection["selected_seq"]
    # A rejected oneshot candidate may have an actual verdict but no winner.
    observed = runner.ledger.records("verdicts")
    witness = next((v for v in observed if seq is None or v["candidate_seq"] == seq), None)
    if witness is not None:
        result["verdict_digest"] = source_ledger.put(runner.ledger.get(digest(witness)))
    verdict = witness["status"] if witness else selection["outcome"]
    status = "completed"
    if outcome["state"] == "infra_failure" or selection["outcome"] == "infra_failure":
        verdict, status = "infra_failure", "failed"
    return dict(result, status=status, verdict=verdict,
                objective=witness["objective"] if seq is not None else None,
                selection=selection["outcome"], selected_seq=seq)
