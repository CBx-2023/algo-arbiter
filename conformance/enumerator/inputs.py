"""Frozen v3 input domain checks, independent of the referee."""
from functools import lru_cache
import json
from pathlib import Path

from jsonschema import Draft202012Validator

SCHEMAS = Path(__file__).resolve().parents[2] / "spec/schema-v3/schemas"


@lru_cache(maxsize=2)
def validator(kind):
    with (SCHEMAS / f"{kind}-v3.schema.json").open() as file:
        return Draft202012Validator(json.load(file))


def disallow_number(value):
    raise ValueError(f"invalid JSON number {value}")


def parse(raw):
    def integer(token):
        if token == "-0" or abs(int(token)) > 2**53 - 1:
            return disallow_number(token)
        return int(token)

    def pairs(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("duplicate JSON object key")
        return result

    value = json.loads(raw.decode("utf-8"), parse_float=disallow_number,
                       parse_constant=disallow_number, parse_int=integer,
                       object_pairs_hook=pairs)
    json.dumps(value, ensure_ascii=False).encode("utf-8")
    return value


def validate(instance, rules):
    for kind, data in (("instance", instance), ("rules", rules)):
        error = next(validator(kind).iter_errors(data), None)
        if error:
            raise ValueError(f"{kind} schema {error.json_path}: {error.message}")
    machines = {m["id"]: m for m in instance["machines"]}
    jobs = instance["jobs"]
    ops = [o for j in jobs for o in j["route"]]
    ids = [x["id"] for x in instance["machines"] + jobs + ops]
    if len(ids) != len(set(ids)) or "SUPPLY" in ids:
        raise ValueError("non-unique or reserved ID")
    buffers = [m for m in machines.values() if m["kind"] == "buffer"]
    if len(buffers) != 1 or buffers[0]["id"] != instance["robot"]["home"] or buffers[0]["capacity_lots"] < len(jobs):
        raise ValueError("invalid initial buffer")
    order = instance["transport"]["order"]
    matrix = instance["transport"]["matrix"]
    if set(order) != set(machines) or len(order) != len(machines) or len(matrix) != len(order):
        raise ValueError("matrix/order does not cover machines")
    for i, row in enumerate(matrix):
        if len(row) != len(order) or any((v == 0) != (i == j) for j, v in enumerate(row)):
            raise ValueError("invalid travel matrix")
    for job in jobs:
        for op in job["route"]:
            m = machines.get(op["machine"])
            if m is None or (op["p"] == 0) != (m["kind"] == "buffer"):
                raise ValueError(f"invalid machine or processing duration for {op['id']}")
            if m["kind"] == "batch" and job["qty"] > m["capacity"]:
                raise ValueError(f"job {job['id']} cannot fit the machine's physical capacity")
