"""GeneratorSpec v1 (`fsp-bpm-lb-t/generator-spec@1`) contract, validation, and presets.

Extends WP11 GeneratorSpec v0 by encoding all DESIGN-v1.0 §6.2 G1-G12 gap decisions plus
the 4 additional contract decisions (E1-E4) as an explicit, schema-validated `gap_contract`
(carrying `decision`, `owner`, `evidence_strength`, `basis`, and `spec_fields`), pinning
version `"1.0.0"`, adopting v1 domain separation (`instance-seed@v1` / `algorithm-seed@v1`),
and adding declarative `stress_profile` specifications for `stress-dev/` families.

All numeric fields are strict integers (ticks or basis points) so every v1 spec passes
`ding_m0_ref.strict_loads` with zero floating-point tokens and produces a canonical JCS
SHA-256 digest.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from .rng import (
    ALGORITHM_DOMAIN_V1,
    DEFAULT_SUBSTREAMS,
    INSTANCE_DOMAIN_V1,
    PRNG_ALGORITHM,
)
from .spec import (
    BatchOpSpec,
    DING_27_CONFIGS,
    ProcessingTimeSpec,
    QuantitySpec,
    RouteSpec,
    RulesContractSpec,
    SamplingHierarchySpec,
    SeedStrategySpec,
    SkipSpec,
    TimeScaleSpec,
    TopologySpec,
    TransportSpec,
    canonical_digest,
    canonical_jcs,
    is_solo_balanceable,
)

GENERATOR_SPEC_V1_SCHEMA_ID = "fsp-bpm-lb-t/generator-spec@1"
SCHEMA_V1_PATH = Path(__file__).resolve().parent / "schemas" / "generator-spec-v1.schema.json"
V1_VERSION = "1.0.0"

GAP_CONTRACT_KEYS: tuple[str, ...] = (
    "G1",
    "G2",
    "G3",
    "G4",
    "G5",
    "G6",
    "G7",
    "G8",
    "G9",
    "G10",
    "G11",
    "G12",
    "E1",
    "E2",
    "E3",
    "E4",
)

VALID_OWNERS: frozenset[str] = frozenset({"instance", "rules", "instance+rules", "protocol"})
VALID_EVIDENCE_STRENGTHS: frozenset[str] = frozenset(
    {"strong", "medium", "weak", "unidentifiable", "design_choice"}
)

# Balanced 15-instance strata plan for stress-dev family 1 (balance_capacity_conflict):
# Covers n in {6,10,15} (5 each), m in {3,6,10}, L in {1,2,5}, c in {6,8} (8/7),
# and layout in {cross,circle} (8/7).
BALANCE_CAPACITY_CONFLICT_PLAN: tuple[dict[str, Any], ...] = (
    {"n": 6, "m": 3, "L": 1, "batch_capacity": 6, "batch_layout": "cross", "seed": 0},
    {"n": 6, "m": 3, "L": 2, "batch_capacity": 6, "batch_layout": "circle", "seed": 1},
    {"n": 6, "m": 6, "L": 1, "batch_capacity": 8, "batch_layout": "cross", "seed": 2},
    {"n": 6, "m": 6, "L": 5, "batch_capacity": 8, "batch_layout": "circle", "seed": 3},
    {"n": 6, "m": 10, "L": 2, "batch_capacity": 6, "batch_layout": "circle", "seed": 4},
    {"n": 10, "m": 3, "L": 1, "batch_capacity": 8, "batch_layout": "cross", "seed": 0},
    {"n": 10, "m": 3, "L": 5, "batch_capacity": 6, "batch_layout": "cross", "seed": 1},
    {"n": 10, "m": 6, "L": 2, "batch_capacity": 6, "batch_layout": "circle", "seed": 2},
    {"n": 10, "m": 6, "L": 5, "batch_capacity": 8, "batch_layout": "circle", "seed": 3},
    {"n": 10, "m": 10, "L": 1, "batch_capacity": 8, "batch_layout": "cross", "seed": 4},
    {"n": 15, "m": 3, "L": 2, "batch_capacity": 6, "batch_layout": "cross", "seed": 0},
    {"n": 15, "m": 6, "L": 1, "batch_capacity": 8, "batch_layout": "circle", "seed": 1},
    {"n": 15, "m": 6, "L": 2, "batch_capacity": 6, "batch_layout": "circle", "seed": 2},
    {"n": 15, "m": 10, "L": 2, "batch_capacity": 8, "batch_layout": "cross", "seed": 3},
    {"n": 15, "m": 10, "L": 5, "batch_capacity": 6, "batch_layout": "cross", "seed": 4},
)

# Balanced 15-instance strata plan for stress-dev family 2 (staggered_batch_arrival):
# Covers n in {6,10,15} (5 each), m in {3,6,10}, L in {2,5} (7/8) with c=12, cross layout
# so batch-arrival staggering is isolated from capacity-conflict stress.
STAGGERED_BATCH_ARRIVAL_PLAN: tuple[dict[str, Any], ...] = (
    {"n": 6, "m": 3, "L": 2, "batch_capacity": 12, "batch_layout": "cross", "seed": 0},
    {"n": 6, "m": 3, "L": 5, "batch_capacity": 12, "batch_layout": "cross", "seed": 1},
    {"n": 6, "m": 6, "L": 2, "batch_capacity": 12, "batch_layout": "cross", "seed": 2},
    {"n": 6, "m": 6, "L": 5, "batch_capacity": 12, "batch_layout": "cross", "seed": 3},
    {"n": 6, "m": 10, "L": 2, "batch_capacity": 12, "batch_layout": "cross", "seed": 4},
    {"n": 10, "m": 3, "L": 2, "batch_capacity": 12, "batch_layout": "cross", "seed": 0},
    {"n": 10, "m": 3, "L": 5, "batch_capacity": 12, "batch_layout": "cross", "seed": 1},
    {"n": 10, "m": 6, "L": 2, "batch_capacity": 12, "batch_layout": "cross", "seed": 2},
    {"n": 10, "m": 6, "L": 5, "batch_capacity": 12, "batch_layout": "cross", "seed": 3},
    {"n": 10, "m": 10, "L": 5, "batch_capacity": 12, "batch_layout": "cross", "seed": 4},
    {"n": 15, "m": 3, "L": 5, "batch_capacity": 12, "batch_layout": "cross", "seed": 0},
    {"n": 15, "m": 6, "L": 2, "batch_capacity": 12, "batch_layout": "cross", "seed": 1},
    {"n": 15, "m": 6, "L": 5, "batch_capacity": 12, "batch_layout": "cross", "seed": 2},
    {"n": 15, "m": 10, "L": 2, "batch_capacity": 12, "batch_layout": "cross", "seed": 3},
    {"n": 15, "m": 10, "L": 5, "batch_capacity": 12, "batch_layout": "cross", "seed": 4},
)


@dataclass(frozen=True)
class GapContractEntry:
    """One auditable gap decision entry from DESIGN-v1.0 §6.2."""

    title: str
    decision: str
    owner: str
    evidence_strength: str
    basis: str
    spec_fields: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "decision": self.decision,
            "owner": self.owner,
            "evidence_strength": self.evidence_strength,
            "basis": self.basis,
            "spec_fields": list(self.spec_fields),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GapContractEntry":
        return cls(
            title=data["title"],
            decision=data["decision"],
            owner=data["owner"],
            evidence_strength=data["evidence_strength"],
            basis=data["basis"],
            spec_fields=tuple(data["spec_fields"]),
        )


def default_ding_v1_gap_contract() -> dict[str, GapContractEntry]:
    """Return the canonical DESIGN-v1.0 §6.2 G1-G12 + Extra #1-#4 contract."""
    return {
        "G1": GapContractEntry(
            title="Machine counting convention",
            decision=(
                "m processing machines M1..Mm where M1..M(m-1) are discrete and Mm is the batch machine "
                "(capacity c=12, layout='cross' by default); buffer M0 is counted separately (m+1 total nodes)."
            ),
            owner="instance",
            evidence_strength="strong",
            basis=(
                "DESIGN-v1.0 §6.2 G1: Table 2, §3.3, and Fig. 8 (10x3x2 plots M0, M1, M2, M3, Robot with "
                "M0 separate and last processing machine Mm as batch)."
            ),
            spec_fields=(
                "topology.machine_count_convention",
                "topology.num_batch_machines",
                "topology.batch_capacity",
                "topology.batch_layout",
            ),
        ),
        "G2": GapContractEntry(
            title="Inter-operation return to M0 buffer",
            decision=(
                "ding-replica-v1 does not force M0 visits between consecutive processing operations "
                "(inter_op_buffer_return='none'); returning to M0 to resolve blocking is a solver/decoder "
                "decision rather than encoded into synthetic routes. Appendix-derived datasets preserve real routes."
            ),
            owner="instance",
            evidence_strength="medium",
            basis=(
                "DESIGN-v1.0 §6.2 G2: §5.1, Fig. 8, and Algorithm 1; medium evidence (cannot assert the "
                "authors' generator behaves identically on every instance)."
            ),
            spec_fields=(
                "route.discrete_visit_order",
                "route.inter_op_buffer_return",
                "route.inter_op_buffer_return_bps",
            ),
        ),
        "G3": GapContractEntry(
            title="Batch operations per job",
            decision="Exactly 1 batch processing operation per job (ops_per_job=1), never skipped.",
            owner="instance",
            evidence_strength="strong",
            basis="DESIGN-v1.0 §6.2 G3/G9 & Ding 2024 p. 346: each job undergoes exactly one batch operation.",
            spec_fields=("batch_op.ops_per_job",),
        ),
        "G4": GapContractEntry(
            title="Processing time sampling hierarchy and distribution",
            decision=(
                "Discrete processing times sampled independently per (job, op) from discrete uniform integer "
                "ticks U{1..70} (0.1-7.0 min); batch processing time fixed at 150 ticks (15.0 min)."
            ),
            owner="instance",
            evidence_strength="weak",
            basis=(
                "DESIGN-v1.0 §6.2 G4: weak evidence for independent per-(job, op) discrete uniform tick "
                "hierarchy (inferred to avoid continuous rounding endpoint bias); batch duration 15.0 min is explicit."
            ),
            spec_fields=(
                "processing_time.discrete_min_ticks",
                "processing_time.discrete_max_ticks",
                "processing_time.discrete_distribution",
                "processing_time.discrete_hierarchy",
                "processing_time.batch_ticks",
                "processing_time.qty_correlation",
            ),
        ),
        "G5": GapContractEntry(
            title="Transport matrix symmetry and scope",
            decision=(
                "Per-instance symmetric zero-diagonal transport matrix on the 0.1-min integer tick grid "
                "(off-diagonal U{3..7} ticks, strictly >= 1)."
            ),
            owner="instance",
            evidence_strength="medium",
            basis=(
                "DESIGN-v1.0 §6.2 G5/G12: §5.1(3) U[0.3, 0.7] min and Appendix A Table A.1 symmetric "
                "zero-diagonal matrix (containing 4 triangle-inequality violating pairs: (0,8),(1,2),(4,5),(7,8))."
            ),
            spec_fields=(
                "transport.min_ticks",
                "transport.max_ticks",
                "transport.symmetric",
                "transport.diag_zero",
                "transport.min_offdiag_ticks",
                "transport.scope",
            ),
        ),
        "G6": GapContractEntry(
            title="Quantity effect on transport time",
            decision=(
                "Four modes parameterized (none / enter_bpm_by_q / enter_exit_bpm_by_q / all_by_q); "
                "default recorded in rules_contract is enter_exit_bpm_by_q (= frozen rules@3 per_unit_at_batch: "
                "batch-entry scales by real+virtual units, batch-exit scales by real job qty only, "
                "basis='real_job_qty', virtual_unit_qty=1) per D-008. enter_bpm_by_q is retained as a "
                "sensitivity variant only (requires an additional outbound unload overhead to remain "
                "compatible with Appendix A). Generated instance@3 bytes remain 100% compatible with "
                "frozen rules@3 per_trip and per_unit_at_batch."
            ),
            owner="rules",
            evidence_strength="unidentifiable",
            basis=(
                "D-008 & DESIGN-v1.0 §6.2 G6 (unidentifiable: Appendix A single batch visit, q=3): "
                "frozen judge verification reproduces 41/41 Table A.2 completion times (76.0 min) under "
                "rules@3 per_unit_at_batch (enter_exit_bpm_by_q, outbound real jobs only), whereas "
                "enter_bpm_by_q under-predicts j=14 by 1.4 min (74.6 != 76.0 min) unless an additional "
                "outbound unload overhead is assumed; however, Appendix A has only a single batch visit "
                "(q=3), which cannot distinguish per_unit_at_batch from per_trip + fixed load/unload "
                "overhead, and Fig. 8 does not disclose job q values."
            ),
            spec_fields=(
                "rules_contract.intended_qty_transport_mode",
                "rules_contract.qty_multiplier_basis",
                "rules_contract.virtual_unit_qty",
                "rules_contract.compatible_ding_m0_transport_times",
            ),
        ),
        "G7": GapContractEntry(
            title="Discrete operation skip mechanism and empty-job policy",
            decision=(
                "Skip discrete operations only via exact rational Bernoulli draws by L (L=1: 0 bps, L=2: 500 bps, "
                "L=5: 1000 bps); reject and resample a job if all discrete ops are skipped (min_discrete_ops_per_job=1); "
                "allow empty loops while logging skip_job_rejections, skip_loop_rejections, and empty_loops_observed."
            ),
            owner="instance",
            evidence_strength="medium",
            basis=(
                "DESIGN-v1.0 §6.2 G7: medium evidence; §5.1 specifies 0%/5%/10% skip rates for L=1/2/5, "
                "discrete-only preserves G3, and empty-job handling plus rejection counts are registered."
            ),
            spec_fields=(
                "skip.target",
                "skip.sampling_mode",
                "skip.rate_bps_by_L",
                "skip.rate_bps_override",
                "skip.empty_discrete_job_policy",
                "skip.empty_loop_policy",
                "skip.min_discrete_ops_per_job",
            ),
        ),
        "G8": GapContractEntry(
            title="Empty robot travel",
            decision=(
                "Empty robot travel is ignored (empty_travel='ignored'); any future variant modeling empty travel "
                "must explicitly define arm origin, destination, and objective inclusion."
            ),
            owner="rules",
            evidence_strength="weak",
            basis="DESIGN-v1.0 §6.2 G8: weak evidence; matches Ding 2024 Eq. (3) and frozen rules@3.",
            spec_fields=("rules_contract.empty_travel",),
        ),
        "G9": GapContractEntry(
            title="Batch insertion position and timing",
            decision=(
                "Insert the batch operation after discrete skipping at a slot sampled uniformly over all (k+1) "
                "slots [0..k] independently per job (insert_timing='after_skip', position_policy='uniform_all_slots')."
            ),
            owner="instance",
            evidence_strength="design_choice",
            basis=(
                "DESIGN-v1.0 §6.2 G3/G9: Fig. 8 proves slot 0 is reachable (J6), while the exact insertion "
                "probability law is unidentifiable; uniform_all_slots is our explicit public sampling design."
            ),
            spec_fields=(
                "batch_op.insert_timing",
                "batch_op.position_policy",
                "batch_op.position_independence",
            ),
        ),
        "G10": GapContractEntry(
            title="Terminal return to M0 and post-completion cleanup",
            decision=(
                "Synthetic routes omit a mandatory terminal M0 operation (append_terminal_buffer_op=false); "
                "makespan is last route op end, separated from optional post-completion unblock cleanup "
                "(post_completion_cleanup='optional_unblock_uncounted')."
            ),
            owner="instance+rules",
            evidence_strength="medium",
            basis=(
                "DESIGN-v1.0 §6.2 G10: Fig. 8 final batch end time matches reported makespan, distinguishing "
                "mandatory M0 return completion from uncounted post-production cleanup."
            ),
            spec_fields=(
                "route.append_terminal_buffer_op",
                "rules_contract.post_completion_cleanup",
            ),
        ),
        "G11": GapContractEntry(
            title="Virtual balance unit unloading",
            decision=(
                "Intermediate-batch and final-batch virtual unload policies are declared separately (default 'none' "
                "for both; rules@3 also supports 'trip_to_supply'); missing required unload never releases batch machine."
            ),
            owner="rules",
            evidence_strength="unidentifiable",
            basis=(
                "DESIGN-v1.0 §6.2 G11: unidentifiable from available paper evidence (requires a two-consecutive-batch "
                "discriminating example)."
            ),
            spec_fields=(
                "rules_contract.virtual_unload_intermediate_batch",
                "rules_contract.virtual_unload_final_batch",
                "rules_contract.virtual_missing_unload_release",
            ),
        ),
        "G12": GapContractEntry(
            title="Quantity discrete integer domain, TT grid resolution, and triangle inequality",
            decision=(
                "Job quantities q are discrete integers U{1..6}; TT entries lie on the 0.1-min integer tick grid "
                "with explicit triangle_inequality switch defaulting to 'none' (and controlled 'reject' and "
                "'shortest_path_closure' modes)."
            ),
            owner="instance",
            evidence_strength="medium",
            basis=(
                "DESIGN-v1.0 §6.2 G5/G12: integer q is required for parity/layout balancing; Appendix A Table A.1 "
                "has 4 triangle-inequality violations ((0,8),(1,2),(4,5),(7,8)), motivating default 'none' plus "
                "explicit metric switches."
            ),
            spec_fields=(
                "quantity.min_qty",
                "quantity.max_qty",
                "quantity.distribution",
                "transport.resolution_ticks",
                "transport.distribution",
                "transport.triangle_inequality",
                "transport.reject_max_attempts",
            ),
        ),
        "E1": GapContractEntry(
            title="Extra #1: Pre- vs post-balance capacity and balance predicate",
            decision=(
                "Capacity and Ding-2024 layout balance are checked on post-balance loaded_qty = real_qty + "
                "virtual_units <= c; generator enforces I.qty_fits_batch (q_i <= c) and configurable solo-balanceability."
            ),
            owner="instance+rules",
            evidence_strength="design_choice",
            basis=(
                "DESIGN-v1.0 §6.2 +4 (#1): aligns GeneratorSpec quantity constraints with frozen rules@3 "
                "capacity_applies_to='loaded_qty' and balance_predicate='ding2024_layout'."
            ),
            spec_fields=(
                "quantity.enforce_qty_fits_batch",
                "quantity.enforce_solo_balanceable",
                "rules_contract.capacity_check_target",
                "rules_contract.balance_predicate",
            ),
        ),
        "E2": GapContractEntry(
            title="Extra #2: M0 buffer capacity unit, initial state, and release semantics",
            decision=(
                "M0 buffer capacity defaults to n lots (buffer_capacity_mode='num_jobs'); occupancy unit is 'lot', "
                "in-transit lots do not occupy M0, all real lots start at M0 at t=0, and virtual units never occupy M0."
            ),
            owner="instance+rules",
            evidence_strength="strong",
            basis=(
                "DESIGN-v1.0 §6.2 +4 (#2) & Ding 2024 p. 336: buffer capacity equals n lots; aligns with "
                "I.initial_buffer and frozen rules@3 buffer semantics."
            ),
            spec_fields=(
                "topology.buffer_capacity_mode",
                "topology.buffer_capacity_lots_override",
                "rules_contract.buffer_occupancy_unit",
                "rules_contract.buffer_in_transit_occupies",
                "rules_contract.buffer_initial_state",
                "rules_contract.virtual_occupies_buffer",
            ),
        ),
        "E3": GapContractEntry(
            title="Extra #3: Sampling hierarchy and split deterministic seed streams",
            decision=(
                "Pure-stdlib sha256-ctr-v1 PRNG with strict domain separation between instance seeds "
                "(instance-seed@v1) and algorithm seeds (algorithm-seed@v1), partition namespace isolation "
                "(dev / stress-dev / holdout), and 6 independent CRN substreams (qty, route, skip, batch_pos, tp, tt)."
            ),
            owner="protocol",
            evidence_strength="design_choice",
            basis=(
                "DESIGN-v1.0 §6.2 +4 (#3) & §6.5: guarantees cross-platform byte-exact reproducibility, "
                "Common Random Numbers across single-axis sensitivity comparisons, and anti-leakage separation."
            ),
            spec_fields=(
                "seed_strategy.prng_algorithm",
                "seed_strategy.instance_domain",
                "seed_strategy.algorithm_domain",
                "seed_strategy.substreams",
                "seed_strategy.sampling_hierarchy",
            ),
        ),
        "E4": GapContractEntry(
            title="Extra #4: Time scale quantization",
            decision=(
                "All processing and transport durations are exact integer ticks at 0.1-min resolution "
                "(ticks_per_minute=10, quantization_mode='exact_integer_ticks'); zero floating-point tokens."
            ),
            owner="instance",
            evidence_strength="design_choice",
            basis=(
                "DESIGN-v1.0 §6.2 +4 (#4) & §6.1: eliminates IEEE-754 serialization drift and guarantees "
                "strict_loads integer-only RFC 8785 JCS determinism."
            ),
            spec_fields=(
                "time_scale.time_unit",
                "time_scale.ticks_per_minute",
                "time_scale.quantization_mode",
            ),
        ),
    }


