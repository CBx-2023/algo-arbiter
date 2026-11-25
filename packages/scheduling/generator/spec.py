"""GeneratorSpec v0 data structures, canonicalization, validation, and presets.

Parameterizes all Ding et al. (2024) specification gaps G1-G12 plus the 4 additional
contract decisions from DESIGN-v1.0 §6.2 & R4/R5:
  - Extra #1: capacity & balance check target (pre- vs post-virtual loaded qty)
  - Extra #2: M0 buffer capacity unit & release/occupancy semantics
  - Extra #3: sampling hierarchy & split deterministic seed substreams
  - Extra #4: time scale quantization (0.1 min exact integer ticks)

All numeric parameters in GeneratorSpec v0 are exact integers (ticks or basis points)
so GeneratorSpec objects themselves satisfy strict integer-only JSON canonicalization
(RFC 8785 / JCS compatible with ding_m0_ref.strict_loads and ding_m0_ref.digest).
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from .rng import ALGORITHM_DOMAIN, DEFAULT_SUBSTREAMS, INSTANCE_DOMAIN, PRNG_ALGORITHM

GENERATOR_SPEC_SCHEMA_ID = "fsp-bpm-lb-t/generator-spec@0"
SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "generator-spec-v0.schema.json"
ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}(?![\s\S])")

DING_N_VALUES = (6, 10, 15)
DING_M_VALUES = (3, 6, 10)
DING_L_VALUES = (1, 2, 5)


@dataclass(frozen=True)
class InstanceConfig:
    """Stratum configuration (n jobs, m processing machines, L loops)."""

    n: int
    m: int
    L: int

    def __post_init__(self) -> None:
        if self.n < 1 or self.n > 1000:
            raise ValueError(f"n must be in [1, 1000], got {self.n}")
        if self.m < 2 or self.m > 63:
            raise ValueError(f"m must be in [2, 63], got {self.m}")
        if self.L < 1 or self.L > 100:
            raise ValueError(f"L must be in [1, 100], got {self.L}")

    @property
    def key(self) -> str:
        return f"n{self.n}_m{self.m}_L{self.L}"

    @property
    def label(self) -> str:
        return f"{self.n}x{self.m}x{self.L}"

    def to_dict(self) -> dict[str, int]:
        return {"n": self.n, "m": self.m, "L": self.L}


DING_27_CONFIGS: tuple[InstanceConfig, ...] = tuple(
    InstanceConfig(n=n, m=m, L=L)
    for n in DING_N_VALUES
    for m in DING_M_VALUES
    for L in DING_L_VALUES
)


@dataclass(frozen=True)
class TimeScaleSpec:
    """Extra #4: Time scale quantization."""

    time_unit: str = "0.1min"
    ticks_per_minute: int = 10
    quantization_mode: str = "exact_integer_ticks"


@dataclass(frozen=True)
class TopologySpec:
    """G1 (machine counting) + Extra #2 (M0 buffer capacity)."""

    machine_count_convention: str = "m_processing_plus_separate_m0"
    num_batch_machines: int = 1
    batch_capacity: int = 12
    batch_layout: str = "cross"
    buffer_capacity_mode: str = "num_jobs"
    buffer_capacity_lots_override: int | None = None
    buffer_id: str = "M0"
    robot_id: str = "R1"
    robot_home: str = "M0"
    discrete_id_prefix: str = "M"
    batch_id_prefix: str = "M"
    job_id_prefix: str = "J"


@dataclass(frozen=True)
class RouteSpec:
    """G2 (route structure / inter-op buffer returns) + G10 (terminal M0 op)."""

    discrete_visit_order: str = "sequential_per_loop"
    inter_op_buffer_return: str = "none"
    inter_op_buffer_return_bps: int = 0
    append_terminal_buffer_op: bool = False


