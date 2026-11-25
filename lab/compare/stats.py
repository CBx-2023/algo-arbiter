"""Instance-block estimators and two-sided stratified paired tests for the M1 pilot."""
from bisect import bisect_right
from dataclasses import dataclass
from functools import lru_cache
import math

import numpy as np


ENDPOINTS = ("log_ratio", "minutes", "net_win")
FAIL = float("nan")
INFRA = float("inf")


@dataclass
class Panel:
    # scores[instance, paired seed, solver], NaN = algorithm failure, +inf = infrastructure
    scores: np.ndarray
    groups: dict
    instances: list


def panel(rows, config):
    solvers, seeds = config["solvers"], config["seeds"]
    weights = config["strata"]
    if not all(w > 0 for w in weights.values()) or not math.isclose(sum(weights.values()), 1):
        raise ValueError("stratum weights must be positive and sum to one")
    groups_by_id = {}
    observed = set()
    cells = {}
    for row in rows:
        i, h, a, seed = (row[k] for k in ("instance", "stratum", "solver", "seed"))
        if h not in weights or a not in solvers or seed not in seeds or groups_by_id.setdefault(i, h) != h:
            raise ValueError("row outside configured design")
        key = (i, seed, a)
        if key in observed:
            raise ValueError("duplicate instance/seed/solver cell")
        observed.add(key)
        status, value = row["status"], row["objective"]
        if status == "valid":
            if type(value) is not int or value < 0:
                raise ValueError("valid verdict needs a nonnegative integer objective in ticks")
        elif status in ("infra_failure", "algorithm_failure") and value is None:
            value = INFRA if status == "infra_failure" else FAIL
        else:
            raise ValueError("unknown failure or failure with an objective")
        cells[key] = value
    ids = sorted(groups_by_id)
    if len(cells) != len(ids) * len(seeds) * len(solvers):
        raise ValueError("incomplete design; missing cell is not an algorithm failure")
    scores = np.array([[[cells[i, seed, a] for a in solvers] for seed in seeds] for i in ids], dtype=float)
    groups = {h: np.array([k for k, i in enumerate(ids) if groups_by_id[i] == h], dtype=int)
              for h in weights}
    if any(len(ix) == 0 for ix in groups.values()):
        raise ValueError("missing stratum")
    return Panel(scores, groups, ids)


def divide(num, den):
    return np.divide(num, den, out=np.full(np.shape(num), np.nan), where=den > 0)


def pair_profiles(scores, a, b, *, details=True):
    x, y = scores[:, :, a], scores[:, :, b]
    comparable = ~(np.isinf(x) | np.isinf(y))
    good_x, good_y = np.isfinite(x), np.isfinite(y)
    both = good_x & good_y
    n_ok, n_all = both.sum(axis=1), comparable.sum(axis=1)
    ma = divide(np.where(both, x, 0).sum(axis=1), n_ok)
    mb = divide(np.where(both, y, 0).sum(axis=1), n_ok)
    pos = (ma > 0) & (mb > 0)
    lr = np.full(len(ma), np.nan)
    lr[pos] = np.log(mb[pos] / ma[pos])
    wins = (comparable & good_x & (~good_y | (x < y))).sum(axis=1)
    losses = (comparable & good_y & (~good_x | (x > y))).sum(axis=1)
    ties = n_all - wins - losses
    values = {"log_ratio": lr, "minutes": (mb - ma) * 0.1, "net_win": divide(wins - losses, n_all)}
    if not details:
        return values
    values.update(win=divide(wins, n_all), tie=divide(ties, n_all), loss=divide(losses, n_all),
                  feasible_delta=divide((comparable & good_x).sum(axis=1) -
                                        (comparable & good_y).sum(axis=1), n_all))
    # A12: all cross-seed comparisons are confined to the same instance and
    # the same jointly successful seed set used for the conditional means.
    valid_cross = both[:, :, None] & both[:, None, :]
    x1, y2 = x[:, :, None], y[:, None, :]
    values["a12"] = divide(((x1 < y2) * valid_cross).sum(axis=(1, 2)) +
                           .5 * ((x1 == y2) * valid_cross).sum(axis=(1, 2)), n_ok**2)
    denominators = {"seeds_planned": int(x.size), "seed_pairs_no_infra": int(n_all.sum()),
                    "seed_pairs_both_valid": int(n_ok.sum()),
                    "instances_planned": len(ma), "instances_no_infra_pair": int(sum(n_all > 0)),
                    "instances_both_valid_pair": int(sum(n_ok > 0)),
                    "instances_log_defined": int(pos.sum()),
                    "seed_win_tie_loss": [int(v.sum()) for v in (wins, ties, losses)],
                    "instance_net_win_tie_loss": [int((values["net_win"] > 0).sum()),
                                                  int((values["net_win"] == 0).sum()),
                                                  int((values["net_win"] < 0).sum())]}
    return values, denominators