def default_ding_v1_rules_contract(
    *,
    intended_qty_transport_mode: str = "enter_exit_bpm_by_q",
) -> RulesContractSpec:
    """Return GeneratorSpec v1 default rules_contract (D-008: enter_exit_bpm_by_q = per_unit_at_batch)."""
    return RulesContractSpec(
        owner="rules",
        intended_qty_transport_mode=intended_qty_transport_mode,
        qty_multiplier_basis="real_job_qty",
        virtual_unit_qty=1,
        compatible_ding_m0_transport_times=("per_trip", "per_unit_at_batch"),
        empty_travel="ignored",
        post_completion_cleanup="optional_unblock_uncounted",
        virtual_unload_intermediate_batch="none",
        virtual_unload_final_batch="none",
        virtual_missing_unload_release="never",
        capacity_check_target="post_balance_loaded_qty",
        balance_predicate="ding2024_layout",
        buffer_occupancy_unit="lot",
        buffer_in_transit_occupies=False,
        buffer_initial_state="all_real_lots_at_buffer_t0",
        virtual_occupies_buffer=False,
    )


@dataclass(frozen=True)
class GeneratorSpecV1:
    """GeneratorSpec v1 with explicit G1-G12 + E1-E4 contract and optional stress profile."""

    schema: str = GENERATOR_SPEC_V1_SCHEMA_ID
    spec_id: str = "ding-replica-v1"
    version: str = V1_VERSION
    time_scale: TimeScaleSpec = field(default_factory=TimeScaleSpec)
    topology: TopologySpec = field(default_factory=TopologySpec)
    route: RouteSpec = field(default_factory=RouteSpec)
    skip: SkipSpec = field(default_factory=SkipSpec)
    batch_op: BatchOpSpec = field(default_factory=BatchOpSpec)
    processing_time: ProcessingTimeSpec = field(default_factory=ProcessingTimeSpec)
    quantity: QuantitySpec = field(default_factory=QuantitySpec)
    transport: TransportSpec = field(default_factory=TransportSpec)
    seed_strategy: SeedStrategySpec = field(
        default_factory=lambda: SeedStrategySpec(
            prng_algorithm=PRNG_ALGORITHM,
            instance_domain=INSTANCE_DOMAIN_V1,
            algorithm_domain=ALGORITHM_DOMAIN_V1,
            substreams=DEFAULT_SUBSTREAMS,
            sampling_hierarchy=SamplingHierarchySpec(),
        )
    )
    rules_contract: RulesContractSpec = field(default_factory=default_ding_v1_rules_contract)
    stress_profile: dict[str, Any] = field(default_factory=lambda: {"kind": "none"})
    gap_contract: dict[str, GapContractEntry] = field(default_factory=default_ding_v1_gap_contract)

    def to_dict(self) -> dict[str, Any]:
        d = {
            "schema": self.schema,
            "spec_id": self.spec_id,
            "version": self.version,
            "time_scale": dataclasses.asdict(self.time_scale),
            "topology": dataclasses.asdict(self.topology),
            "route": dataclasses.asdict(self.route),
            "skip": {
                **dataclasses.asdict(self.skip),
                "rate_bps_by_L": {str(k): int(v) for k, v in self.skip.rate_bps_by_L.items()},
            },
            "batch_op": dataclasses.asdict(self.batch_op),
            "processing_time": dataclasses.asdict(self.processing_time),
            "quantity": dataclasses.asdict(self.quantity),
            "transport": dataclasses.asdict(self.transport),
            "seed_strategy": {
                **dataclasses.asdict(self.seed_strategy),
                "substreams": list(self.seed_strategy.substreams),
            },
            "rules_contract": {
                **dataclasses.asdict(self.rules_contract),
                "compatible_ding_m0_transport_times": list(
                    self.rules_contract.compatible_ding_m0_transport_times
                ),
            },
            "stress_profile": json.loads(json.dumps(self.stress_profile)),
            "gap_contract": {k: self.gap_contract[k].to_dict() for k in GAP_CONTRACT_KEYS},
        }
        return d

    def canonical_bytes(self) -> bytes:
        return canonical_jcs(self.to_dict())

    def digest(self) -> str:
        return "sha256:" + hashlib.sha256(self.canonical_bytes()).hexdigest()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GeneratorSpecV1":
        validate_spec_v1_dict(data)
        ss = data["seed_strategy"]
        rc = data["rules_contract"]
        gc = {k: GapContractEntry.from_dict(data["gap_contract"][k]) for k in GAP_CONTRACT_KEYS}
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
            stress_profile=json.loads(json.dumps(data["stress_profile"])),
            gap_contract=gc,
        )


