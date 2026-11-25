"""Four independent lower bounds for registered ding-m0 inputs (duration in ticks)."""


def _m0(instance, rules):
    return (
        instance.get("schema") == "fsp-bpm-lb-t/instance@3"
        and rules.get("schema") == "fsp-bpm-lb-t/rules@3"
        and rules.get("profile") == "ding-m0"
        and rules.get("completion") == "last_route_op_end"
        and rules.get("objective", {}).get("name") == "makespan"
        and rules["objective"].get("scope") == "real_jobs"
    )


def transport_applies(instance, rules):
    return (
        _m0(instance, rules)
        and rules.get("co_loading") is False
        and isinstance(instance.get("robot"), dict)
        and rules.get("transport_time") in {"per_trip", "per_unit_at_batch"}
        and rules.get("buffer", {}).get("initial") == "all_real_lots_at_buffer_t0"
    )


def chain_applies(instance, rules):
    return (
        transport_applies(instance, rules)
        and rules.get("process", {}).get("duration") == "exact_p"
        and rules.get("batch", {}).get("duration") == "max_member_p"
    )


def discrete_applies(instance, rules):
    return (
        _m0(instance, rules)
        and rules.get("discrete", {}).get("reservation") == "inbound_start_to_outbound_end"
        and rules.get("process", {}).get("duration") == "exact_p"
    )


def batch_15min_applies(instance, rules):
    """§6.6 assumes one 15-minute-or-longer required batch visit per job on one batch machine."""
    if (
        not _m0(instance, rules)
        or instance.get("time_unit") != "0.1min"
        or rules.get("batch", {}).get("duration") != "max_member_p"
        or rules["batch"].get("capacity_applies_to") != "loaded_qty"
    ):
        return False
    batches = {m["id"] for m in instance["machines"] if m["kind"] == "batch"}
    if len(batches) != 1:
        return False
    for job in instance["jobs"]:
        visits = [op["p"] for op in job["route"] if op["machine"] in batches]
        if len(visits) != 1 or visits[0] < 150:
            return False
    return True


def _shortest_legs(instance, rules, qty):
    order = instance["transport"]["order"]
    batch_ids = {m["id"] for m in instance["machines"] if m["kind"] == "batch"}
    per_unit = rules["transport_time"] == "per_unit_at_batch"
    d = {
        (a, b): t * (qty if per_unit and (a in batch_ids or b in batch_ids) else 1)
        for a, row in zip(order, instance["transport"]["matrix"])
        for b, t in zip(order, row)
    }
    # Relaxation: even intermediates disallowed by the original route may be used.
    for mid in order:
        for a in order:
            for b in order:
                d[a, b] = min(d[a, b], d[a, mid] + d[mid, b])
    return d


def evaluate(instance, rules):
    """Return {bound: {status, ticks}}. Inputs must already pass registration."""
    values = {}
    if transport_applies(instance, rules):
        origin = next(m["id"] for m in instance["machines"] if m["kind"] == "buffer")
        distances = {}
        arm, chains = 0, []
        for job in instance["jobs"]:
            qty = job["qty"]
            if qty not in distances:
                distances[qty] = _shortest_legs(instance, rules, qty)
            prev, travel = origin, 0
            for op in job["route"]:
                dest = op["machine"]
                travel += distances[qty][prev, dest]
                prev = dest
            arm += travel
            chains.append(travel + sum(op["p"] for op in job["route"]))
        values["robot"] = arm
        if chain_applies(instance, rules):
            values["job_chain"] = max(chains)
    if discrete_applies(instance, rules):
        load = {m["id"]: 0 for m in instance["machines"] if m["kind"] == "discrete"}
        for j in instance["jobs"]:
            for op in j["route"]:
                if op["machine"] in load:
                    load[op["machine"]] += op["p"]
        values["discrete_load"] = max(load.values(), default=0)
    if batch_15min_applies(instance, rules):
        c = next(m["capacity"] for m in instance["machines"] if m["kind"] == "batch")
        values["batch_load_15min"] = 150 * ((sum(j["qty"] for j in instance["jobs"]) + c - 1) // c)
    return {
        name: {"status": "ok", "ticks": values[name]}
        if name in values
        else {"status": "not_applicable", "ticks": None}
        for name in ("robot", "job_chain", "batch_load_15min", "discrete_load")
    }
