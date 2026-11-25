"""Planning simulation of the frozen pilot pipeline under a specified log-scale shift."""
import math

import numpy as np

from .stats import ENDPOINTS, adjust_family, pair_profiles, paired_test, panel


def psd_factor(cov):
    # Method-of-moments estimates may have negative eigenvalues in a tiny pilot.
    vals, vecs = np.linalg.eigh((cov + cov.T) / 2)
    nonnegative = np.sqrt(np.maximum(0, vals))
    return vecs * nonnegative, int((vals < -1e-12).sum())


def fit_stratum(scores, a, b):
    means, counts = [], []
    scatter = np.zeros((scores.shape[2], scores.shape[2]))
    for instance in scores:
        complete = instance[np.all(np.isfinite(instance) & (instance > 0), axis=1)]
        if not len(complete):
            continue
        logs = np.log(complete)
        mu = logs.mean(axis=0)
        residuals = logs - mu
        scatter += residuals.T @ residuals
        means.append(mu)
        counts.append(len(logs))
    df = sum(counts) - len(means)
    if len(means) < 2 or not df:
        return None, {"fit_instances": len(means), "fit_joint_success_seed_vectors": sum(counts),
                      "within_df": df, "reason": "need two instances and replication of jointly positive successes"}
    within = scatter / df
    between_raw = np.cov(np.array(means), rowvar=False, ddof=1) - within * np.mean(1 / np.array(counts))
    w, _ = psd_factor(within)
    u, clipped = psd_factor(between_raw)
    contrast = np.zeros(scores.shape[2])
    contrast[a], contrast[b] = -1, 1
    # Variances are of paired log(B/A); shared instance difficulty cancels.
    var_b = float(np.sum((contrast @ u)**2))
    var_w = float(np.sum((contrast @ w)**2))
    fit = {"within": w, "between": u, "location": float(np.mean(means)), "masks": scores}
    return fit, {"fit_instances": len(means), "fit_joint_success_seed_vectors": sum(counts),
                 "within_df": df, "between_log_variance": var_b, "within_log_variance": var_w,
                 "raw_between_log_variance": float(contrast @ between_raw @ contrast),
                 "between_negative_eigenvalues_clipped": clipped}


def allocation(n, weights):
    quotas = {h: n * w for h, w in weights.items()}
    count = {h: math.floor(v) for h, v in quotas.items()}
    for h in sorted(weights, key=lambda g: (-(quotas[g] - count[g]), g))[:n - sum(count.values())]:
        count[h] += 1
    if min(count.values()) < 1:
        raise ValueError("power design must represent all strata")
    return count


def simulate_stratum(rng, fit, n, r, shift):
    k = len(shift)
    instance_effects = rng.normal(size=(n, k)) @ fit["between"].T
    seed_effects = rng.normal(size=(n, r, k)) @ fit["within"].T
    simulated = np.exp(fit["location"] + shift + instance_effects[:, None, :] + seed_effects)
    donor = fit["masks"]
    ids = rng.integers(len(donor), size=(n, 1))
    seed = rng.integers(donor.shape[1], size=(n, r))
    pattern = donor[ids, seed]
    simulated[pattern == 0] = 0  # preserve a genuine zero makespan outside the log fit
    simulated[np.isnan(pattern)] = np.nan
    simulated[np.isinf(pattern)] = np.inf
    return simulated


def monte_carlo_interval(successes, reps):
    """95% Wilson interval for simulation error, including zero or all rejections."""
    z = 1.959963984540054
    p = successes / reps
    denom = 1 + z*z/reps
    center = (p + z*z/(2*reps)) / denom
    half = z * math.sqrt(p*(1-p)/reps + z*z/(4*reps*reps)) / denom
    return [max(0, center-half), min(1, center+half)]


def simulate_power(rows, config):
    data = panel(rows, config)
    settings, rules = config["power"], config["location_test"]
    weights, solvers = config["strata"], config["solvers"]
    target = settings["target_pair"]
    a, b = map(solvers.index, target)
    fits, components = {}, {}
    for h, ix in data.groups.items():
        fits[h], components[h] = fit_stratum(data.scores[ix], a, b)
    out = {"target_pair": target, "relative_b_over_a": settings["relative_b_over_a"],
           "variance_components": components, "scenarios": [], "status": "ok",
           "mask_assumption": "Joint status vectors are resampled within donor instances, independent of Gaussian quality effects within strata."}
    if any(model is None for model in fits.values()):
        out["status"] = "insufficient_joint_replication"
        return out
    contrasts = [(solvers.index(first), solvers.index(second)) for first, second in config["pairs"]]
    target_index = config["pairs"].index(target)
    shift = np.zeros(len(solvers))
    shift[a] = -math.log(settings["relative_b_over_a"])
    reps, alpha = settings["replicates"], rules["alpha"]
    for n in settings["instances"]:
        counts = allocation(n, weights)
        groups, cursor = {}, 0
        for h, count in counts.items():
            groups[h] = np.arange(cursor, cursor + count)
            cursor += count
        for r in settings["seeds_per_instance"]:
            rng = np.random.default_rng(np.random.SeedSequence([settings["seed"], n, r]))
            rejections = defined = directional = 0
            for _ in range(reps):
                scores = np.concatenate([simulate_stratum(rng, fits[h], counts[h], r, shift) for h in groups])
                family = []
                target_direction = 0
                for ia, ib in contrasts:
                    v = pair_profiles(scores, ia, ib, details=False)
                    if ia == a and ib == b:
                        for h, ix in groups.items():
                            finite = v["log_ratio"][ix]
                            finite = finite[np.isfinite(finite)]
                            if len(finite):
                                target_direction += weights[h] * finite.mean()
                    family.append({"tests": {e: paired_test(v[e], e, groups, weights, rules) for e in ENDPOINTS}})
                adjust_family(family)
                p = family[target_index]["tests"]["log_ratio"]["p_holm"]
                if p is not None:
                    defined += 1
                    if p <= alpha:
                        rejections += 1
                        directional += int(target_direction > 0)
            power = rejections / reps
            out["scenarios"].append({
                "N": n, "R": r, "by_stratum": counts.copy(), "replicates": reps, "defined": defined,
                "rejections": rejections, "rejections_in_expected_direction": directional,
                "power": power, "mc_se": math.sqrt(power * (1 - power) / reps),
                "mc_ci95": monte_carlo_interval(rejections, reps),
                "linearized_variance_of_log_contrast": sum(
                    weights[h]**2 / counts[h] * (components[h]["between_log_variance"] +
                                                 components[h]["within_log_variance"] / r) for h in groups),
            })
    return out
