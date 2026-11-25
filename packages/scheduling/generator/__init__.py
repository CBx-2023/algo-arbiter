"""WP11: Ding et al. (2024) GeneratorSpec v0, canonical instance@3 generator, and diagnostics.

CLI submodules (`diagnostics`, `fig8_extract`, `cli`) are loaded lazily via `__getattr__`
so `python -m packages.scheduling.generator.<module>` runs without `runpy` import warnings.
"""
from __future__ import annotations

import importlib
from typing import Any

from .core import (
    GeneratedInstance,
    build_draft_catalog,
    count_triangle_violations,
    floyd_warshall_closure,
    generate_batch,
    generate_instance,
    make_ding_m0_rules,
    write_batch_with_catalog,
)
from .rng import (
    ALGORITHM_DOMAIN,
    ALGORITHM_DOMAIN_V1,
    DEFAULT_SUBSTREAMS,
    INSTANCE_DOMAIN,
    INSTANCE_DOMAIN_V1,
    PRNG_ALGORITHM,
    SHA256CounterRNG,
    build_substreams,
    derive_algorithm_seed,
    derive_substream_seed,
)
from .spec import (
    DING_27_CONFIGS,
    GENERATOR_SPEC_SCHEMA_ID,
    GeneratorSpec,
    InstanceConfig,
    canonical_digest,
    canonical_jcs,
    ding_replica_v0,
    is_solo_balanceable,
    validate_spec,
    validate_spec_dict,
)
from .spec_v1 import (
    BALANCE_CAPACITY_CONFLICT_PLAN,
    GAP_CONTRACT_KEYS,
    GENERATOR_SPEC_V1_SCHEMA_ID,
    STAGGERED_BATCH_ARRIVAL_PLAN,
    V1_VERSION,
    GapContractEntry,
    GeneratorSpecV1,
    build_holdout_spec_v1,
    default_ding_v1_gap_contract,
    ding_replica_v1,
    stress_balance_capacity_conflict_v1,
    stress_staggered_batch_arrival_v1,
    validate_spec_v1,
    validate_spec_v1_dict,
)

_LAZY_EXPORTS = {
    "compare_tt_triangle_modes": ".diagnostics",
    "compute_structural_lower_bounds": ".diagnostics",
    "diagnose_batch": ".diagnostics",
    "diagnose_instance": ".diagnostics",
    "inspect_transport_matrix": ".diagnostics",
    "job_isomorphism_hash": ".diagnostics",
    "structural_multiset_hash": ".diagnostics",
    "inspect_pdf_page": ".fig8_extract",
    "map_vector_bars_to_minutes": ".fig8_extract",
    "check_cross_partition_isolation": ".v1_partitions",
    "compare_tt_triangle_modes_v1": ".v1_partitions",
    "compare_v1_dev_against_sample54": ".v1_partitions",
    "compute_balance_capacity_metrics": ".v1_partitions",
    "compute_staggered_arrival_metrics": ".v1_partitions",
    "diagnose_balance_capacity_family": ".v1_partitions",
    "diagnose_staggered_arrival_family": ".v1_partitions",
    "generate_all_v1_partitions": ".v1_partitions",
    "generate_dev_v1": ".v1_partitions",
    "generate_instance_v1": ".v1_partitions",
    "generate_stress_family_v1": ".v1_partitions",
    "verify_v1_tree_blackbox": ".v1_cli",
}


def __getattr__(name: str) -> Any:
    if name in _LAZY_EXPORTS:
        mod = importlib.import_module(_LAZY_EXPORTS[name], __name__)
        return getattr(mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "ALGORITHM_DOMAIN",
    "DEFAULT_SUBSTREAMS",
    "DING_27_CONFIGS",
    "GENERATOR_SPEC_SCHEMA_ID",
    "INSTANCE_DOMAIN",
    "PRNG_ALGORITHM",
    "GeneratedInstance",
    "GeneratorSpec",
    "InstanceConfig",
    "SHA256CounterRNG",
    "build_draft_catalog",
    "build_substreams",
    "canonical_digest",
    "canonical_jcs",
    "compare_tt_triangle_modes",
    "compute_structural_lower_bounds",
    "count_triangle_violations",
    "derive_algorithm_seed",
    "derive_substream_seed",
    "diagnose_batch",
    "diagnose_instance",
    "ding_replica_v0",
    "floyd_warshall_closure",
    "generate_batch",
    "generate_instance",
    "inspect_pdf_page",
    "inspect_transport_matrix",
    "is_solo_balanceable",
    "job_isomorphism_hash",
    "make_ding_m0_rules",
    "map_vector_bars_to_minutes",
    "structural_multiset_hash",
    "validate_spec",
    "validate_spec_dict",
    "write_batch_with_catalog",
]
