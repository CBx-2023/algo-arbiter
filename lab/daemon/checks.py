"""Machine-check evidence sealed with one D3 delivery or acceptance decision."""
import json

from lab.ledger import IntegrityError
from .policy import digest


# D3 names/version pairs are part of the criterion, not labels supplied by a solver.
DING = ("ding-m0-ref", "v3.1.1")
# spec/FREEZE.sha256 binds this registered version to its production checker bytes.
DING_DIGEST = "sha256:8d42b3f3e4078facc93a8f953cb734f2e2a8ccaa0b64a0e6fe1c9755d7e9d983"
RECEIPT = ("lab-receipt", "1")
CHECKSET = "lab/machine-checks@1"
INPUT = ("catalog", "instance", "rules")


def coverage(inputs, runs):
    from .catalogs import visible_catalogs

    catalogs = visible_catalogs(inputs)
    unknown = sorted({r["digest"] for r in inputs if r["kind"] == "dataset"} -
                     {c["catalog"] for c in catalogs})
    required = {(c["catalog"], i["instance"], i["rules"]) for c in catalogs for i in c["instances"]}
    observed = {tuple(r[k] for k in INPUT) for r in runs}
    if observed - required:
        raise IntegrityError("development evidence outside the issued catalog and its pinned rules")
    # Coverage means the run produced a signed verdict. An invalid verdict is
    # still evidence; validity and objective bounds are checked separately.
    covered = {tuple(r[k] for k in INPUT) for r in runs if r["verdict_digest"]}

    def members(keys):
        return [dict(zip(INPUT, key)) for key in sorted(keys)]

    return {"required": members(required), "observed": members(observed), "covered": members(covered),
            "missing": members(required - covered), "unknown_catalogs": unknown,
            "missing_verdict_dev_run_ids": [r["dev_run_id"] for r in runs if not r["verdict_digest"]]}


def verified_run(ledger, root, job, outcome):
    """Bind the CAS evidence to this job's actual Runner manifest and referee."""
    row = {k: job[k] for k in ("dev_run_id", "seed", *INPUT)}
    row.update(status=outcome["status"], verdict=outcome["verdict"], objective=None,
               selection_digest=outcome.get("selection_digest"), verdict_digest=outcome.get("verdict_digest"))
    if row["selection_digest"] is None:
        if row["verdict_digest"] is not None or row["verdict"] == "valid":
            raise IntegrityError("development verdict lacks its selection")
        return row

    # Use the production referee's signed-publication and selection checks.
    # The read-only view insists that every replayed selection already exists.
    from lab.compare.evidence import _reader
    with _reader(root / job["dev_run_id"]) as ref:
        rid = outcome["runner_run_id"]
        manifest = ref.sealed_manifest(rid, 1)
        if manifest["checker"] != DING_DIGEST:
            raise IntegrityError("referee does not match registered ding-m0-ref/v3.1.1")
        row.update(runner_run_id=rid, manifest_digest=digest(manifest), checker_digest=ref.checker)
        if (manifest["artifact"]["bundle"] != job["bundle"] or manifest["instance"] != job["instance"]
                or manifest["rules"] != job["rules"] or manifest["seed"] != job["seed"]
                or manifest["package"] != job["catalog"]):
            raise IntegrityError("development evidence is bound to a different artifact or input")
        selection, _ = ref.select_attempt(rid, 1)
        if json.loads(ledger.get(row["selection_digest"])) != selection:
            raise IntegrityError("development selection differs from the referee publication")
        seq = selection["selected_seq"]
        published = ref.published_verdicts(rid, 1)
        if row["verdict_digest"] is None:
            if seq is not None or published or row["verdict"] == "valid":
                raise IntegrityError("missing published development verdict")
            return row
        verdict = json.loads(ledger.get(row["verdict_digest"]))
        if (published.get(verdict["candidate_seq"]) != verdict or verdict["manifest"] != digest(manifest)
                or verdict["instance"] != job["instance"] or verdict["rules"] != job["rules"]
                or (seq is not None and seq != verdict["candidate_seq"])):
            raise IntegrityError("development verdict differs from the selected referee evidence")
        if selection["outcome"] == "selected":
            if verdict["status"] != "valid" or type(verdict["objective"]) is not int:
                raise IntegrityError("selected candidate has no signed integer objective")
            row.update(verdict="valid", objective=verdict["objective"])
        else:
            row["verdict"] = verdict["status"] if verdict["status"] != "valid" else selection["outcome"]
    return row


def evaluate(criteria, object_kind, *, coverage=None, runs=(), reviewer=None, deliverer=None):
    """Evaluate every declared criterion; record ambiguity without treating absence as success.

    Each call is made for an already prepared object that will be published in
    the same append_batch as the assessment. Receipt existence is conditional
    on that commit; no assessment is returned or durable if publication fails.
    """
    results = []
    for check in criteria:
        checker = (check["checker_id"], check["version"])
        predicate = check["predicate"]
        violations = []
        if check["object"] != object_kind:
            status, reason = "missing", "requested_object_unavailable"
        elif checker == RECEIPT and predicate == "receipt_exists":
            status, reason = "passed", "receipt_committed_with_assessment"
        elif checker == RECEIPT and predicate == "review_signed_by_other_principal" and object_kind == "review":
            if reviewer is None or deliverer is None:
                status, reason = "missing", "review_principal_unavailable"
            elif reviewer == deliverer:
                status, reason = "failed", "same_principal"
            else:
                status, reason = "passed", "authenticated_independent_review_decision"
        elif (checker == DING and object_kind == "final_freeze"
              and predicate in ("all_required_verdicts_valid", "objective_at_most")):
            for run in runs:
                if not run["verdict_digest"]:
                    continue
                if run["verdict"] != "valid" or (
                    predicate == "objective_at_most" and run["objective"] > check["threshold"]
                ):
                    violations.append(run["dev_run_id"])
            if violations:
                status, reason = "failed", "violating_runs"
            elif (not coverage or not coverage["required"] or coverage["missing"] or coverage["unknown_catalogs"]
                  or any(not r["verdict_digest"] for r in runs)):
                status, reason = "missing", "incomplete_required_verdicts"
            else:
                status, reason = "passed", "all_required_verdicts_match"
        else:
            status, reason = "unsupported", "unregistered_checker_version_or_predicate"
        result = dict(check, status=status, reason=reason)
        if violations:
            result["violating_dev_run_ids"] = violations
        results.append(result)
    states = {r["status"] for r in results}
    # Keep all item statuses; choose only a compact label for task-decisions.
    summary = next((s for s in ("failed", "unsupported", "missing", "passed") if s in states), "none_requested")
    return {"schema": CHECKSET, "summary": summary, "results": results}
