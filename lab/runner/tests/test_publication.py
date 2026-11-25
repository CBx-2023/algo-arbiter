"""Real filesystem notification and capture tests. No solver or Docker dependency."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from lab.runner.publication import PublicationWatch, capture, published_names


@unittest.skipUnless(sys.platform in ("darwin", "linux"), "native local filesystem observer")
class PublicationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "output"
        self.candidates = self.out / "candidates"
        self.candidates.mkdir(parents=True)
        self.watch = PublicationWatch(self.root)
        self.addCleanup(self.watch.close)

    def publish(self, content=b"result", name="candidate.json"):
        tmp = self.candidates / "staged.tmp"
        tmp.write_bytes(content)
        final = self.candidates / name
        tmp.replace(final)
        return final

    def test_quick_atomic_publication_survives_between_polls_but_direct_create_does_not(self):
        # None of these source names exist when capture or drain first examines the directory.
        (self.candidates / "created.json").write_bytes(b"direct write")
        for n in range(8):
            self.publish(name=f"c{n}.json")
        (self.out / ".staging").write_bytes(b"oneshot")
        (self.out / ".staging").replace(self.out / "solution.json")
        self.watch.drain(flush=True)
        self.assertEqual(published_names(self.root, "anytime"), [f"candidates/c{n}.json" for n in range(8)])
        self.assertEqual(published_names(self.root, "oneshot"), ["solution.json"])
        self.assertEqual(capture(self.root, "solution.json", 32), (b"oneshot", 7, 7, True))
        self.assertEqual(capture(self.root, "candidates/created.json", 32), (None, None, 0, False))

    def test_live_delivery_does_not_require_solver_exit(self):
        self.publish()
        until = time.monotonic() + 2
        while time.monotonic() < until:
            self.watch.drain()
            if published_names(self.root, "anytime"):
                break
            time.sleep(.015)
        self.assertEqual(published_names(self.root, "anytime"), ["candidates/candidate.json"])

    def test_replacement_and_aliases_fail_closed(self):
        final = self.publish()
        self.watch.drain(flush=True)
        final.unlink()
        final.write_bytes(b"new inode via direct create")
        target = self.root / "unrelated"
        target.write_bytes(b"private")
        (self.candidates / "tmp").symlink_to(target)
        (self.candidates / "tmp").rename(self.candidates / "symlink.json")
        os.link(target, self.candidates / "temp")
        (self.candidates / "temp").rename(self.candidates / "hardlink.json")
        self.watch.drain(flush=True)
        self.assertEqual(published_names(self.root, "anytime"), [])
        for f in ("candidate.json", "hardlink.json", "symlink.json"):
            self.assertEqual(capture(self.root, "candidates/"+f, 512), (None,None,0,False))

    def test_oversize_is_reported_without_loading_payload(self):
        self.publish(b"12345")
        self.watch.drain(flush=True)
        with patch("lab.runner.publication.os.read", side_effect=AssertionError("unexpected payload read")):
            self.assertEqual(capture(self.root,"candidates/candidate.json",4), (None,5,0,True))

    def test_mutation_during_read_discards_all_bytes(self):
        final = self.publish(b"x" * 140000)
        self.watch.drain(flush=True)
        original_read = os.read
        def unstable_read(fd, length):
            chunk = original_read(fd, length)
            if chunk:
                with final.open("ab") as f:
                    f.write(b"!")
            return chunk
        with patch("lab.runner.publication.os.read", side_effect=unstable_read):
            data, size, read, complete = capture(self.root, "candidates/candidate.json", 150000)
        self.assertEqual((data,size,complete), (None,None,False))
        self.assertGreater(read, 0)

    def test_private_paths_and_directory_replacement_are_rejected(self):
        file = self.publish()
        self.watch.drain(flush=True)
        renamed = self.out / "old"
        self.candidates.rename(renamed)
        self.candidates.symlink_to(renamed, target_is_directory=True)
        self.assertEqual(capture(self.root, "candidates/"+file.name, 512), (None,None,0,False))
        for rel in ("../unrelated","candidates/.eight.json","candidates/staged.tmp","candidates/../solution.json"):
            with self.subTest(rel=rel), self.assertRaises(ValueError):
                capture(self.root,rel,12)


class DarwinFenceProtocolTests(unittest.TestCase):
    """Drive the Darwin fence consumer with native callback batches and actual marker inodes."""

    def monitor(self, directory, action):
        from lab.runner.publication import _FSEvents
        import queue

        monitor = _FSEvents.__new__(_FSEvents)
        monitor.output = os.fsencode(directory) + b"/"
        monitor.inbox = queue.SimpleQueue()
        monitor.stream = object()
        def flush(_stream):
            (path,) = directory.iterdir()
            action(monitor.inbox, path.name, path.stat().st_ino)
        monitor.flush = flush
        return monitor

    def test_backlogged_fence_consumes_batches_without_one_flush_per_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            calls = []
            prior = [(f".ignored-{i}", False, i) for i in range(3000)]
            def deliver(inbox, name, inode):
                calls.append(name)
                if len(calls) == 1:
                    for offset in range(0, len(prior), 63):
                        inbox.put(prior[offset:offset+63])
                    inbox.put([(name, True, inode)])
            events = self.monitor(directory, deliver).events(flush=True)
            self.assertEqual(events[:len(prior)], prior)
            self.assertEqual(len(calls), 2)
            self.assertEqual(list(directory.iterdir()), [])

    def test_fence_retries_a_missing_rename_and_requires_its_inode(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            names = []
            def deliver(inbox, name, inode):
                if name not in names:
                    names.append(name)
                    if len(names) == 1:
                        inbox.put([(name, False, inode), (name, True, inode + 1)])
                    else:
                        inbox.put([(name, True, inode)])
            events = self.monitor(directory, deliver).events(flush=True)
            self.assertEqual(len(names), 2)
            self.assertEqual(events[-1][0], names[-1])
            self.assertEqual(list(directory.iterdir()), [])

    def test_native_history_loss_cannot_be_repaired_by_a_fresh_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            def deliver(inbox, name, inode):
                inbox.put(RuntimeError("publication stream lost event history"))
                inbox.put([(name, True, inode)])
            with self.assertRaisesRegex(RuntimeError, "lost event history"):
                self.monitor(directory, deliver).events(flush=True)
            self.assertEqual(list(directory.iterdir()), [])
