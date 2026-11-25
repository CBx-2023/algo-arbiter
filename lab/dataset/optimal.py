"""Check the two archived WP4/WP13 evidence records and independently solve again."""
from .verify import DatasetError, parse, pinned, require


def verify_optimal(root, relative_ref, label, instance, rules, reference, ref, validators):
    from conformance.enumerator import SearchLimit, solve
    try:
        from conformance.cpsat.model import TinyModel
    except ImportError as exc:
        raise DatasetError(f"{label}: CP-SAT replay requires conformance/cpsat/requirements.txt") from exc
    from packages.scheduling.bounds import evaluate

    opt = reference["optimal"]
    objective = opt["objective"]
    prefix = relative_ref.rsplit("/", 1)[0]
    witness = pinned(root, opt["schedule"], f"{prefix}/optimal.schedule.json")

    def valid(raw, source):
        verdict = ref["judge"](instance, rules, raw, validators)
        require(verdict["status"] == "valid" and verdict["objective"] == objective
                and verdict["objective_matches_claim"] is True,
                f"{label}: {source} witness failed referee at claimed optimum {objective}")

    def exact(enum, cp, source):
        require(enum["status"] == "optimal" and cp["status"] == "OPTIMAL"
                and enum["objective"] == cp["objective"] == cp["best_bound"] == objective,
                f"{label}: {source} optimal disagreement (reference={objective}, "
                f"enumeration={enum['objective']}, CP-SAT={cp['objective']}, bound={cp['best_bound']})")
        valid(ref["jcs"](enum["schedule"]), f"{source} enumeration")
        valid(ref["jcs"](cp["schedule"]), f"{source} CP-SAT")

    archived = {}
    for method, descriptor in opt["evidence"].items():
        # Solver logs contain measured floating-point seconds; they are evidence bytes,
        # not scheduling input JSON. The embedded schedules go through strict judge parsing.
        archived[method] = parse(pinned(root, descriptor, f"{prefix}/{method}.json"), descriptor["path"])
    enum = archived["enumeration"]
    cp = archived["cp-sat"]
    try:
        require(enum["case"] == cp["name"] == "tiny/" + label and
                cp["instance_digest"] == reference["instance"] and cp["rules_digest"] == reference["rules"]
                and cp["instance"] == instance and cp["rules"] == rules,
                f"{label}: archived evidence belongs to another case")
        archived_bounds = cp["bounds"]
        exact(enum, cp["solution"], "archived")
        require(witness == ref["jcs"](enum["schedule"]), f"{label}: published witness differs from enumeration")
    except (KeyError, TypeError) as exc:
        raise DatasetError(f"{label}: malformed archived solver evidence: {exc}") from exc
    # The published bytes above equal the enumeration witness already accepted by the referee.

    try:
        enum_result = solve(instance, rules)
        cp_result = TinyModel(instance, rules).solve()
    except (SearchLimit, ValueError) as exc:
        raise DatasetError(f"{label}: exact replay could not prove optimum: {exc}") from exc
    exact(enum_result, cp_result, "replayed")
    bounds = evaluate(instance, rules)
    require(bounds == archived_bounds, f"{label}: archived analytic bounds differ from recomputation")
    applicable = sorted((k, v["ticks"]) for k, v in bounds.items() if v["status"] == "ok")
    require(sorted((b["name"], b["objective"]) for b in reference["lower_bounds"]) == applicable,
            f"{label}: applicable lower bounds differ from reference")
    require(all(value <= objective for _, value in applicable), f"{label}: lower bound exceeds optimum")
