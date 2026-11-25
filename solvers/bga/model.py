"""Data model, JCS canonical digest, and bounds for ding-m0 (schema v3.1.1).

Pure Python 3 standard library implementation derived strictly from
spec/d2v3-schema.md (§2, §4, §5, §6, §10, §11).
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any

SAFE_INT_MAX = (1 << 53) - 1
TICK_MAX = (1 << 31) - 1
RESERVED_SUPPLY = "SUPPLY"


def _has_lone_surrogate(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if 0xD800 <= code <= 0xDFFF:
            return True
    return False


def _jcs_encode_value(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        if val < -SAFE_INT_MAX or val > SAFE_INT_MAX:
            raise ValueError(f"Integer out of IEEE-754 safe range: {val}")
        return str(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError(f"Non-finite float not allowed in JCS: {val}")
        raise ValueError(f"Non-integer float not allowed in ding-m0 JCS: {val}")
    if isinstance(val, str):
        if _has_lone_surrogate(val):
            raise ValueError("Lone surrogate not allowed in JCS string")
        return json.dumps(val, ensure_ascii=False)
    if isinstance(val, list):
        return "[" + ",".join(_jcs_encode_value(item) for item in val) + "]"
    if isinstance(val, dict):
        # RFC 8785 sorts object keys by UTF-16 code units.
        items = sorted(val.items(), key=lambda kv: kv[0].encode("utf-16-be"))
        parts: list[str] = []
        for k, v in items:
            if not isinstance(k, str):
                raise ValueError(f"Object key must be string, got {type(k).__name__}")
            if _has_lone_surrogate(k):
                raise ValueError("Lone surrogate not allowed in JCS key")
            parts.append(json.dumps(k, ensure_ascii=False) + ":" + _jcs_encode_value(v))
        return "{" + ",".join(parts) + "}"
    raise TypeError(f"Unsupported type for JCS: {type(val).__name__}")


def jcs_bytes(obj: Any) -> bytes:
    """Serialize a ding-m0 JSON value into canonical RFC 8785 UTF-8 bytes."""
    return _jcs_encode_value(obj).encode("utf-8")


def jcs_digest(obj: Any) -> str:
    """Compute 'sha256:<hex>' digest of the JCS canonical form of obj."""
    return "sha256:" + hashlib.sha256(jcs_bytes(obj)).hexdigest()


def _reject_dup_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"Duplicate JSON key: {k!r}")
        out[k] = v
    return out


def load_json_bytes(raw: bytes) -> Any:
    """Load UTF-8 JSON bytes cleanly, rejecting BOM, duplicate keys, and NaN/Inf."""
    if raw.startswith(b"\xef\xbb\xbf"):
        raise ValueError("UTF-8 BOM is forbidden")
    text = raw.decode("utf-8")

    def _bad_const(c: str) -> Any:
        raise ValueError(f"Invalid JSON constant: {c}")

    return json.loads(
        text,
        object_pairs_hook=_reject_dup_keys,
        parse_constant=_bad_const,
    )


@dataclass(frozen=True)
class Machine:
    idx: int
    id: str
    kind: str  # "buffer" | "discrete" | "batch"
    capacity: int  # capacity_lots for buffer, capacity for batch, 1 for discrete
    layout: str | None = None  # "cross" | "circle" | None


@dataclass(frozen=True)
class Operation:
    job_idx: int
    op_idx: int
    id: str
    machine_idx: int
    p: int


@dataclass(frozen=True)
class Job:
    idx: int
    id: str
    qty: int
    route: tuple[Operation, ...]


@dataclass(frozen=True)
class Rules:
    id: str
    transport_time: str  # "per_trip" | "per_unit_at_batch"
    virtual_unload: str  # "none" | "trip_to_supply"
    digest: str
    raw: dict[str, Any]


@dataclass(frozen=True)
class Problem:
    """Compiled internal representation of a ding-m0 instance + rules pair."""

    instance_digest: str
    rules: Rules
    machines: tuple[Machine, ...]
    machine_id_to_idx: dict[str, int]
    buffer_idx: int
    batch_machine_indices: tuple[int, ...]
    robot_id: str
    robot_home_idx: int
    # tt_matrix[from_machine_idx][to_machine_idx] -> integer tick duration
    tt_matrix: tuple[tuple[int, ...], ...]
    jobs: tuple[Job, ...]
    total_ops: int
    total_batch_ops: int
    used_ids: frozenset[str]
    max_records: int
    byte_bound: int

    @classmethod
    def from_dicts(cls, instance: dict[str, Any], rules: dict[str, Any]) -> Problem:
        if instance.get("schema") != "fsp-bpm-lb-t/instance@3":
            raise ValueError(f"Unsupported instance schema: {instance.get('schema')!r}")
        if rules.get("schema") != "fsp-bpm-lb-t/rules@3":
            raise ValueError(f"Unsupported rules schema: {rules.get('schema')!r}")
        if rules.get("profile") != "ding-m0":
            raise ValueError(f"Unsupported rules profile: {rules.get('profile')!r}")

        inst_digest = jcs_digest(instance)
        rules_digest = jcs_digest(rules)

        transport_time = rules["transport_time"]
        if transport_time not in ("per_trip", "per_unit_at_batch"):
            raise ValueError(f"Unsupported transport_time: {transport_time!r}")
        virtual_unload = rules["batch"]["virtual"]["unload"]
        if virtual_unload not in ("none", "trip_to_supply"):
            raise ValueError(f"Unsupported batch.virtual.unload: {virtual_unload!r}")

        compiled_rules = Rules(
            id=rules["id"],
            transport_time=transport_time,
            virtual_unload=virtual_unload,
            digest=rules_digest,
            raw=rules,
        )

        # Build machines in instance.machines order.
        machines_list: list[Machine] = []
        machine_id_to_idx: dict[str, int] = {}
        buffer_idx = -1
        batch_indices: list[int] = []
        used: set[str] = {RESERVED_SUPPLY}

        for idx, m in enumerate(instance["machines"]):
            mid = m["id"]
            kind = m["kind"]
            if kind == "buffer":
                if buffer_idx != -1:
                    raise ValueError("Multiple buffer machines are not supported")
                buffer_idx = idx
                cap = int(m["capacity_lots"])
                layout = None
            elif kind == "discrete":
                cap = 1
                layout = None
            elif kind == "batch":
                cap = int(m["capacity"])
                layout = m["layout"]
                if layout not in ("cross", "circle"):
                    raise ValueError(f"Unsupported batch layout: {layout!r}")
                batch_indices.append(idx)
            else:
                raise ValueError(f"Unknown machine kind: {kind!r}")
            machines_list.append(Machine(idx=idx, id=mid, kind=kind, capacity=cap, layout=layout))
            machine_id_to_idx[mid] = idx
            used.add(mid)

        if buffer_idx == -1:
            raise ValueError("Instance has no buffer machine")

        robot_id = instance["robot"]["id"]
        robot_home_id = instance["robot"]["home"]
        used.add(robot_id)
        robot_home_idx = machine_id_to_idx[robot_home_id]

        # Re-index transport matrix to match machines_list ordering.
        t_order: list[str] = instance["transport"]["order"]
        t_mat: list[list[int]] = instance["transport"]["matrix"]
        order_pos = {mid: pos for pos, mid in enumerate(t_order)}
        n_m = len(machines_list)
        tt_rows: list[tuple[int, ...]] = []
        for i in range(n_m):
            oi = order_pos[machines_list[i].id]
            row = tuple(int(t_mat[oi][order_pos[machines_list[j].id]]) for j in range(n_m))
            tt_rows.append(row)
        tt_matrix = tuple(tt_rows)

        # Build jobs and operations.
        jobs_list: list[Job] = []
        total_ops = 0
        total_batch_ops = 0
        for j_idx, j_raw in enumerate(instance["jobs"]):
            jid = j_raw["id"]
            qty = int(j_raw["qty"])
            used.add(jid)
            ops_list: list[Operation] = []
            for o_idx, o_raw in enumerate(j_raw["route"]):
                oid = o_raw["id"]
                mid = o_raw["machine"]
                p = int(o_raw["p"])
                m_idx = machine_id_to_idx[mid]
                used.add(oid)
                ops_list.append(
                    Operation(job_idx=j_idx, op_idx=o_idx, id=oid, machine_idx=m_idx, p=p)
                )
                total_ops += 1
                if machines_list[m_idx].kind == "batch":
                    total_batch_ops += 1
            jobs_list.append(Job(idx=j_idx, id=jid, qty=qty, route=tuple(ops_list)))

        # §11 bounds: max records = 3L + 4B, byte bound = 512 * (3L + 4B) + 65536
        max_records = 3 * total_ops + 4 * total_batch_ops
        byte_bound = 512 * max_records + 65536

        return cls(
            instance_digest=inst_digest,
            rules=compiled_rules,
            machines=tuple(machines_list),
            machine_id_to_idx=machine_id_to_idx,
            buffer_idx=buffer_idx,
            batch_machine_indices=tuple(batch_indices),
            robot_id=robot_id,
            robot_home_idx=robot_home_idx,
            tt_matrix=tt_matrix,
            jobs=tuple(jobs_list),
            total_ops=total_ops,
            total_batch_ops=total_batch_ops,
            used_ids=frozenset(used),
            max_records=max_records,
            byte_bound=byte_bound,
        )

    def transport_duration(self, from_idx: int, to_idx: int, qty: int) -> int:
        """Compute transport duration in ticks under §2.5 (C6)."""
        base = self.tt_matrix[from_idx][to_idx]
        if self.rules.transport_time == "per_unit_at_batch":
            if (
                self.machines[from_idx].kind == "batch"
                or self.machines[to_idx].kind == "batch"
            ):
                return base * qty
        return base


def balance_predicate(qty: int, capacity: int, layout: str) -> bool:
    """Check Ding 2024 centrifuge layout balance predicate P(qty) (§2.9)."""
    if qty <= 0 or qty > capacity:
        return False
    if layout == "cross":
        return (qty % 2) == 0
    if layout == "circle":
        return qty != 1 and qty != (capacity - 1)
    raise ValueError(f"Unknown layout: {layout!r}")


def needed_virtual_units(real_qty: int, capacity: int, layout: str) -> int | None:
    """Return 0 or 1 virtual balancing units needed, or None if unbalanceable (§2.9)."""
    if real_qty <= 0 or real_qty > capacity:
        return None
    if balance_predicate(real_qty, capacity, layout):
        return 0
    if real_qty + 1 <= capacity and balance_predicate(real_qty + 1, capacity, layout):
        return 1
    return None


class IdAllocator:
    """Allocates fresh valid IDs disjoint from the global namespace (§2.2, S.dup_id)."""

    __slots__ = ("_used", "_counters")

    def __init__(self, reserved: frozenset[str]) -> None:
        self._used: set[str] = set(reserved)
        self._counters: dict[str, int] = {"T": 0, "B": 0, "V": 0}

    def next_id(self, prefix: str) -> str:
        n = self._counters.get(prefix, 0)
        while True:
            n += 1
            cand = f"{prefix}{n}"
            if cand not in self._used:
                self._used.add(cand)
                self._counters[prefix] = n
                return cand