def bootstrap_blocks(groups, replicates, seed):
    rng = np.random.default_rng(seed)
    return {h: rng.choice(ids, size=(replicates, len(ids)), replace=True) for h, ids in groups.items()}


def estimate(values, groups, weights, blocks, confidence):
    point = 0.0
    reps = np.zeros(next(iter(blocks.values())).shape[0])
    eligible = {}
    for h, ids in groups.items():
        sample = values[ids]
        finite = np.isfinite(sample)
        eligible[h] = int(finite.sum())
        point += weights[h] * (sample[finite].mean() if finite.any() else np.nan)
        sample = values[blocks[h]]
        finite = np.isfinite(sample)
        reps += weights[h] * divide(np.where(finite, sample, 0).sum(axis=1), finite.sum(axis=1))
    usable = np.isfinite(reps)
    # Do not condition a CI on bootstrap replicates retaining a sparse stratum.
    ci = None
    if usable.all():
        alpha = (1 - confidence) / 2
        ci = np.quantile(reps, [alpha, 1 - alpha]).tolist()
    return {"estimate": float(point) if np.isfinite(point) else None, "ci": ci,
            "eligible_by_stratum": eligible, "defined_bootstrap_replicates": int(usable.sum())}


def midranks(xs):
    ordered = sorted(range(len(xs)), key=xs.__getitem__)
    ranks = [0.0] * len(xs)
    lo = 0
    while lo < len(xs):
        hi = lo + 1
        while hi < len(xs) and xs[ordered[hi]] == xs[ordered[lo]]:
            hi += 1
        for index in ordered[lo:hi]:
            ranks[index] = (lo + 1 + hi) / 2
        lo = hi
    return ranks


@lru_cache(maxsize=512)
def subset_sums(weights):
    sums = [0.0]
    for w in weights:
        sums += [v + w for v in sums]
    return sorted(sums)


def sign_flip_p(scores, observed, limit):
    if not scores or abs(observed) <= 1e-14:
        return 1.0, "exact"
    if len(scores) <= limit:
        # Under independent fair signs, S = 2 * subset sum - total. Counting
        # one tail suffices by symmetry, including outcomes tied at the threshold.
        total = sum(scores)
        cutoff = (total - abs(observed)) / 2 + 1e-12 * total
        half = len(scores) // 2
        ordered = sorted(scores)
        left = subset_sums(tuple(ordered[:half]))
        right = subset_sums(tuple(ordered[half:]))
        count = sum(bisect_right(right, cutoff - v) for v in left)
        return min(1.0, 2 * count / (2**len(scores))), "exact"
    sigma = math.sqrt(sum(w * w for w in scores))
    return math.erfc(abs(observed) / (math.sqrt(2) * sigma)), "normal_approximation"


