"""Double-entry transcribed Ding et al. (2024) Tables 6, 7, and 8 (`paper_reported` data).

Strictly for DESIGN-v1.0 §6.4 external diagnostics — NEVER for generator parameter fitting.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "DATA_PATH",
    "SCHEMA_PATH",
    "USAGE_RESTRICTION",
    "compute_self_consistency_audit",
    "load_paper_tables",
    "validate_paper_tables",
]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from . import audit

        return getattr(audit, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
