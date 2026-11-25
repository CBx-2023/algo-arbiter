"""Seeded, matched dispatch for the retained D-009 pilot; solving and scoring stay in M1-6."""
from collections import defaultdict
import random
import threading
import time

from lab.runner import Runner
from lab.runner.docker_backend import DockerBackend

ORDER_SEED = 7411500
SPACING_MS = 100


def retained_schedule(l0, items, wall_seconds):
    """Keep the three solvers interleaved and randomize block and within-block order."""
    blocks = defaultdict(list)
    for item in items:
        blocks[item["case"]["instance_digest"], item["seed"]].append(item)
    rng = random.Random(ORDER_SEED)
    groups = list(blocks.values())
    rng.shuffle(groups)
    order = []
    for group in groups:
        rng.shuffle(group)
        order.extend(group)

    gate = threading.Lock()
    last_deadline = 0
    local = threading.local()

    class ScheduledRunner(Runner):
        # One Runner is shared by all slots. Account for load time, which M1-6
        # subtracts from the solver window when sealing its absolute deadline.
        def _publish(self, records):
            nonlocal last_deadline
            result = super()._publish(records)
            for stream, record, _ in records:
                if stream == "attempt-plans":
                    local.start = record["start_ms"]
                    local.origin = record["monotonic_ns"]
                elif stream == "attempt-inputs-ready":
                    local.load = record["ready_ms"] - local.start
                elif stream == "manifests":
                    last_deadline = record["deadline_ms"]
                    local.locked = False
                    gate.release()
            return result

        def _at(self, stage):
            if stage == "before_manifest_seal":
                gate.acquire()
                local.locked = True
                now_ms = local.start + (time.monotonic_ns() - local.origin) // 1_000_000
                delay = last_deadline + SPACING_MS - (now_ms + wall_seconds * 1000 - local.load)
                if delay > 0:
                    time.sleep(delay / 1000)

    runner = ScheduledRunner(l0, backend=DockerBackend())

    def execute(item):
        local.locked = False
        try:
            return item["run_id"], runner.run(item["run_id"], attempt=1)
        finally:
            if local.locked:
                gate.release()

    return order, execute
