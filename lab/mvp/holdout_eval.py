"""MVP line B: paired holdout evaluation of a frozen candidate against the BGA baseline.

`run_holdout_comparison` runs both solver bundles on every (holdout instance x algorithm seed)
pair, only in the study's private holdout Runner (`Holdout(authority).runner_path(study)`) with
`DockerBackend`, judges only through the Referee production entry points (`judge_capture`,
`publish_verdict`, `select_attempt`) and returns per-pair results bound to verdict digests.
`decide` applies the preregistered decision rule `RULE` (docs/reports/MVP-B.md).

Restartable: every step is keyed in the holdout Runner L0. A rerun on the same study submits
idempotently (same keys, same specs, so admission returns `reused`), drives orphaned attempts
with `Runner.recover`, runs only attempts that never started, and re-judges nothing that is
already published (`existing`). Nothing is redrawn and no pair is counted twice.

Containment: all writes go to the holdout authority directory (whose private Runner L0 lives
inside it) plus the DockerBackend's own per-attempt broker sockets, which it removes. This module
prints and logs nothing, so holdout instance bytes cannot reach stdout, stderr or the repository.
"""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
import json
import math
from pathlib import Path
import random
import threading
import time

from lab.compare.dispatch import SPACING_MS
from lab.compare.stats import midranks
from lab.holdout.service import Holdout, HoldoutError
from lab.ledger import IntegrityError
from lab.referee import Referee
from lab.runner import Runner
from lab.runner.core import RunnerError
from lab.runner.docker_backend import DockerBackend
from lab.runner.intake import frozen

ROOT = Path(__file__).resolve().parents[2]
SEEDS = (1001, 1002, 1003)
MAX_CONCURRENCY = 4            # D-009: one fixed level per report, at most 4
MAX_ATTEMPTS = 2               # D-007: one explicit retry, and only after infra_failure
ORDER_SEED = 20261127          # fixed dispatch order (blocks of instance x seed, arms interleaved)
ARMS = ("candidate", "baseline")

BGA_BUNDLE_FILES = tuple(f"solvers/bga/{name}.py" for name in
                         ("__init__", "__main__", "model", "decoder", "bga", "cli"))
BGA_ENTRY = ["python3", "-B", "-m", "solvers.bga"]
BGA_PARAMS_FAKE = {"pop_size": 10, "max_iter": 10, "decoder": "faithful"}
BGA_PARAMS_REAL = {"pop_size": 40, "max_iter": 100, "decoder": "faithful"}
BUDGET_FAKE = {"cpu_seconds": 60, "wall_seconds": 45, "total_wall_seconds": 60, "mem_mib": 512}
BUDGET_REAL = {"cpu_seconds": 240, "wall_seconds": 180, "total_wall_seconds": 210, "mem_mib": 512}
BUDGET_KEYS = frozenset(BUDGET_FAKE)

# One candidate per run: the Runner captures only /output/solution.json after the solver exits or
# is frozen at its deadline; the Referee judges at most one receipt per attempt. Same values as the
# daemon's dev.run oneshot protocol; close tolerance per D-005/D-009.
PROTOCOL = {"mode": "oneshot", "selection": "best_valid_before_deadline", "max_candidates": 1,
            "min_interval_ms": 0, "max_candidate_bytes": 4 * 1048576,
            "max_total_candidate_bytes": 4 * 1048576, "max_rejections": 16, "close_tolerance_ms": 150}

# The preregistered decision rule. Plain JSON (strings, integers, lists, null; no floats) so the
# study file can embed it and digest it with an integer-only canonical JSON before any data exists.
RULE = {
    "id": "mvp-paired-signflip@1",
    "metric": "referee-signed objective of the selected candidate (ticks; lower is better)",
    "selection": "best_valid_before_deadline (sealed in each run's protocol)",
    "pairing": {"unit": "holdout instance x algorithm seed", "block": "holdout instance",
                "seeds": list(SEEDS)},
    "delta": "candidate - baseline",
    "failures": {
        "candidate_without_valid_selection": "+inf",
        "baseline_without_valid_selection": "-inf",
        "both_without_valid_selection": "0",
        "infra_failure": "at most one retry (attempt 2, D-007); if it persists the study is inconclusive",
    },
    "test": {
        "name": "exact within-instance signed-rank sign-flip test",
        "zeros": "dropped",
        "scores": "midranks of |delta| among the nonzero pairs of the same instance; +-inf rank highest",
        "statistic": "T = sum over nonzero pairs of sign(delta) * score",
        "null": "independent fair sign flips of every nonzero pair (arms exchangeable within a pair)",
        "alternative": "less (candidate smaller)",
        "p_value": "P(T* <= T) by exact enumeration; 1 when no pair is nonzero",
        "randomization": None,
    },
    "alpha": "0.05",
    "conclusion": {
        "inconclusive": "any pair with a persisting infra_failure",
        "supported": "otherwise, p < alpha and median(delta) < 0",
        "not_supported": "otherwise",
    },
}
# Keys of RULE that are design parameters; every other field names the fixed method of this id.
_RULE_PARAMETERS = ("pairing", "alpha")


