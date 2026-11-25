"""In-memory pixel segmentation digitization of Ding et al. (2024) Fig. 8.

Produces strictly numerical bar intervals and principled uncertainty bounds
for structural verification only (never for parameter fitting, and never
writing paper-derived images to disk).

Submodule symbols are exported lazily via `__getattr__` so running
`python -m packages.scheduling.derived.fig8.digitize` emits no `runpy` warnings.
"""
from __future__ import annotations

import importlib
from typing import Any

_LAZY_EXPORTS = {
    "METHOD_NAME": ".digitize",
    "METHOD_VERSION": ".digitize",
    "SCHEMA_ID": ".digitize",
    "USAGE_RESTRICTION": ".digitize",
    "digitize_image_array": ".digitize",
    "digitize_pdf": ".digitize",
    "validate_against_schema": ".digitize",
}


def __getattr__(name: str) -> Any:
    if name in _LAZY_EXPORTS:
        mod = importlib.import_module(_LAZY_EXPORTS[name], __name__)
        return getattr(mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "METHOD_NAME",
    "METHOD_VERSION",
    "SCHEMA_ID",
    "USAGE_RESTRICTION",
    "digitize_image_array",
    "digitize_pdf",
    "validate_against_schema",
]
