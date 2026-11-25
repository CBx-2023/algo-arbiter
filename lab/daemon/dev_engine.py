"""Approved D3 dev inputs and execution of one immutable, isolated Docker child."""
import json
from pathlib import Path, PurePosixPath
import re

from jsonschema import ValidationError

from lab.dataset.verify import pinned, sha
from .policy import ServiceError, digest

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "packages/scheduling"
GEN_DEV = PACKAGE / "generator/v1/dev"
# Admission is an allowlist of immutable *catalogs*. Neither an arbitrary path nor
# a digest found elsewhere in the repository confers access to a dataset.
GEN_CATALOG = "sha256:53b958d5dfcec4545857097c6a413d45115cfbd58096ad5e2d39ff3a8a31839b"
LOG_LIMIT = 16 * 1024


def _inputs(catalog, instance):
    lock = json.loads((PACKAGE / "releases.lock.json").read_bytes())
    tiny = lock["releases"]["tiny-v1.1"]["catalog"]
    if catalog == tiny["sha256"]:
        raw = pinned(PACKAGE, tiny, "releases/tiny-v1.1/catalog.json")
        for item in json.loads(raw)["entries"]:
            if item["partition"] == "tiny" and item["instance"]["sha256"] == instance:
                return raw, pinned(PACKAGE, item["instance"]), pinned(PACKAGE, item["rules"])
    elif catalog == GEN_CATALOG:
        from packages.scheduling.generator.core import make_ding_m0_rules
        raw = pinned(GEN_DEV, {"path": "catalog.json", "sha256": GEN_CATALOG})
        obj = json.loads(raw)
        rules_id = "ding-m0-per-unit-at-batch-none"  # D-008
        for item in obj["entries"]:
            if item["namespace"] == "dev" and item["instance_digest"] == instance:
                data = pinned(GEN_DEV, {"path": item["path"], "sha256": instance},
                              f"instances/{instance[7:]}.json")
                rules = make_ding_m0_rules(rules_id=rules_id, transport_time="per_unit_at_batch")
                encoded = json.dumps(rules, sort_keys=True, separators=(",", ":")).encode()
                if sha(encoded) != obj["compatible_ding_m0_rules_digests"][rules_id]:
                    raise RuntimeError("approved development rules digest mismatch")
                return raw, data, encoded
    raise ServiceError("denied", "instance is not in the approved development catalog")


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
    if executable.startswith(("/solver/", "/work/", "./")):
        member = executable.removeprefix("/solver/").removeprefix("/work/").removeprefix("./")
        if member in files and executable in ("/solver/" + member, "/work/" + member, "./" + member):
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
            return {"status": "failed", "reason": "interrupted_before_runner_attempt",
                    "runner_run_id": None, "verdict": "infra_failure", "objective": None,
                    "selection_digest": None, "verdict_digest": None,
                    "usage": None, "logs": {"progress": "", "truncated": False, "limit_bytes": LOG_LIMIT}}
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