class EvalError(ValueError):
    """A precondition or input refusal. Messages contain no holdout instance content."""


# ------------------------------------------------------------------------------------ inputs
def bga_baseline(params=None):
    """The BGA baseline artifact from this checkout (the M1-11 bundle files)."""
    return {"files": {rel: (ROOT / rel).read_bytes() for rel in BGA_BUNDLE_FILES},
            "entry": list(BGA_ENTRY), "params": dict(BGA_PARAMS_FAKE if params is None else params)}


def _artifact(art, arm):
    if not isinstance(art, dict) or set(art) != {"files", "entry", "params"}:
        raise EvalError(f"{arm}: expected {{files, entry, params}}")
    files, entry, params = art["files"], art["entry"], art["params"]
    if (not isinstance(files, dict) or not files
            or not all(isinstance(k, str) and isinstance(v, bytes) for k, v in files.items())):
        raise EvalError(f"{arm}: files must map relative paths to bytes")
    if not isinstance(entry, list) or not entry or not all(isinstance(x, str) for x in entry):
        raise EvalError(f"{arm}: entry must be a nonempty argv list")
    if not isinstance(params, dict):
        raise EvalError(f"{arm}: params must be an object")
    if params.get("mode", "oneshot") != "oneshot":
        raise EvalError(f"{arm}: the holdout protocol is oneshot; params.mode must be absent or 'oneshot'")
    # The Runner does not tell the solver its protocol; BGA reads it from params (default anytime).
    # The same override applies to both arms and is recorded in the result.
    return {"files": dict(files), "entry": list(entry), "params": {**params, "mode": "oneshot"}}


def _budget(budget):
    if not isinstance(budget, dict) or set(budget) != BUDGET_KEYS:
        raise EvalError(f"budget needs exactly {sorted(BUDGET_KEYS)}")
    if any(type(v) is not int or v < 1 for v in budget.values()) or budget["mem_mib"] < 64:
        raise EvalError("budget values must be positive integers (mem_mib >= 64)")
    return {"scope": "per_child_run", **budget, "threads": 1, "counted_phases": ["load", "solve"]}


def _seeds(seeds):
    seeds = list(seeds)
    if (not seeds or len(set(seeds)) != len(seeds)
            or any(type(s) is not int or not 0 <= s <= 2**32 - 1 for s in seeds)):
        raise EvalError("seeds must be distinct integers in [0, 2^32)")
    return seeds


def _derived_batch(holdout, study):
    """Precondition: the study's holdout batch is already derived. Never derives here."""
    root = holdout.runner_path(study)          # validates the identifier
    if not [r for r in holdout.ledger.records("holdout-batches") if r["study"] == study]:
        raise EvalError("the study's holdout batch has not been derived")
    # On a completed batch derive() needs no approval and writes nothing: it re-verifies the
    # commitment, the staged manifest and that the Runner holds exactly the frozen batch.
    derived = holdout.derive(study)
    manifest = json.loads(holdout.ledger.get(derived["batch"]))
    if frozen.digest(manifest) != derived["batch"] or len(manifest["entries"]) != derived["count"]:
        raise IntegrityError("holdout manifest differs from the derived batch")
    return root, derived, manifest


# ------------------------------------------------------------------------------------ running
def _runspec(study, arm, package, rules, bundle, art, instances, seeds, budget):
    return {"schema": "lab/runspec@4", "idempotency_key": f"mvp-holdout:{study}:{arm}",
            "package": package, "rules": rules, "instances": instances,
            "artifact": {"bundle": bundle, "entry": art["entry"], "resources": []},
            "params": art["params"], "seeds": seeds, "design": "cross",
            "protocol": dict(PROTOCOL), "budget": budget}


