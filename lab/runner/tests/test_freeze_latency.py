"""Causal deadline evidence: no Docker engine or statistical timing assumptions."""
from pathlib import Path
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from lab.runner.backend import BackendError
from lab.runner.core import _deadline_pair
from lab.runner.docker_backend import _Owned


class FreezeEvidenceTest(unittest.TestCase):
    def test_controller_receiving_after_F_retains_actual_Q_and_F(self):
        plan = {"monotonic_ns": 10_000_000, "start_ms": 1000}
        # D=1010, controller catches up at D+65; real Q/F are D+1 and D+16.
        p = {"pause_requested_monotonic_ns": 21_300_000, "confirmed_monotonic_ns": 36_900_000}
        self.assertEqual(_deadline_pair(plan, 1010, p, 85_000_000), (1011, 1026))
        for q, f in ((19_999_999, 36_000_000), (32_000_000, 31_000_000),
                     (32_000_000, 85_000_001), (None, 35_000_000)):
            with self.subTest(q=q, f=f), self.assertRaises(BackendError):
                _deadline_pair(plan, 1010, dict(pause_requested_monotonic_ns=q,
                                               confirmed_monotonic_ns=f), 85_000_000)

    def test_prewake_only_rearms_timer(self):
        origin, deadline = 100_000_000, 200_000_000
        ticks = [origin]
        waits, pauses = [], []
        closed = threading.Event()
        def wait(seconds):
            if closed.is_set():
                return True
            waits.append(seconds)
            ticks[0] += round(seconds * 1e9)
            return False
        def pause(source):
            pauses.append((source, ticks[0]))
            closed.set()
        with patch('time.monotonic_ns', lambda: ticks[0]):
            owned = _Owned(Path('.'), Mock(), deadline, None)
            owned.closed = closed
            with patch.object(closed, 'wait', wait), patch.object(owned, 'pause', pause):
                owned.guard()
        self.assertEqual(waits, [.088, .012])
        self.assertEqual(pauses, [('guard', deadline)])

    def test_guard_freezes_while_data_channel_is_busy_and_later_RPC_reuses_proof(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            (folder / ".docker").mkdir()
            h = Mock()
            h.pause.side_effect = lambda: SimpleNamespace(requested_mono=time.monotonic())
            h.confirm_paused.return_value = SimpleNamespace(latency_ms=1)
            owned = _Owned(folder, h, time.monotonic_ns(), None)
            with owned.lock:  # Hold the unrelated list/poll/read/usage lock.
                worker = threading.Thread(target=owned.pause, kwargs={"source": "guard"}, daemon=True)
                worker.start()
                worker.join(1)
                self.assertFalse(worker.is_alive())
            proof = owned.call("deadline_freeze", [])
            self.assertEqual(proof, owned.times)
            self.assertEqual(owned.freeze_trace["source"], "guard")
            h.pause.assert_called_once()
            h.confirm_paused.assert_called_once()
