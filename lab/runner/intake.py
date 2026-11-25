"""Deterministic replay of trusted capture events under the frozen M0 protocol.

The Runner supplies persisted capture events and the actual close trigger. This
fold does no I/O against the attempt, signs no verdicts, and can be replayed
after a crash with the same inputs.
"""
from pathlib import Path
import runpy
from types import SimpleNamespace


SPEC_DIR = Path(__file__).resolve().parents[2] / "spec" / "schema-v3"
# Loading a file with run_path does not need to install spec/ as a Python
# package or write bytecode into the frozen source tree.
frozen = SimpleNamespace(**runpy.run_path(str(SPEC_DIR / "ding_m0_ref.py")))


def intake(run_id, attempt, events, protocol, close_input):
    """Return (ordered receipts, attempt-close, problems) per spec §9.

    Each problem is the frozen (code, detail) pair. The caller persists the
    receipts and close; a tolerable close does not erase capture errors.
    """
    return frozen.intake(run_id, attempt, events, protocol, close_input)