def _scheduled_runner(make, wall_seconds):
    """D-009 dispatch as in lab.compare.dispatch.retained_schedule, for any attempt number.

    One Runner is shared by all worker slots; manifest seals are serialized and each sealed
    deadline is placed at least SPACING_MS after the previous one.
    """
    gate = threading.Lock()
    last = {"deadline": 0}
    local = threading.local()

    class ScheduledRunner(Runner):
        def _publish(self, records):
            result = super()._publish(records)
            for stream, record, _ in records:
                if stream == "attempt-plans":
                    local.start, local.origin = record["start_ms"], record["monotonic_ns"]
                elif stream == "attempt-inputs-ready" and getattr(local, "start", None) is not None:
                    local.load = record["ready_ms"] - local.start
                elif stream == "manifests":
                    last["deadline"] = record["deadline_ms"]
                    if getattr(local, "locked", False):
                        local.locked = False
                        gate.release()
            return result

        def _at(self, stage):
            if stage == "before_manifest_seal":
                gate.acquire()
                local.locked = True
                start = getattr(local, "start", None)
                if start is not None:
                    now = start + (time.monotonic_ns() - local.origin) // 1_000_000
                    delay = last["deadline"] + SPACING_MS - (now + wall_seconds * 1000 - getattr(local, "load", 0))
                    if delay > 0:
                        time.sleep(delay / 1000)

    runner = make(ScheduledRunner)    # Holdout.runner(): DockerBackend only (R21-M3)

    def run(rid, attempt):
        local.locked = False
        local.start = None
        local.load = 0
        try:
            return runner.run(rid, attempt)
        finally:
            if local.locked:
                local.locked = False
                gate.release()

    return runner, run


def _attempt_state(runner):
    plans = defaultdict(set)
    for p in runner.ledger.records("attempt-plans"):
        plans[p["run_id"]].add(p["attempt"])
    finished = {(r["run_id"], r["attempt"]) for r in runner.ledger.records("runner-finished")}
    outcomes = {(r["run_id"], r["attempt"]): r for r in runner.ledger.records("run-outcomes")}
    return plans, finished, outcomes


RETRY_PAUSE_S = 5
RETRY_WAIT_S = 30


def await_docker(client=None, *, pause=RETRY_PAUSE_S, limit=RETRY_WAIT_S, sleep=time.sleep, clock=time.monotonic):
    """Before an infra retry: pause, then wait (bounded) until the Docker API answers /_ping. Returns readiness."""
    from lab.sandbox.docker_api import DockerClient, DockerError
    cli = client or DockerClient()
    sleep(pause)
    end = clock() + limit
    while True:
        try:
            cli._request("GET", "/_ping", expected=(200,), raw_response=True)
            return True
        except (DockerError, OSError):
            if clock() >= end:
                return False
            sleep(1)


def _execute(make, items, concurrency, wall_seconds):
    """Run every pair arm to a final attempt. Returns {run_id: retry refusal message}."""
    runner, run = _scheduled_runner(make, wall_seconds)
    plans, finished, outcomes = _attempt_state(runner)
    refusals = {}

    def drive(rid):
        attempts = plans.get(rid, set())
        n = max(attempts, default=0)
        if n and (rid, n) not in finished:
            return          # recover() could not settle it (e.g. unverifiable cleanup): stays infra
        if n and (outcomes.get((rid, n)) or {}).get("state") != "infra_failure":
            return
        while n < MAX_ATTEMPTS:
            n += 1
            if n > 1:
                await_docker()          # D-019: retry after the daemon answers again, not inside the same glitch
            try:
                out = run(rid, n)
            except RunnerError as exc:
                # D-007: e.g. the original absolute budget expired. A refused attempt leaves no
                # ledger identity, so a rerun is refused again in the same way.
                refusals[rid] = str(exc)
                return
            if out["state"] != "infra_failure":
                return

    order = list(items)
    blocks = defaultdict(list)
    for item in order:
        blocks[item["instance"], item["seed"]].append(item["run_id"])
    rng = random.Random(ORDER_SEED)
    groups = [blocks[k] for k in sorted(blocks)]
    rng.shuffle(groups)
    sequence = []
    for group in groups:
        rng.shuffle(group)
        sequence.extend(group)
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        for future in [pool.submit(drive, rid) for rid in sequence]:
            future.result()
    return refusals


