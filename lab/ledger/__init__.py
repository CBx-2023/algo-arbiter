"""Trusted local ledger. See docs/reports/WP1.md for the durability contract."""
from .store import IntegrityError, Ledger

__all__ = ["IntegrityError", "Ledger"]
