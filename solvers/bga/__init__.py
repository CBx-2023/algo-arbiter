"""WP12: Batching Genetic Algorithm (BGA) solver package for ding-m0 (v3.1.1)."""

from .bga import BGAConfig, BGAResult, BGASolver, solve_instance
from .decoder import DECODER_MODES, FlexibleDecoder
from .model import (
    IdAllocator,
    Job,
    Machine,
    Operation,
    Problem,
    Rules,
    balance_predicate,
    jcs_bytes,
    jcs_digest,
    needed_virtual_units,
)

__all__ = [
    "BGAConfig",
    "BGAResult",
    "BGASolver",
    "DECODER_MODES",
    "FlexibleDecoder",
    "IdAllocator",
    "Job",
    "Machine",
    "Operation",
    "Problem",
    "Rules",
    "balance_predicate",
    "jcs_bytes",
    "jcs_digest",
    "needed_virtual_units",
    "solve_instance",
]