def _judge(root, run_ids):
    """Judge every accepted receipt and select every closed attempt, through the production API."""
    referee = Referee(root)
    closes = {(c["run_id"], c["attempt"]) for c in referee.ledger.records("attempt-close")}
    judged = {(v["run_id"], v["attempt"], v["candidate_seq"]) for v in referee.ledger.records("verdicts")}
    selected = {(s["run_id"], s["attempt"]) for s in referee.ledger.records("selections")}
    receipts = defaultdict(list)
    for r in referee.ledger.records("receipts"):
        receipts[r["run_id"], r["attempt"]].append(r)
    wanted = set(run_ids)
    for rid, attempt in sorted(closes):
        if rid not in wanted:
            continue
        for r in sorted(receipts[rid, attempt], key=lambda r: r["seq"]):
            if r["status"] != "accepted" or (rid, attempt, r["seq"]) in judged:
                continue
            status = referee.publish_verdict(referee.judge_capture(rid, attempt, r["capture_id"]))
            if "conflict" in status:
                raise IntegrityError(f"{rid}/{attempt}: a different verdict is already published")
        if (rid, attempt) not in selected:
            referee.select_attempt(rid, attempt)


# ------------------------------------------------------------------------------------ results
def _side(rid, plans, outcomes, closes, selections, verdicts, refusals):
    attempts = sorted(plans.get(rid, ()))
    n = attempts[-1] if attempts else None
    outcome = outcomes.get((rid, n))
    selection = selections.get((rid, n))
    side = {"status": "infra_failure", "objective": None, "verdict": None, "run_id": rid,
            "attempt": n, "runner_state": outcome["state"] if outcome else None,
            "selection": frozen.digest(selection) if selection else None,
            "selection_outcome": selection["outcome"] if selection else None}
    if outcome is None or outcome["state"] == "infra_failure" or selection is None:
        pass
    elif selection["outcome"] == "selected":
        v = verdicts[(rid, n, selection["selected_seq"])]
        side.update(status="valid", objective=v["objective"], verdict=frozen.digest(v))
    elif selection["outcome"] != "infra_failure":
        side["status"] = "algorithm_failure"
        judged = [verdicts[(rid, n, c["seq"])] for c in selection["candidates"]]
        if judged:
            side["verdict"] = frozen.digest(judged[-1])
            side["verdict_status"] = judged[-1]["status"]
    history = [{"attempt": a, "state": outcomes[(rid, a)]["state"] if (rid, a) in outcomes else None,
                "detail": (outcomes.get((rid, a)) or {}).get("detail"),
                "closed": (rid, a) in closes} for a in attempts]
    infra = None
    if any(h["state"] in ("infra_failure", None) for h in history) or rid in refusals or not attempts:
        infra = {"run_id": rid, "attempts": history, "retry_refused": refusals.get(rid),
                 "resolved": side["status"] != "infra_failure"}
    return side, infra


def _delta(c, b):
    if "infra_failure" in (c["status"], b["status"]):
        return None
    if c["status"] == b["status"] == "valid":
        return c["objective"] - b["objective"]
    if c["status"] == "valid":
        return "-inf"
    if b["status"] == "valid":
        return "+inf"
    return 0