_VALIDATOR_V1_CACHE: Draft202012Validator | None = None


def load_generator_spec_v1_validator() -> Draft202012Validator:
    global _VALIDATOR_V1_CACHE
    if _VALIDATOR_V1_CACHE is None:
        schema = json.loads(SCHEMA_V1_PATH.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        _VALIDATOR_V1_CACHE = Draft202012Validator(schema)
    return _VALIDATOR_V1_CACHE


def _dotted_field_exists(root: dict[str, Any], path: str) -> bool:
    cur: Any = root
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False
        cur = cur[part]
    return True


def validate_spec_v1_dict(data: dict[str, Any]) -> None:
    """Validate GeneratorSpec v1 dict against JSON Schema and cross-field semantic invariants."""
    validator = load_generator_spec_v1_validator()
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.path))
    if errors:
        msg = "; ".join(f"{'.'.join(str(p) for p in e.path) or '<root>'}: {e.message}" for e in errors)
        raise ValueError(f"GeneratorSpec v1 schema validation failed: {msg}")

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

    sp = data["stress_profile"]
    sp_kind = sp["kind"]
    if sp_kind == "none":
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
    elif sp_kind == "balance_capacity_conflict":
        if len(sp["near_capacity_offsets"]) != len(sp["near_capacity_weights_bps"]):
            raise ValueError("near_capacity_offsets and near_capacity_weights_bps must have equal length")
        if len(sp["small_lots"]) != len(sp["small_lot_weights_bps"]):
            raise ValueError("small_lots and small_lot_weights_bps must have equal length")
        total_bps = sum(sp["near_capacity_weights_bps"]) + sum(sp["small_lot_weights_bps"])
        if total_bps != 10_000:
            raise ValueError(f"balance_capacity_conflict weights must sum to 10000 bps, got {total_bps}")
        for cap in sp["capacities"]:
            near_vals = [cap - off for off in sp["near_capacity_offsets"]]
            if any(v < 1 for v in near_vals):
                raise ValueError(f"near_capacity_offsets produce non-positive qty for cap={cap}")
            all_vals = near_vals + list(sp["small_lots"])
            if len(all_vals) != len(set(all_vals)):
                raise ValueError(f"near-capacity and small_lots collide for cap={cap}: {all_vals}")
            if qty["enforce_qty_fits_batch"] and max(all_vals) > cap:
                raise ValueError(f"stress profile lot exceeds capacity {cap}: {all_vals}")
            if qty["enforce_solo_balanceable"]:
                for lay in sp["layouts"]:
                    bad = [q for q in all_vals if not is_solo_balanceable(lay, cap, q)]
                    if bad:
                        raise ValueError(f"unbalanceable solo lots {bad} under layout={lay}, c={cap}")
    elif sp_kind == "staggered_batch_arrival":
        if sp["early_pre_batch_p_min_ticks"] > sp["early_pre_batch_p_max_ticks"]:
            raise ValueError("early_pre_batch_p_min_ticks must be <= early_pre_batch_p_max_ticks")
        if sp["late_pre_batch_p_min_ticks"] > sp["late_pre_batch_p_max_ticks"]:
            raise ValueError("late_pre_batch_p_min_ticks must be <= late_pre_batch_p_max_ticks")
        if sp["early_pre_batch_p_min_ticks"] < pt["discrete_min_ticks"]:
            raise ValueError("early_pre_batch_p_min_ticks must be >= processing_time.discrete_min_ticks")
        if sp["late_pre_batch_p_max_ticks"] > pt["discrete_max_ticks"]:
            raise ValueError("late_pre_batch_p_max_ticks must be <= processing_time.discrete_max_ticks")
        if sp["early_pre_batch_p_max_ticks"] >= sp["late_pre_batch_p_min_ticks"]:
            raise ValueError("early pre-batch p range must be strictly below late pre-batch p range")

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

    # Verify every gap_contract entry references real fields in the spec
    gc = data["gap_contract"]
    for key in GAP_CONTRACT_KEYS:
        entry = gc[key]
        if entry["owner"] not in VALID_OWNERS:
            raise ValueError(f"gap_contract.{key}.owner invalid: {entry['owner']!r}")
        if entry["evidence_strength"] not in VALID_EVIDENCE_STRENGTHS:
            raise ValueError(f"gap_contract.{key}.evidence_strength invalid: {entry['evidence_strength']!r}")
        for fpath in entry["spec_fields"]:
            if not _dotted_field_exists(data, fpath):
                raise ValueError(f"gap_contract.{key} references unknown spec field {fpath!r}")