@dataclass(frozen=True)
class SkipSpec:
    """G7 (skip mechanism, target, rate by L, empty-job policy)."""

    target: str = "discrete_only"
    sampling_mode: str = "bernoulli_per_op"
    rate_bps_by_L: dict[str, int] = field(
        default_factory=lambda: {"1": 0, "2": 500, "5": 1000}
    )
    rate_bps_override: int | None = None
    empty_discrete_job_policy: str = "reject_and_resample_job"
    empty_loop_policy: str = "allow"
    min_discrete_ops_per_job: int = 1
    max_resample_attempts: int = 1000


@dataclass(frozen=True)
class BatchOpSpec:
    """G3 (batch op count) + G9 (batch insertion position policy & timing)."""

    ops_per_job: int = 1
    insert_timing: str = "after_skip"
    position_policy: str = "uniform_all_slots"
    position_independence: str = "per_job_independent"


@dataclass(frozen=True)
class ProcessingTimeSpec:
    """G4 (processing time sampling & hierarchy)."""

    discrete_min_ticks: int = 1
    discrete_max_ticks: int = 70
    discrete_distribution: str = "discrete_uniform_ticks"
    discrete_hierarchy: str = "per_job_op"
    batch_ticks: int = 150
    qty_correlation: str = "independent"


@dataclass(frozen=True)
class QuantitySpec:
    """G12 (qty discrete integer domain) + Extra #1 (batch fit / balanceability)."""

    min_qty: int = 1
    max_qty: int = 6
    distribution: str = "discrete_uniform_int"
    enforce_qty_fits_batch: bool = True
    enforce_solo_balanceable: bool = True


@dataclass(frozen=True)
class TransportSpec:
    """G5 (TT matrix symmetry/scope) + G12 (TT resolution & triangle inequality)."""

    min_ticks: int = 3
    max_ticks: int = 7
    resolution_ticks: int = 1
    distribution: str = "discrete_uniform_ticks"
    symmetric: bool = True
    diag_zero: bool = True
    min_offdiag_ticks: int = 1
    scope: str = "per_instance"
    triangle_inequality: str = "none"
    reject_max_attempts: int = 100_000


@dataclass(frozen=True)
class SamplingHierarchySpec:
    """Extra #3: Explicit sampling hierarchy per parameter family."""

    transport_matrix: str = "per_instance"
    job_qty: str = "per_job"
    route_order: str = "per_job_loop"
    op_skip: str = "per_job_discrete_op"
    batch_position: str = "per_job"
    discrete_processing_time: str = "per_job_op"
    batch_processing_time: str = "constant"


@dataclass(frozen=True)
class SeedStrategySpec:
    """Extra #3: Split deterministic seed architecture (instance vs algorithm)."""

    prng_algorithm: str = PRNG_ALGORITHM
    instance_domain: str = INSTANCE_DOMAIN
    algorithm_domain: str = ALGORITHM_DOMAIN
    substreams: tuple[str, ...] = DEFAULT_SUBSTREAMS
    sampling_hierarchy: SamplingHierarchySpec = field(default_factory=SamplingHierarchySpec)


@dataclass(frozen=True)
class RulesContractSpec:
    """Rules-owned semantics declared alongside GeneratorSpec for version binding.

    Covers G6 (qty scaling), G8 (empty travel), G10 (post-completion cleanup),
    G11 (virtual unload), Extra #1 (capacity/balance check target), and Extra #2
    (M0 occupancy unit & release timing). These do not embed rules into instance@3
    bytes; they document the paired rules contract per DESIGN-v1.0 §6.1.
    """

    owner: str = "rules"
    intended_qty_transport_mode: str = "enter_bpm_by_q"
    qty_multiplier_basis: str = "real_job_qty"
    virtual_unit_qty: int = 1
    compatible_ding_m0_transport_times: tuple[str, ...] = ("per_trip", "per_unit_at_batch")
    empty_travel: str = "ignored"
    post_completion_cleanup: str = "optional_unblock_uncounted"
    virtual_unload_intermediate_batch: str = "none"
    virtual_unload_final_batch: str = "none"
    virtual_missing_unload_release: str = "never"
    capacity_check_target: str = "post_balance_loaded_qty"
    balance_predicate: str = "ding2024_layout"
    buffer_occupancy_unit: str = "lot"
    buffer_in_transit_occupies: bool = False
    buffer_initial_state: str = "all_real_lots_at_buffer_t0"
    virtual_occupies_buffer: bool = False