def run_holdout_comparison(authority, study, candidate, baseline, *, seeds=SEEDS,
                           concurrency=MAX_CONCURRENCY, budget):
    """Run, judge and pair the candidate and baseline on the derived holdout of `study`.

    `authority` is the holdout private root (`Holdout(authority)`); `candidate` and `baseline` are
    {"files": {relpath: bytes}, "entry": [...], "params": {...}}; `budget` is
    {"cpu_seconds", "wall_seconds", "total_wall_seconds", "mem_mib"} per child run.
    Returns strict-JSON data: {"pairs", "runs", "infra_failures", ...}.
    """
    seeds = _seeds(seeds)
    if type(concurrency) is not int or not 1 <= concurrency <= MAX_CONCURRENCY:
        raise EvalError(f"D-009: concurrency must be a fixed level in 1..{MAX_CONCURRENCY}")
    runspec_budget = _budget(budget)
    arts = {"candidate": _artifact(candidate, "candidate"), "baseline": _artifact(baseline, "baseline")}
    holdout = Holdout(authority)
    try:
        root, derived, manifest = _derived_batch(holdout, study)
    except HoldoutError as exc:
        raise EvalError(f"holdout precondition failed: {exc}") from None
    entries = manifest["entries"]
    instances = [e["instance"] for e in entries]

    # Settle attempts orphaned by a killed driver before admitting or starting anything.
    def make(runner_class=Runner):
        return holdout.runner(study, DockerBackend(), runner_class=runner_class)

    runner = make()
    runner.recover()

    specs, children = {}, []
    for arm in ARMS:
        art = arts[arm]
        # The package names the arm, so identical candidate and baseline bundles still get
        # distinct child run IDs and every pair compares two independent runs.
        package = runner.ledger.put(frozen.jcs({"schema": "lab/package-ref@0", "name": "mvp-holdout-eval",
                                                "study": study, "arm": arm, "batch": derived["batch"]}))
        spec = _runspec(study, arm, package, manifest["rules"], runner.bundle(art["files"]), art,
                        instances, seeds, runspec_budget)
        admitted = runner.submit(spec)
        if admitted["errors"]:
            raise EvalError(f"{arm}: Runner admission refused: {[code for code, _ in admitted['errors']]}")
        specs[arm] = spec
        for entry in entries:
            for seed in seeds:
                children.append({"arm": arm, "instance": entry["instance"], "seed": seed,
                                 "run_id": frozen.child_run_id(spec, entry["instance"], seed)})

    refusals = _execute(make, children, concurrency, runspec_budget["wall_seconds"])
    _judge(root, [c["run_id"] for c in children])

    plans, _, outcomes = _attempt_state(runner)
    closes = {(c["run_id"], c["attempt"]) for c in runner.ledger.records("attempt-close")}
    selections = {(s["run_id"], s["attempt"]): s for s in runner.ledger.records("selections")}
    verdicts = {(v["run_id"], v["attempt"], v["candidate_seq"]): v for v in runner.ledger.records("verdicts")}
    by_key = {(c["arm"], c["instance"], c["seed"]): c["run_id"] for c in children}
    pairs, infra_failures = [], []
    for entry in entries:
        for seed in seeds:
            row = {"index": entry["index"], "instance": entry["instance"], "stratum": entry["stratum"],
                   "seed": seed}
            for arm in ARMS:
                side, infra = _side(by_key[arm, entry["instance"], seed], plans, outcomes, closes,
                                    selections, verdicts, refusals)
                row[arm] = side
                if infra:
                    infra_failures.append({"arm": arm, "instance": entry["instance"], "seed": seed, **infra})
            row["delta"] = _delta(row["candidate"], row["baseline"])
            pairs.append(row)

    runs = {"protocol": dict(PROTOCOL), "budget": runspec_budget, "seeds": seeds,
            "concurrency": concurrency, "spacing_ms": SPACING_MS, "order_seed": ORDER_SEED,
            "planned": len(children), "attempts": sum(len(plans.get(c["run_id"], ())) for c in children),
            "ledger_streams": runner.ledger.verify()}
    for arm in ARMS:
        spec = specs[arm]
        states = defaultdict(int)
        for pair in pairs:
            states[pair[arm]["status"]] += 1
        runs[arm] = {"idempotency_key": spec["idempotency_key"], "spec": frozen.spec_digest(spec),
                     "bundle": spec["artifact"]["bundle"], "entry": spec["artifact"]["entry"],
                     "params": spec["params"], "children": len(entries) * len(seeds),
                     "status_counts": dict(sorted(states.items()))}
    return {"schema": "lab/mvp-holdout-comparison@1", "study": study, "batch": derived["batch"],
            "rules": manifest["rules"], "instances": len(entries), "pairs": pairs, "runs": runs,
            "infra_failures": infra_failures}