def validate_spec_v1(spec: GeneratorSpecV1) -> None:
    validate_spec_v1_dict(spec.to_dict())


def ding_replica_v1(
    *,
    spec_id: str = "ding-replica-v1",
    batch_capacity: int = 12,
    batch_layout: str = "cross",
    tt_triangle_inequality: str = "none",
    intended_qty_transport_mode: str = "enter_exit_bpm_by_q",
) -> GeneratorSpecV1:
    """Return the frozen GeneratorSpec v1 (`ding-replica-v1`, version `1.0.0`)."""
    spec = GeneratorSpecV1(
        schema=GENERATOR_SPEC_V1_SCHEMA_ID,
        spec_id=spec_id,
        version=V1_VERSION,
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
            inter_op_buffer_return="none",
            inter_op_buffer_return_bps=0,
            append_terminal_buffer_op=False,
        ),
        skip=SkipSpec(
            target="discrete_only",
            sampling_mode="bernoulli_per_op",
            rate_bps_by_L={"1": 0, "2": 500, "5": 1000},
            rate_bps_override=None,
            empty_discrete_job_policy="reject_and_resample_job",
            empty_loop_policy="allow",
            min_discrete_ops_per_job=1,
            max_resample_attempts=1000,
        ),
        batch_op=BatchOpSpec(
            ops_per_job=1,
            insert_timing="after_skip",
            position_policy="uniform_all_slots",
            position_independence="per_job_independent",
        ),
        processing_time=ProcessingTimeSpec(
            discrete_min_ticks=1,
            discrete_max_ticks=70,
            discrete_distribution="discrete_uniform_ticks",
            discrete_hierarchy="per_job_op",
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
            distribution="discrete_uniform_ticks",
            symmetric=True,
            diag_zero=True,
            min_offdiag_ticks=1,
            scope="per_instance",
            triangle_inequality=tt_triangle_inequality,
            reject_max_attempts=100_000,
        ),
        seed_strategy=SeedStrategySpec(
            prng_algorithm=PRNG_ALGORITHM,
            instance_domain=INSTANCE_DOMAIN_V1,
            algorithm_domain=ALGORITHM_DOMAIN_V1,
            substreams=DEFAULT_SUBSTREAMS,
            sampling_hierarchy=SamplingHierarchySpec(
                transport_matrix="per_instance",
                job_qty="per_job",
                route_order="per_job_loop",
                op_skip="per_job_discrete_op",
                batch_position="per_job",
                discrete_processing_time="per_job_op",
                batch_processing_time="constant",
            ),
        ),
        rules_contract=default_ding_v1_rules_contract(
            intended_qty_transport_mode=intended_qty_transport_mode,
        ),
        stress_profile={"kind": "none"},
        gap_contract=default_ding_v1_gap_contract(),
    )
    validate_spec_v1(spec)
    return spec