def paired_test(values, endpoint, groups, weights, rules):
    finite_values = [values[ix][np.isfinite(values[ix])] for ix in groups.values()]
    if any(len(v) == 0 for v in finite_values):
        return {"method": "unavailable", "p_raw": None, "p_for_holm": None}
    pooled = np.concatenate(finite_values)
    nz = pooled[pooled != 0]
    tie_fraction = 1 - len(nz) / len(pooled)
    candidate = (endpoint != "net_win" and tie_fraction < rules["zero_tie_fraction_for_sign"]
                 and len(nz) >= rules["minimum_nonzero_for_symmetry"])
    skew = None
    ranked = False
    if candidate:
        q1, q2, q3 = np.quantile(nz, [.25, .5, .75])
        if q3 > q1:
            skew = float((q1 + q3 - 2 * q2) / (q3 - q1))
        elif nz.min() == nz.max():
            skew = 0.0
        ranked = skew is not None and abs(skew) <= rules["bowley_asymmetry_limit"]
    scores, observed = [], 0.0
    for h, v in zip(groups, finite_values):
        nn = v[v != 0]
        ranks = midranks(abs(nn).tolist()) if ranked else [1] * len(nn)
        scale = weights[h] / len(v)
        if ranked:
            scale /= (len(nn) + 1) / 2
        for value, rank in zip(nn, ranks):
            weight = scale * rank
            scores.append(weight)
            observed += math.copysign(weight, value)
    raw, calibration = sign_flip_p(scores, observed, rules["exact_limit_nonzero"])
    # Conditions based solely on zeros/counts are sign-flip invariant. When
    # signed data determine the routing, two candidate tests were examined.
    p = min(1.0, 2 * raw) if candidate else raw
    return {"method": "stratified_signed_rank" if ranked else "stratified_sign",
            "calibration": calibration, "nonzero_instances": len(nz), "ties": int(len(pooled) - len(nz)),
            "bowley_skew": skew, "routing_factor": 2 if candidate else 1,
            "p_raw": raw, "p_for_holm": p}


def holm(pvalues):
    m = len(pvalues)
    ordered = sorted(range(m), key=lambda i: pvalues[i] if pvalues[i] is not None else 1)
    adjusted = [None] * m
    floor = 0.0
    for order, index in enumerate(ordered):
        p = pvalues[index]
        if p is not None:
            floor = max(floor, min(1.0, (m - order) * p))
            adjusted[index] = floor
    return adjusted


def adjust_family(pairs):
    tests = [pair["tests"][endpoint] for pair in pairs for endpoint in ENDPOINTS]
    for test, p in zip(tests, holm([t["p_for_holm"] for t in tests])):
        test["p_holm"] = p


def analyze(rows, config):
    data = panel(rows, config)
    scores, groups = data.scores, data.groups
    weights, solvers = config["strata"], config["solvers"]
    settings = config["bootstrap"]
    blocks = bootstrap_blocks(groups, settings["replicates"], settings["seed"])
    def measured(v):
        return estimate(v, groups, weights, blocks, settings["confidence"])
    feasibility = {}
    for a, name in enumerate(solvers):
        x = scores[:, :, a]
        ok, alg, infra = np.isfinite(x), np.isnan(x), np.isinf(x)
        feasibility[name] = {"planned": x.size, "valid": int(ok.sum()), "algorithm_failure": int(alg.sum()),
                             "infra_failure": int(infra.sum()), "rate": measured(divide(ok.sum(1), (~infra).sum(1)))}
    pairs = []
    for a, b in config["pairs"]:
        profiles, counts = pair_profiles(scores, solvers.index(a), solvers.index(b))
        estimates = {k: measured(v) for k, v in profiles.items()}
        lr = estimates["log_ratio"]
        def as_percent(v):
            return None if v is None else -100 * math.expm1(-v)
        estimates["geometric_percent_saved"] = {
            "estimate": as_percent(lr["estimate"]),
            "ci": [as_percent(v) for v in lr["ci"]] if lr["ci"] is not None else None,
        }
        tests = {key: paired_test(profiles[key], key, groups, weights, config["location_test"])
                 for key in ENDPOINTS}
        pairs.append({"a": a, "b": b, "denominators": counts, "estimates": estimates, "tests": tests})
    adjust_family(pairs)
    return {"feasibility": feasibility, "pairs": pairs, "n_instances": len(data.instances),
            "instances_per_stratum": {h: len(v) for h, v in groups.items()}}
