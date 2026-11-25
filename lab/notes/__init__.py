"""Referee notes -> sapper fact graph (idempotent). See docs/reports/WP10.md."""
from .adapter import load_sapper, note_key, publish_notes

__all__ = ["load_sapper", "note_key", "publish_notes"]