def stress_balance_capacity_conflict_v1() -> GeneratorSpecV1:
    """GeneratorSpec v1 for `stress-dev/balance_capacity_conflict` (15 instances)."""
    gc = default_ding_v1_gap_contract()
    gc["G1"] = GapContractEntry(
        title="Machine counting convention (tight batch capacity stress)",
        decision=(
            "m processing machines M1..Mm with separate M0; batch machine uses tight capacities "
            "c in {6, 8} across both 'cross' and 'circle' layouts per stress_profile.strata_plan."
        ),
        owner="instance",
        evidence_strength="design_choice",
        basis=(
            "DESIGN-v1.0 §6.5 stress-dev: deliberately stresses packing capacity conflict and layout "
            "balancing across both Ding 2024 batch layouts while retaining I.qty_fits_batch."
        ),
        spec_fields=(
            "topology.machine_count_convention",
            "topology.batch_capacity",
            "topology.batch_layout",
            "stress_profile.capacities",
            "stress_profile.layouts",
        ),
    )
    gc["G12"] = GapContractEntry(
        title="Heterogeneous near-capacity + small/odd quantity stress profile",
        decision=(
            "Quantities follow a bimodal weighted profile combining near-capacity lots (q=c-1 at 3000 bps, "
            "q=c-2 at 2500 bps) with small/odd lots (q in {1,2,3} at 2000/1000/1500 bps), ensuring mixed "
            "parity (never all-odd) and >= 30% pairwise capacity collision (q_i + q_j > c)."
        ),
        owner="instance",
        evidence_strength="design_choice",
        basis=(
            "DESIGN-v1.0 §6.5 stress-dev: unlike default c=12 with q in {1..6} where 0% of pairs exceed c, "
            "this profile creates frequent pairwise capacity collisions, exact-complement pairing (c-1 with 1), "
            "and tight post-balance virtual loads (r=c-1 -> loaded=c) under both cross and circle."
        ),
        spec_fields=(
            "quantity.min_qty",
            "quantity.max_qty",
            "quantity.distribution",
            "stress_profile.near_capacity_offsets",
            "stress_profile.near_capacity_weights_bps",
            "stress_profile.small_lots",
            "stress_profile.small_lot_weights_bps",
        ),
    )

    spec = GeneratorSpecV1(
        schema=GENERATOR_SPEC_V1_SCHEMA_ID,
        spec_id="ding-stress-balance-capacity-conflict-v1",
        version=V1_VERSION,
        topology=TopologySpec(
            machine_count_convention="m_processing_plus_separate_m0",
            num_batch_machines=1,
            batch_capacity=6,
            batch_layout="cross",
            buffer_capacity_mode="num_jobs",
        ),
        quantity=QuantitySpec(
            min_qty=1,
            max_qty=7,
            distribution="stress_near_capacity_bimodal_bps",
            enforce_qty_fits_batch=True,
            enforce_solo_balanceable=True,
        ),
        seed_strategy=SeedStrategySpec(
            prng_algorithm=PRNG_ALGORITHM,
            instance_domain=INSTANCE_DOMAIN_V1,
            algorithm_domain=ALGORITHM_DOMAIN_V1,
            substreams=DEFAULT_SUBSTREAMS,
            sampling_hierarchy=SamplingHierarchySpec(
                transport_matrix="per_instance",
                job_qty="per_instance_profile",
                route_order="per_job_loop",
                op_skip="per_job_discrete_op",
                batch_position="per_job",
                discrete_processing_time="per_job_op",
                batch_processing_time="constant",
            ),
        ),
        stress_profile={
            "kind": "balance_capacity_conflict",
            "family_id": "balance_capacity_conflict",
            "capacities": [6, 8],
            "layouts": ["cross", "circle"],
            "near_capacity_offsets": [1, 2],
            "near_capacity_weights_bps": [3000, 2500],
            "small_lots": [1, 2, 3],
            "small_lot_weights_bps": [2000, 1000, 1500],
            "min_pair_collision_bps": 3000,
            "require_mixed_parity": True,
            "require_near_capacity_and_complement": True,
            "max_qty_resample_attempts": 1000,
            "strata_plan": [dict(item) for item in BALANCE_CAPACITY_CONFLICT_PLAN],
        },
        gap_contract=gc,
    )
    validate_spec_v1(spec)
    return spec


