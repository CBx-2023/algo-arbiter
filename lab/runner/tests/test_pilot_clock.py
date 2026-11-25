"""Pinned deadlines and failure diagnostics across the provisioning boundary."""

from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sys
import time
import unittest

from lab.runner import Runner
from lab.runner.backend import BackendError, LocalProcessBackend
from lab.runner.intake import SPEC_DIR


def submit(r, *, wall=1, total=3, mode="exit", tolerance=150):
    sample = SPEC_DIR / "examples"
    load = lambda f: json.loads(f.read_bytes())
    i, rules = r.register(
        load(sample / "cases/g11-none/instance.json"),
        load(sample / "cases/g11-none/rules.json"),
    )
    s = load(sample / "runtime/runspec.json")
    s.update(
        instances=[i],
        rules=rules,
        seeds=[1],
        params={"mode": mode},
        package=r.ledger.put(b"clock-test"),
    )
    s["artifact"] = dict(
        entry=[sys.executable, "solver.py"],
        resources=[],
        bundle=r.bundle({"solver.py": b"import time; time.sleep(3)"}),
    )
    s["budget"].update(
        wall_seconds=wall, total_wall_seconds=total, counted_phases=["load", "solve"]
    )
    s["protocol"].update(close_tolerance_ms=tolerance)
    return r.submit(s)["new"][0]


class Prepared:
    """No OS workloads: explicit lifecycle witnesses, using the host's monotonic clock."""

    def __init__(self):
        self.prepared = 0
        self.released = 0
        self.killed = 0

    def prepare(self, folder, preflight, cap_ns):
        self.prepared += 1
        assert not (folder / "manifest.json").exists()
        assert "deadline_ms" not in preflight and cap_ns > time.monotonic_ns()
        assert (folder / "input/instance.json").is_file()
        time.sleep(0.13)

    def launch(self, folder, argv, env):
        m = json.loads((folder / "manifest.json").read_bytes())
        assert m["deadline_ms"] == int(env["LAB_DEADLINE_MS"])
        self.released += 1

    def poll(self, folder):
        return 0

    def usage(self, folder):
        return {"wall_seconds": 0.01, "cpu_seconds": 0.001}

    def confirm_paused(self, folder):
        return True

    def snapshot(self, folder, mode):
        return []

    def snapshot_rejections(self, folder):
        return []

    def snapshot_diagnostics(self, folder):
        return []

    def kill(self, folder):
        self.killed += 1

    def activated(self, folder):
        return bool(self.released)


class PilotClockTests(unittest.TestCase):
    def test_docker_style_provisioning_preserves_two_distinct_budgets(self):
        with TemporaryDirectory() as t:
            b = Prepared()
            r = Runner(t, b)
            run = submit(r)
            out = r.run(run)
            (m,) = r.ledger.records("manifests")
            (plan,) = r.ledger.records("attempt-plans")
            (ready,) = r.ledger.records("attempt-inputs-ready")
            self.assertGreaterEqual(m["sealed_ms"] - ready["ready_ms"], 120)
            self.assertEqual(
                m["deadline_ms"],
                min(
                    plan["total_deadline_ms"],
                    m["sealed_ms"] + 1000 - (ready["ready_ms"] - plan["start_ms"]),
                ),
            )
            self.assertEqual(out["state"], "completed")
            self.assertEqual((b.prepared, b.released, b.killed), (1, 1, 1))

    def test_total_cap_still_includes_cold_setup(self):
        with TemporaryDirectory() as t:
            r = Runner(t, Prepared())
            rid = submit(r, wall=2, total=2)
            r.run(rid)
            (plan,) = r.ledger.records("attempt-plans")
            (m,) = r.ledger.records("manifests")
            self.assertEqual(plan["total_deadline_ms"], m["deadline_ms"])

    def test_reconnect_before_seal_keeps_initial_plan_and_charged_load(self):
        class LostController(BaseException):
            pass

        class Interrupted(Runner):
            def _at(self, stage):
                if stage == "before_manifest_seal":
                    raise LostController()

        with TemporaryDirectory() as t:
            b = Prepared()
            old = Interrupted(t, b)
            rid = submit(old)
            with self.assertRaises(LostController):
                old.run(rid)
            self.assertEqual(old.ledger.records("manifests"), [])
            self.assertEqual(b.released, 0)
            original = old.ledger.records("attempt-plans")
            new = Runner(t, b)
            (out,) = new.recover()
            self.assertEqual(out["state"], "completed")
            self.assertEqual(new.ledger.records("attempt-plans"), original)
            self.assertEqual(len(new.ledger.records("attempt-inputs-ready")), 1)
            self.assertEqual(b.released, 1)

    def test_out_of_tolerance_outcome_contains_independent_numeric_fields(self):
        class Delayed(LocalProcessBackend):
            # Deliberately slow host confirmation, with no native-time extension.
            def confirm_paused(self, folder):
                time.sleep(0.04)
                return super().confirm_paused(folder)

            def usage(self, folder):
                reading = super().usage(folder)
                reading.pop("confirmed_monotonic_ns", None)
                return reading

        with TemporaryDirectory() as t:
            r = Runner(Path(t), Delayed())
            rid = submit(r, tolerance=1)
            out = r.run(rid)
            (cl,) = r.ledger.records("attempt-close")
            self.assertEqual(out["state"], "infra_failure")
            detail = out["detail"]
            self.assertEqual(detail["close_kind"], "deadline")
            self.assertEqual(
                detail["f_minus_d_ms"], cl["confirmed_ms"] - cl["deadline_ms"]
            )
            self.assertEqual(detail["tolerance_ms"], 1)
            self.assertGreater(detail["f_minus_d_ms"], detail["tolerance_ms"])
            self.assertEqual(out, r.ledger.records("run-outcomes")[0])
