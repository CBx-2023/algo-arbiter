"""M1-6 Baseline Solvers for FSP-BPM&LB&T (ding-m0, schema v3.1.1).

Pure Python 3 standard library implementations obeying spec/d2v3-schema.md §12:
- Baseline A (`solvers.baselines.rkga`): Biased Random-Key Genetic Algorithm (RKGA / BRKGA),
  a general-purpose metaheuristic explicitly distinct from Ding et al. (2024) §5.3.4 comparators.
- Baseline B (`solvers.baselines.lrpt`): Deterministic Longest Remaining Processing Time (LRPT)
  earliest-available-robot list scheduler with greedy online batching.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "LRPTSolver",
    "Problem",
    "RKGAConfig",
    "RKGASolver",
    "solve_lrpt",
    "solve_rkga",
]


def __getattr__(name: str) -> Any:
    if name == "Problem":
        from .model import Problem

        return Problem
    if name in ("RKGAConfig", "RKGASolver", "solve_rkga"):
        from . import rkga

        return getattr(rkga, name)
    if name in ("LRPTSolver", "solve_lrpt"):
        from . import lrpt

        return getattr(lrpt, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