def stress_staggered_batch_arrival_v1() -> GeneratorSpecV1:
    """GeneratorSpec v1 for `stress-dev/staggered_batch_arrival` (15 instances)."""
    gc = default_ding_v1_gap_contract()
    gc["G4"] = GapContractEntry(
        title="Processing time stratification for staggered batch arrival",
        decision=(
            "Discrete processing times remain inside Ding's [1..70] tick domain, stratified by batch cohort: "
            "early-cohort pre-batch ops draw from U{1..15} ticks, late-cohort pre-batch ops draw from U{40..70} "
            "ticks, and all post-batch ops draw from standard U{1..70} ticks; batch_ticks=150."
        ),
        owner="instance",
        evidence_strength="design_choice",
        basis=(
            "DESIGN-v1.0 §6.5 stress-dev: induces wide bimodal earliest-batch-arrival gaps (>=100 ticks, "
            "typically multiples of the 150-tick batch duration) while preserving standard processing bounds."
        ),
        spec_fields=(
            "processing_time.discrete_min_ticks",
            "processing_time.discrete_max_ticks",
            "stress_profile.early_pre_batch_p_min_ticks",
            "stress_profile.early_pre_batch_p_max_ticks",
            "stress_profile.late_pre_batch_p_min_ticks",
            "stress_profile.late_pre_batch_p_max_ticks",
        ),
    )
    gc["G9"] = GapContractEntry(
        title="Bimodal early/late batch insertion cohorts",
        decision=(
            "Jobs are deterministically partitioned into shuffled early (5000 bps) and late (5000 bps) cohorts "
            "over L in {2, 5}: early jobs place their batch op at slot in {0, 1}, while late jobs place their "
            "batch op near the tail (>=80% of discrete ops and >=3 pre-batch discrete ops)."
        ),
        owner="instance",
        evidence_strength="design_choice",
        basis=(
            "DESIGN-v1.0 §6.5 stress-dev: stresses the batch-formation trade-off between immediate virtual-balanced "
            "dispatch of the early wave versus holding lots to co-batch with delayed arrivals."
        ),
        spec_fields=(
            "batch_op.position_policy",
            "batch_op.position_independence",
            "stress_profile.early_cohort_bps",
            "stress_profile.early_max_pre_batch_ops",
            "stress_profile.late_min_slot_bps",
            "stress_profile.late_min_pre_batch_ops",
        ),
    )

    spec = GeneratorSpecV1(
        schema=GENERATOR_SPEC_V1_SCHEMA_ID,
        spec_id="ding-stress-staggered-batch-arrival-v1",
        version=V1_VERSION,
        skip=SkipSpec(
            target="discrete_only",
            sampling_mode="bernoulli_per_op",
            rate_bps_by_L={"1": 0, "2": 500, "5": 1000},
            rate_bps_override=None,
            empty_discrete_job_policy="reject_and_resample_job",
            empty_loop_policy="allow",
            min_discrete_ops_per_job=3,
            max_resample_attempts=1000,
        ),
        batch_op=BatchOpSpec(
            ops_per_job=1,
            insert_timing="after_skip",
            position_policy="stress_bimodal_cohorts",
            position_independence="bimodal_cohort_partition",
        ),
        seed_strategy=SeedStrategySpec(
            prng_algorithm=PRNG_ALGORITHM,
            instance_domain=INSTANCE_DOMAIN_V1,
            algorithm_domain=ALGORITHM_DOMAIN_V1,
            substreams=DEFAULT_SUBSTREAMS,
            sampling_hierarchy=SamplingHierarchySpec(
                transport_matrix="per_instance",
                job_qty="per_job",
                route_order="per_job_loop",
                op_skip="per_job_discrete_op",
                batch_position="per_instance_cohorts",
                discrete_processing_time="per_job_op",
                batch_processing_time="constant",
            ),
        ),
        stress_profile={
            "kind": "staggered_batch_arrival",
            "family_id": "staggered_batch_arrival",
            "early_cohort_bps": 5000,
            "early_max_pre_batch_ops": 1,
            "early_pre_batch_p_min_ticks": 1,
            "early_pre_batch_p_max_ticks": 15,
            "late_min_slot_bps": 8000,
            "late_min_pre_batch_ops": 3,
            "late_pre_batch_p_min_ticks": 40,
            "late_pre_batch_p_max_ticks": 70,
            "shuffle_cohort_order": True,
            "strata_plan": [dict(item) for item in STAGGERED_BATCH_ARRIVAL_PLAN],
        },
        gap_contract=gc,
    )
    validate_spec_v1(spec)
    return spec