@dataclass(frozen=True)
class GeneratorSpec:
    """Full GeneratorSpec v0 covering G1-G12 + 4 additional contract decisions."""

    schema: str = GENERATOR_SPEC_SCHEMA_ID
    spec_id: str = "ding-replica-v0"
    version: str = "0.1.0"
    time_scale: TimeScaleSpec = field(default_factory=TimeScaleSpec)
    topology: TopologySpec = field(default_factory=TopologySpec)
    route: RouteSpec = field(default_factory=RouteSpec)
    skip: SkipSpec = field(default_factory=SkipSpec)
    batch_op: BatchOpSpec = field(default_factory=BatchOpSpec)
    processing_time: ProcessingTimeSpec = field(default_factory=ProcessingTimeSpec)
    quantity: QuantitySpec = field(default_factory=QuantitySpec)
    transport: TransportSpec = field(default_factory=TransportSpec)
    seed_strategy: SeedStrategySpec = field(default_factory=SeedStrategySpec)
    rules_contract: RulesContractSpec = field(default_factory=RulesContractSpec)

    def to_dict(self) -> dict[str, Any]:
        d = dataclasses.asdict(self)
        # Convert tuples to JSON lists and ensure dict keys are strings.
        d["seed_strategy"]["substreams"] = list(self.seed_strategy.substreams)
        d["rules_contract"]["compatible_ding_m0_transport_times"] = list(
            self.rules_contract.compatible_ding_m0_transport_times
        )
        d["skip"]["rate_bps_by_L"] = {str(k): int(v) for k, v in self.skip.rate_bps_by_L.items()}
        return d

    def canonical_bytes(self) -> bytes:
        return canonical_jcs(self.to_dict())

    def digest(self) -> str:
        return "sha256:" + hashlib.sha256(self.canonical_bytes()).hexdigest()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GeneratorSpec":
        validate_spec_dict(data)
        ss = data["seed_strategy"]
        rc = data["rules_contract"]
        return cls(
            schema=data["schema"],
            spec_id=data["spec_id"],
            version=data["version"],
            time_scale=TimeScaleSpec(**data["time_scale"]),
            topology=TopologySpec(**data["topology"]),
            route=RouteSpec(**data["route"]),
            skip=SkipSpec(
                target=data["skip"]["target"],
                sampling_mode=data["skip"]["sampling_mode"],
                rate_bps_by_L={str(k): int(v) for k, v in data["skip"]["rate_bps_by_L"].items()},
                rate_bps_override=data["skip"]["rate_bps_override"],
                empty_discrete_job_policy=data["skip"]["empty_discrete_job_policy"],
                empty_loop_policy=data["skip"]["empty_loop_policy"],
                min_discrete_ops_per_job=data["skip"]["min_discrete_ops_per_job"],
                max_resample_attempts=data["skip"]["max_resample_attempts"],
            ),
            batch_op=BatchOpSpec(**data["batch_op"]),
            processing_time=ProcessingTimeSpec(**data["processing_time"]),
            quantity=QuantitySpec(**data["quantity"]),
            transport=TransportSpec(**data["transport"]),
            seed_strategy=SeedStrategySpec(
                prng_algorithm=ss["prng_algorithm"],
                instance_domain=ss["instance_domain"],
                algorithm_domain=ss["algorithm_domain"],
                substreams=tuple(ss["substreams"]),
                sampling_hierarchy=SamplingHierarchySpec(**ss["sampling_hierarchy"]),
            ),
            rules_contract=RulesContractSpec(
                owner=rc["owner"],
                intended_qty_transport_mode=rc["intended_qty_transport_mode"],
                qty_multiplier_basis=rc["qty_multiplier_basis"],
                virtual_unit_qty=rc["virtual_unit_qty"],
                compatible_ding_m0_transport_times=tuple(rc["compatible_ding_m0_transport_times"]),
                empty_travel=rc["empty_travel"],
                post_completion_cleanup=rc["post_completion_cleanup"],
                virtual_unload_intermediate_batch=rc["virtual_unload_intermediate_batch"],
                virtual_unload_final_batch=rc["virtual_unload_final_batch"],
                virtual_missing_unload_release=rc["virtual_missing_unload_release"],
                capacity_check_target=rc["capacity_check_target"],
                balance_predicate=rc["balance_predicate"],
                buffer_occupancy_unit=rc["buffer_occupancy_unit"],
                buffer_in_transit_occupies=rc["buffer_in_transit_occupies"],
                buffer_initial_state=rc["buffer_initial_state"],
                virtual_occupies_buffer=rc["virtual_occupies_buffer"],
            ),
        )