# ------------------------------------------------------------------------------------ decision
def _check_rule(rule):
    if not isinstance(rule, dict) or rule.get("id") != RULE["id"] or set(rule) != set(RULE):
        raise EvalError(f"decide implements only {RULE['id']}")
    for key in RULE:
        if key not in _RULE_PARAMETERS and rule[key] != RULE[key]:
            raise EvalError(f"rule field {key!r} differs from the fixed method of {RULE['id']}")
    pairing = rule["pairing"]
    if {k: v for k, v in pairing.items() if k != "seeds"} != {k: v for k, v in RULE["pairing"].items() if k != "seeds"}:
        raise EvalError("rule pairing differs from the fixed method")
    alpha = Fraction(rule["alpha"]) if isinstance(rule["alpha"], str) else None
    if alpha is None or not 0 < alpha < 1:
        raise EvalError("alpha must be a decimal string in (0, 1)")
    return _seeds(pairing["seeds"]), alpha


def _as_number(delta):
    return {"+inf": math.inf, "-inf": -math.inf}.get(delta, delta)


def _median(values):
    xs = sorted(values)
    if not xs:
        return None
    mid = len(xs) // 2
    if len(xs) % 2:
        return xs[mid]
    lo, hi = xs[mid - 1], xs[mid]
    if lo == -math.inf and hi == math.inf:
        return 0
    m = (lo + hi) / 2
    return int(m) if math.isfinite(m) and m == int(m) else m


def _json_number(x):
    if x is None or isinstance(x, int):
        return x
    if x == math.inf:
        return "+inf"
    if x == -math.inf:
        return "-inf"
    return x


def signflip_test(deltas_by_block):
    """Exact one-sided (less) within-block signed-rank sign-flip test. Returns (T, p as Fraction).

    `deltas_by_block` maps a block to its list of deltas (ints or +-math.inf).
    """
    scores, observed = [], 0
    for block in sorted(deltas_by_block):
        nonzero = [d for d in deltas_by_block[block] if d != 0]
        for d, rank in zip(nonzero, midranks([abs(d) for d in nonzero])):
            twice = round(2 * rank)                 # midranks are multiples of 1/2
            scores.append(twice)
            observed += twice if d > 0 else -twice
    if not scores:
        return Fraction(0), Fraction(1)
    dist = {0: 1}
    for s in scores:
        nxt = defaultdict(int)
        for value, count in dist.items():
            nxt[value + s] += count
            nxt[value - s] += count
        dist = nxt
    tail = sum(count for value, count in dist.items() if value <= observed)
    return Fraction(observed, 2), Fraction(tail, 2 ** len(scores))


def decide(result, rule):
    """Apply the preregistered rule to a comparison result. Output is strict JSON."""
    seeds, alpha = _check_rule(rule)
    pairs = result["pairs"]
    keys = [(p["instance"], p["seed"]) for p in pairs]
    instances = {p["instance"] for p in pairs}
    if (len(set(keys)) != len(keys) or {p["seed"] for p in pairs} != set(seeds)
            or len(keys) != len(instances) * len(seeds) or not pairs):
        raise EvalError("result is not the complete instance x seed design of this rule")
    infra = [p for p in pairs if p["delta"] is None]
    unresolved = [f for f in result["infra_failures"] if not f["resolved"]]
    scored = [p for p in pairs if p["delta"] is not None]
    blocks = defaultdict(list)
    for p in scored:
        blocks[p["instance"]].append(_as_number(p["delta"]))
    statistic, p_value = signflip_test(blocks)
    values = [_as_number(p["delta"]) for p in scored]
    median = _median(values)
    if infra or unresolved:
        conclusion = "inconclusive"
    elif p_value < alpha and median < 0:
        conclusion = "supported"
    else:
        conclusion = "not_supported"
    return {"rule": rule["id"], "conclusion": conclusion, "p_value": float(p_value),
            "p_exact": f"{p_value.numerator}/{p_value.denominator}", "alpha": rule["alpha"],
            "median_delta": _json_number(median), "statistic": float(statistic),
            "n_pairs": len(pairs), "n_scored": len(scored), "n_infra_pairs": len(infra),
            "n_nonzero": sum(1 for v in values if v != 0),
            "wins": sum(1 for v in values if v < 0), "ties": sum(1 for v in values if v == 0),
            "losses": sum(1 for v in values if v > 0),
            "candidate_failures": sum(1 for p in scored if p["candidate"]["status"] != "valid"),
            "baseline_failures": sum(1 for p in scored if p["baseline"]["status"] != "valid")}