def build_holdout_spec_v1(
    base_spec: GeneratorSpecV1 | None = None,
    *,
    compatible_rules_digests: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build the spec-only holdout partition descriptor (ZERO instances generated/committed)."""
    if base_spec is None:
        base_spec = ding_replica_v1()
    validate_spec_v1(base_spec)
    if base_spec.stress_profile.get("kind") != "none":
        raise ValueError("holdout base_spec must use stress_profile.kind == 'none'")

    from .core import make_ding_m0_rules

    if compatible_rules_digests is None:
        compatible_rules_digests = {}
        for tt_mode in ("per_trip", "per_unit_at_batch"):
            for unload_mode in ("none", "trip_to_supply"):
                rid = f"ding-m0-{tt_mode.replace('_', '-')}-{unload_mode.replace('_', '-')}"
                compatible_rules_digests[rid] = canonical_digest(
                    make_ding_m0_rules(rules_id=rid, transport_time=tt_mode, virtual_unload=unload_mode)
                )

    return {
        "schema": "sapper-lab/holdout-spec@1",
        "status": "spec_only_unreleased",
        "partition": "holdout",
        "namespace": "holdout",
        "instances_generated": 0,
        "instances_committed": 0,
        "generator_spec_id": base_spec.spec_id,
        "generator_spec_version": base_spec.version,
        "generator_spec_digest": base_spec.digest(),
        "generator_spec_path": "generator_spec.json",
        "instance_schema": "fsp-bpm-lb-t/instance@3",
        "prng_algorithm": base_spec.seed_strategy.prng_algorithm,
        "instance_domain": base_spec.seed_strategy.instance_domain,
        "algorithm_domain": base_spec.seed_strategy.algorithm_domain,
        "compatible_ding_m0_rules_digests": compatible_rules_digests,
        "strata_count": len(DING_27_CONFIGS),
        "strata": [cfg.to_dict() for cfg in DING_27_CONFIGS],
        "seed_derivation_protocol": {
            "authority": "referee_L0_only",
            "derivation_gate": "after_preregistration_approved_by_auditor",
            "secret_seed_storage": "L0_host_restricted_never_in_git_or_drive",
            "commitment_scheme": "sha256_of_secret_salt_published_in_preregistration",
            "seed_count_policy": "determined_by_preregistered_power_analysis_N_R",
            "default_min_seeds_per_stratum": 5,
            "substream_derivation_formula": (
                "sha256(f'{instance_domain}|holdout|{config_key}|{derived_seed}|{stream_name}|{secret_salt}')"
            ),
            "retry_policy": "reuse_exact_derived_batch_never_resample",
            "retirement_policy": "publish_retired_seeds_only_after_study_close_and_human_approval",
        },
        "anti_leakage_requirements": {
            "forbidden_in_repo": [
                "holdout_instances",
                "holdout_secret_seed",
                "holdout_secret_salt",
                "unblinded_holdout_instance_digests",
            ],
            "screen_against_partitions": [
                "packages/scheduling/generator/v1/dev",
                "packages/scheduling/generator/v1/stress_dev/balance_capacity_conflict",
                "packages/scheduling/generator/v1/stress_dev/staggered_batch_arrival",
                "packages/scheduling/generator/sample_54",
            ],
            "checks": {
                "exact_instance_digest_disjoint": True,
                "job_relabeling_isomorphism_disjoint": True,
                "structural_multiset_collision_audit": True,
                "same_parent_near_neighbor_screening": True,
                "namespace_and_salt_domain_separation": True,
            },
            "on_collision_action": "reject_batch_and_increment_salt_epoch_before_unblinding",
        },
        "mounting_isomorphism": {
            "container_mount_mode": "single_instance_readonly_or_staged_dir",
            "relative_path_isomorphic_with_dev": True,
            "clear_writable_cache_between_instances": True,
        },
    }