def canonical_jcs(obj: Any) -> bytes:
    """Canonical JCS bytes matching spec/schema-v3/ding_m0_ref.jcs for M0 integer domain."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def canonical_digest(obj: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_jcs(obj)).hexdigest()


_VALIDATOR_CACHE: Draft202012Validator | None = None


def load_generator_spec_validator() -> Draft202012Validator:
    global _VALIDATOR_CACHE
    if _VALIDATOR_CACHE is None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        _VALIDATOR_CACHE = Draft202012Validator(schema)
    return _VALIDATOR_CACHE


def _ding2024_balanced(layout: str, capacity: int, loaded_qty: int) -> bool:
    if layout == "cross":
        return loaded_qty % 2 == 0
    if layout == "circle":
        return loaded_qty not in (1, capacity - 1)
    raise ValueError(f"unknown layout {layout!r}")


def is_solo_balanceable(layout: str, capacity: int, qty: int) -> bool:
    """Check whether a single job of quantity `qty` can form a valid batch alone (with <=1 virtual unit)."""
    if qty > capacity:
        return False
    if _ding2024_balanced(layout, capacity, qty):
        return True
    return qty + 1 <= capacity and _ding2024_balanced(layout, capacity, qty + 1)


def validate_spec_dict(data: dict[str, Any]) -> None:
    """Validate GeneratorSpec dict against JSON Schema and cross-field semantic invariants."""
    validator = load_generator_spec_validator()
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.path))
    if errors:
        msg = "; ".join(f"{'.'.join(str(p) for p in e.path) or '<root>'}: {e.message}" for e in errors)
        raise ValueError(f"GeneratorSpec schema validation failed: {msg}")

    topo = data["topology"]
    if topo["robot_home"] != topo["buffer_id"]:
        raise ValueError("topology.robot_home must equal topology.buffer_id (I.robot_home)")
    if topo["robot_id"] == topo["buffer_id"] or topo["robot_id"] == "SUPPLY":
        raise ValueError("topology.robot_id collides with buffer_id or reserved SUPPLY")
    if topo["buffer_id"] == "SUPPLY":
        raise ValueError("topology.buffer_id cannot be reserved SUPPLY")
    if topo["buffer_capacity_mode"] == "fixed_lots" and topo["buffer_capacity_lots_override"] is None:
        raise ValueError("buffer_capacity_lots_override is required when buffer_capacity_mode == 'fixed_lots'")

    pt = data["processing_time"]
    if pt["discrete_min_ticks"] > pt["discrete_max_ticks"]:
        raise ValueError("processing_time.discrete_min_ticks must be <= discrete_max_ticks")

    qty = data["quantity"]
    if qty["min_qty"] > qty["max_qty"]:
        raise ValueError("quantity.min_qty must be <= max_qty")
    if qty["enforce_qty_fits_batch"] and qty["max_qty"] > topo["batch_capacity"]:
        raise ValueError(
            f"quantity.max_qty ({qty['max_qty']}) exceeds topology.batch_capacity ({topo['batch_capacity']})"
        )
    if qty["enforce_solo_balanceable"]:
        unbalanceable = [
            q
            for q in range(qty["min_qty"], qty["max_qty"] + 1)
            if not is_solo_balanceable(topo["batch_layout"], topo["batch_capacity"], q)
        ]
        if unbalanceable:
            raise ValueError(
                f"unbalanceable solo quantities {unbalanceable} for layout={topo['batch_layout']} c={topo['batch_capacity']}"
            )

    tr = data["transport"]
    if tr["min_ticks"] > tr["max_ticks"]:
        raise ValueError("transport.min_ticks must be <= max_ticks")
    if tr["min_ticks"] < tr["min_offdiag_ticks"]:
        raise ValueError("transport.min_ticks must be >= transport.min_offdiag_ticks")
    if (tr["max_ticks"] - tr["min_ticks"]) % tr["resolution_ticks"] != 0:
        raise ValueError("transport (max_ticks - min_ticks) must be divisible by resolution_ticks")

    ss = data["seed_strategy"]
    if ss["instance_domain"] == ss["algorithm_domain"]:
        raise ValueError("seed_strategy.instance_domain and algorithm_domain must be strictly distinct")
    if set(ss["substreams"]) != set(DEFAULT_SUBSTREAMS):
        raise ValueError(f"seed_strategy.substreams must contain exact set {DEFAULT_SUBSTREAMS}")

    sh = ss["sampling_hierarchy"]
    if sh["transport_matrix"] != tr["scope"]:
        raise ValueError("sampling_hierarchy.transport_matrix must match transport.scope")
    if sh["discrete_processing_time"] != pt["discrete_hierarchy"]:
        raise ValueError("sampling_hierarchy.discrete_processing_time must match processing_time.discrete_hierarchy")

    route = data["route"]
    if route["inter_op_buffer_return"] == "none" and route["inter_op_buffer_return_bps"] != 0:
        raise ValueError("inter_op_buffer_return_bps must be 0 when inter_op_buffer_return == 'none'")
    if route["inter_op_buffer_return"] == "always" and route["inter_op_buffer_return_bps"] != 10_000:
        raise ValueError("inter_op_buffer_return_bps must be 10000 when inter_op_buffer_return == 'always'")


def validate_spec(spec: GeneratorSpec) -> None:
    validate_spec_dict(spec.to_dict())


def ding_replica_v0(
    *,
    spec_id: str = "ding-replica-v0",
    batch_capacity: int = 12,
    batch_layout: str = "cross",
    tt_triangle_inequality: str = "none",
    batch_position_policy: str = "uniform_all_slots",
    batch_insert_timing: str = "after_skip",
    inter_op_buffer_return: str = "none",
    inter_op_buffer_return_bps: int = 0,
    append_terminal_buffer_op: bool = False,
    skip_sampling_mode: str = "bernoulli_per_op",
    empty_discrete_job_policy: str = "reject_and_resample_job",
    discrete_p_hierarchy: str = "per_job_op",
    discrete_p_distribution: str = "discrete_uniform_ticks",
    tt_distribution: str = "discrete_uniform_ticks",
    tt_symmetric: bool = True,
    intended_qty_transport_mode: str = "enter_bpm_by_q",
    virtual_unload_intermediate_batch: str = "none",
    virtual_unload_final_batch: str = "none",
) -> GeneratorSpec:
    """Return the canonical `ding-replica` v0 preset (with optional controlled overrides)."""
    if inter_op_buffer_return == "always" and inter_op_buffer_return_bps == 0:
        inter_op_buffer_return_bps = 10_000

    skip_hierarchy_map = {
        "bernoulli_per_op": "per_job_discrete_op",
        "fixed_count_per_job": "per_job",
        "fixed_count_per_instance": "per_instance",
    }
    spec = GeneratorSpec(
        spec_id=spec_id,
        version="0.1.0",
        time_scale=TimeScaleSpec(
            time_unit="0.1min",
            ticks_per_minute=10,
            quantization_mode="exact_integer_ticks",
        ),
        topology=TopologySpec(
            machine_count_convention="m_processing_plus_separate_m0",
            num_batch_machines=1,
            batch_capacity=batch_capacity,
            batch_layout=batch_layout,
            buffer_capacity_mode="num_jobs",
            buffer_capacity_lots_override=None,
            buffer_id="M0",
            robot_id="R1",
            robot_home="M0",
            discrete_id_prefix="M",
            batch_id_prefix="M",
            job_id_prefix="J",
        ),
        route=RouteSpec(
            discrete_visit_order="sequential_per_loop",
            inter_op_buffer_return=inter_op_buffer_return,
            inter_op_buffer_return_bps=inter_op_buffer_return_bps,
            append_terminal_buffer_op=append_terminal_buffer_op,
        ),
        skip=SkipSpec(
            target="discrete_only",
            sampling_mode=skip_sampling_mode,
            rate_bps_by_L={"1": 0, "2": 500, "5": 1000},
            rate_bps_override=None,
            empty_discrete_job_policy=empty_discrete_job_policy,
            empty_loop_policy="allow",
            min_discrete_ops_per_job=1,
            max_resample_attempts=1000,
        ),
        batch_op=BatchOpSpec(
            ops_per_job=1,
            insert_timing=batch_insert_timing,
            position_policy=batch_position_policy,
            position_independence="per_job_independent",
        ),
        processing_time=ProcessingTimeSpec(
            discrete_min_ticks=1,
            discrete_max_ticks=70,
            discrete_distribution=discrete_p_distribution,
            discrete_hierarchy=discrete_p_hierarchy,
            batch_ticks=150,
            qty_correlation="independent",
        ),
        quantity=QuantitySpec(
            min_qty=1,
            max_qty=6,
            distribution="discrete_uniform_int",
            enforce_qty_fits_batch=True,
            enforce_solo_balanceable=True,
        ),
        transport=TransportSpec(
            min_ticks=3,
            max_ticks=7,
            resolution_ticks=1,
            distribution=tt_distribution,
            symmetric=tt_symmetric,
            diag_zero=True,
            min_offdiag_ticks=1,
            scope="per_instance",
            triangle_inequality=tt_triangle_inequality,
            reject_max_attempts=100_000,
        ),
        seed_strategy=SeedStrategySpec(
            prng_algorithm=PRNG_ALGORITHM,
            instance_domain=INSTANCE_DOMAIN,
            algorithm_domain=ALGORITHM_DOMAIN,
            substreams=DEFAULT_SUBSTREAMS,
            sampling_hierarchy=SamplingHierarchySpec(
                transport_matrix="per_instance",
                job_qty="per_job",
                route_order="per_job_loop",
                op_skip=skip_hierarchy_map[skip_sampling_mode],
                batch_position="per_job",
                discrete_processing_time=discrete_p_hierarchy,
                batch_processing_time="constant",
            ),
        ),
        rules_contract=RulesContractSpec(
            owner="rules",
            intended_qty_transport_mode=intended_qty_transport_mode,
            qty_multiplier_basis="real_job_qty",
            virtual_unit_qty=1,
            compatible_ding_m0_transport_times=("per_trip", "per_unit_at_batch"),
            empty_travel="ignored",
            post_completion_cleanup="optional_unblock_uncounted",
            virtual_unload_intermediate_batch=virtual_unload_intermediate_batch,
            virtual_unload_final_batch=virtual_unload_final_batch,
            virtual_missing_unload_release="never",
            capacity_check_target="post_balance_loaded_qty",
            balance_predicate="ding2024_layout",
            buffer_occupancy_unit="lot",
            buffer_in_transit_occupies=False,
            buffer_initial_state="all_real_lots_at_buffer_t0",
            virtual_occupies_buffer=False,
        ),
    )
    validate_spec(spec)
    return spec
