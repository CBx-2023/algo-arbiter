"""Comprehensive unit & black-box verification tests for WP12 BGA solver.

Uses spec/schema-v3/ding_m0_ref.py strictly as a black-box public dev evaluator
(`load_validators`, `register`, `judge`) to verify generated schedule@3 outputs.
"""

from __future__ import annotations

import json
import random
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from solvers.bga import (
    BGAConfig,
    BGASolver,
    FlexibleDecoder,
    Problem,
    jcs_bytes,
    jcs_digest,
    needed_virtual_units,
    solve_instance,
)
from solvers.bga.bga import (
    _bb_optimal_batching,
    _crossover_msx,
    _crossover_pox,
    _crossover_spx,
    _crossover_tpx,
    _mutate,
)
from solvers.bga.cli import run_cli

REPO_ROOT = Path(__file__).resolve().parents[3]
SPEC_DIR = REPO_ROOT / "spec" / "schema-v3"
CASES_DIR = SPEC_DIR / "examples" / "cases"

# Import ding_m0_ref strictly as a black-box public dev evaluator for tests.
if str(SPEC_DIR) not in sys.path:
    sys.path.insert(0, str(SPEC_DIR))
import ding_m0_ref as _ref  # noqa: E402

_VALIDATORS = _ref.load_validators(SPEC_DIR / "schemas")


def _judge_schedule(
    instance: dict[str, Any],
    rules: dict[str, Any],
    schedule: dict[str, Any],
) -> dict[str, Any]:
    raw = jcs_bytes(schedule)
    return _ref.judge(instance, rules, raw, _VALIDATORS)


def _make_rules(
    *,
    rule_id: str = "test-rules",
    transport_time: str = "per_trip",
    virtual_unload: str = "none",
) -> dict[str, Any]:
    return {
        "schema": "fsp-bpm-lb-t/rules@3",
        "id": rule_id,
        "profile": "ding-m0",
        "transport_time": transport_time,
        "co_loading": False,
        "empty_travel": "ignored",
        "buffer": {
            "occupancy_unit": "lot",
            "in_transit_occupies": False,
            "initial": "all_real_lots_at_buffer_t0",
        },
        "discrete": {"reservation": "inbound_start_to_outbound_end"},
        "route": {
            "transport_required": "iff_lot_not_at_op_machine",
            "self_transport": "forbidden",
        },
        "unblock": {
            "to": "buffer",
            "max_per_op": 1,
            "after_last_op": "allowed",
            "when_next_op_at_buffer": "forbidden",
        },
        "zero_duration": "buffer_ops_only",
        "process": {"start": "at_or_after_arrival", "duration": "exact_p"},
        "completion": "last_route_op_end",
        "objective": {
            "name": "makespan",
            "scope": "real_jobs",
            "unit": "tick",
            "direction": "min",
        },
        "batch": {
            "duration": "max_member_p",
            "release": "after_all_members_leave",
            "capacity_applies_to": "loaded_qty",
            "balance_predicate": "ding2024_layout",
            "virtual": {
                "qty": 1,
                "supply_location": "buffer",
                "occupies_buffer": False,
                "reuse": False,
                "unload": virtual_unload,
                "missing_unload_release": "never",
            },
        },
    }


def _load_case(name: str) -> tuple[dict[str, Any], dict[str, Any]]:
    case_dir = CASES_DIR / name
    inst = json.loads((case_dir / "instance.json").read_text(encoding="utf-8"))
    rules = json.loads((case_dir / "rules.json").read_text(encoding="utf-8"))
    return inst, rules


class TestJCSDigest(unittest.TestCase):
    def test_canon_vectors_accepted(self) -> None:
        vec_list = json.loads((SPEC_DIR / "examples" / "canon-vectors.json").read_text("utf-8"))
        checked = 0
        for vec in vec_list:
            if not vec.get("accept"):
                continue
            raw = bytes.fromhex(vec["input_hex"])
            obj = json.loads(raw.decode("utf-8"))
            self.assertEqual(
                jcs_bytes(obj).decode("utf-8"),
                vec["jcs"],
                f"JCS string mismatch on vector {vec['name']}",
            )
            self.assertEqual(
                jcs_digest(obj),
                "sha256:" + vec["jcs_sha256"],
                f"Digest mismatch on vector {vec['name']}",
            )
            checked += 1
        self.assertEqual(checked, 6)


class TestBalancePredicate(unittest.TestCase):
    def test_cross_and_circle_boundaries(self) -> None:
        # Cross layout: even ok, odd needs +1 if <= cap.
        self.assertEqual(needed_virtual_units(2, 12, "cross"), 0)
        self.assertEqual(needed_virtual_units(3, 12, "cross"), 1)
        self.assertEqual(needed_virtual_units(12, 12, "cross"), 0)
        self.assertIsNone(needed_virtual_units(3, 3, "cross"))
        self.assertEqual(needed_virtual_units(3, 5, "cross"), 1)
        self.assertIsNone(needed_virtual_units(5, 5, "cross"))

        # Circle layout: not in {1, c-1}.
        self.assertEqual(needed_virtual_units(1, 4, "circle"), 1)  # 1+1=2 ok
        self.assertEqual(needed_virtual_units(2, 4, "circle"), 0)
        self.assertEqual(needed_virtual_units(3, 4, "circle"), 1)  # 3+1=4 ok
        self.assertEqual(needed_virtual_units(4, 4, "circle"), 0)
        self.assertIsNone(needed_virtual_units(1, 3, "circle"))  # 1 and 2 both bad
        self.assertEqual(needed_virtual_units(2, 3, "circle"), 1)  # 2+1=3 ok
        self.assertEqual(needed_virtual_units(3, 3, "circle"), 0)
        self.assertEqual(needed_virtual_units(5, 12, "circle"), 0)
        self.assertEqual(needed_virtual_units(11, 12, "circle"), 1)


class TestDecoderEdgeCases(unittest.TestCase):
    def _assert_valid(
        self,
        instance: dict[str, Any],
        rules: dict[str, Any],
        chrom: list[int],
        expected_max_obj: int | None = None,
    ) -> dict[str, Any]:
        reg_errs = _ref.register(instance, rules, _VALIDATORS)
        self.assertEqual(reg_errs, [], f"Test instance failed register(): {reg_errs}")
        problem = Problem.from_dicts(instance, rules)
        dec = FlexibleDecoder(problem)
        ms = dec.decode_makespan(chrom)
        sched = dec.decode_schedule(chrom)
        self.assertIsNotNone(ms)
        self.assertIsNotNone(sched)
        assert sched is not None and ms is not None
        self.assertEqual(ms, sched["claimed_objective"])
        verdict = _judge_schedule(instance, rules, sched)
        self.assertEqual(verdict["status"], "valid", f"Verdict failed: {verdict}")
        self.assertTrue(verdict["objective_matches_claim"])
        self.assertEqual(verdict["objective"], ms)
        if expected_max_obj is not None:
            self.assertLessEqual(ms, expected_max_obj)
        return sched

    def test_appendix_a_both_rules(self) -> None:
        inst_u, rules_u = _load_case("appendix-a-units")
        self._assert_valid(inst_u, rules_u, [0] * 41, expected_max_obj=760)

        inst_t, rules_t = _load_case("appendix-a-trip")
        self._assert_valid(inst_t, rules_t, [0] * 41, expected_max_obj=732)

    def test_terminal_unblock_discrete_and_batch(self) -> None:
        inst, rules = _load_case("terminal-unblock-needed")
        self._assert_valid(inst, rules, [0, 1], expected_max_obj=7)
        self._assert_valid(inst, rules, [1, 0], expected_max_obj=7)

        inst_b, rules_b = _load_case("r8-terminal-unblock-batch")
        self._assert_valid(inst_b, rules_b, [0, 1], expected_max_obj=23)

        inst_3, rules_3 = _load_case("r8-triple-holder")
        self._assert_valid(inst_3, rules_3, [0, 1, 2], expected_max_obj=10)

    def test_buffer_ops_and_consecutive_same_machine(self) -> None:
        inst, rules = _load_case("no-transport-needed")
        sched = self._assert_valid(inst, rules, [0, 0, 0], expected_max_obj=6)
        self.assertEqual(len(sched["transports"]), 1)

        inst_s, rules_s = _load_case("r7-same-tick-unblock-return")
        self._assert_valid(inst_s, rules_s, [0, 0], expected_max_obj=5)

    def test_clear_machine_when_next_op_at_buffer(self) -> None:
        # J1: [M1(4), M0(0)], J2: [M1(2)]. Chromosome [0, 1, 0] forces clearing J1
        # off M1 when J1's next op is at M0 (must emit route to M0, NOT unblock!).
        inst, rules = _load_case("r7-touching-real-reservations")
        for chrom in ([0, 0, 1], [0, 1, 0], [1, 0, 0]):
            sched = self._assert_valid(inst, rules, chrom)
            for tr in sched["transports"]:
                if tr["purpose"] == "unblock":
                    self.assertNotEqual(tr["after_op"], "J1.1")

    def test_batch_release_and_consecutive_same_batch_machine(self) -> None:
        inst_nb, rules_nb = _load_case("r8-batch-no-inbound")
        self._assert_valid(inst_nb, rules_nb, [0, 0], expected_max_obj=7)

        inst_2b, rules_2b = _load_case("same-job-twice-in-batch")
        self._assert_valid(inst_2b, rules_2b, [0, 0], expected_max_obj=13)

        inst_ub, rules_ub = _load_case("r8-unblock-between-batches")
        self._assert_valid(inst_ub, rules_ub, [0, 0, 1], expected_max_obj=23)
        self._assert_valid(inst_ub, rules_ub, [0, 1, 0], expected_max_obj=23)
        self._assert_valid(inst_ub, rules_ub, [1, 0, 0], expected_max_obj=26)

    def test_virtual_unload_none_and_trip_to_supply(self) -> None:
        inst_n, rules_n = _load_case("g11-none")
        self._assert_valid(inst_n, rules_n, [0, 0, 1], expected_max_obj=24)
        self._assert_valid(inst_n, rules_n, [0, 1, 0], expected_max_obj=24)
        self._assert_valid(inst_n, rules_n, [1, 0, 0], expected_max_obj=27)

        inst_t, rules_t = _load_case("g11-trip")
        self._assert_valid(inst_t, rules_t, [0, 0, 1], expected_max_obj=25)
        self._assert_valid(inst_t, rules_t, [0, 1, 0], expected_max_obj=26)
        # Put virtual batch LAST so final balance_out flush is exercised!
        sched_last = self._assert_valid(inst_t, rules_t, [1, 0, 0])
        self.assertTrue(
            any(tr["purpose"] == "balance_out" for tr in sched_last["transports"])
        )

    def test_circle_layout_and_dp_fallback(self) -> None:
        inst_c, rules_c = _load_case("circle-boundary")
        self._assert_valid(inst_c, rules_c, [0], expected_max_obj=12)

        # Synthetic circle c=3 with 3 jobs of qty=1,1,2 -> r=1 is unbalanceable,
        # so DP must partition [1, 1] (r=2 -> +1 virtual) and [2] (r=2 -> +1 virtual)
        # instead of leaving a singleton [1] at the front!
        inst_c3 = {
            "schema": "fsp-bpm-lb-t/instance@3",
            "time_unit": "0.1min",
            "machines": [
                {"id": "M0", "kind": "buffer", "capacity_lots": 3},
                {"id": "M1", "kind": "batch", "capacity": 3, "layout": "circle"},
            ],
            "robot": {"id": "R1", "home": "M0"},
            "transport": {"order": ["M0", "M1"], "matrix": [[0, 2], [2, 0]]},
            "jobs": [
                {"id": "J1", "qty": 1, "route": [{"id": "J1.1", "machine": "M1", "p": 5}]},
                {"id": "J2", "qty": 1, "route": [{"id": "J2.1", "machine": "M1", "p": 6}]},
                {"id": "J3", "qty": 2, "route": [{"id": "J3.1", "machine": "M1", "p": 7}]},
            ],
        }
        for tt in ("per_trip", "per_unit_at_batch"):
            for vu in ("none", "trip_to_supply"):
                rules = _make_rules(transport_time=tt, virtual_unload=vu)
                self._assert_valid(inst_c3, rules, [0, 1, 2])
                self._assert_valid(inst_c3, rules, [2, 0, 1])

    def test_unbalanceable_returns_none(self) -> None:
        inst, rules = _load_case("unbalanceable")
        problem = Problem.from_dicts(inst, rules)
        dec = FlexibleDecoder(problem)
        self.assertIsNone(dec.decode_makespan([0]))
        self.assertIsNone(dec.decode_schedule([0]))

    def test_global_id_namespace_collision_safety(self) -> None:
        # Instance intentionally names machines/jobs/ops T1, B1, V1, T2, B2, V2!
        inst = {
            "schema": "fsp-bpm-lb-t/instance@3",
            "time_unit": "0.1min",
            "machines": [
                {"id": "T1", "kind": "buffer", "capacity_lots": 2},
                {"id": "B1", "kind": "batch", "capacity": 4, "layout": "cross"},
            ],
            "robot": {"id": "V1", "home": "T1"},
            "transport": {"order": ["T1", "B1"], "matrix": [[0, 1], [1, 0]]},
            "jobs": [
                {"id": "T2", "qty": 1, "route": [{"id": "V2", "machine": "B1", "p": 5}]},
                {"id": "B2", "qty": 2, "route": [{"id": "T3", "machine": "B1", "p": 5}]},
            ],
        }
        rules = _make_rules(transport_time="per_unit_at_batch", virtual_unload="trip_to_supply")
        self._assert_valid(inst, rules, [0, 1])

    def test_multi_batch_machine_deadlock_recovery(self) -> None:
        # J1: M1 -> M2; J2: M2 -> M1 (both batch machines c=4 cross).
        # Chromosome [0, 1, 1, 0] puts J1.1, J2.1, J2.2(M1), J1.2(M2):
        # M1 batch = {J1.1, J2.2}, M2 batch = {J2.1, J1.2} -> cross-machine deadlock!
        # Decoder must split the stalled batch and still emit a strictly valid schedule!
        inst = {
            "schema": "fsp-bpm-lb-t/instance@3",
            "time_unit": "0.1min",
            "machines": [
                {"id": "M0", "kind": "buffer", "capacity_lots": 2},
                {"id": "M1", "kind": "batch", "capacity": 4, "layout": "cross"},
                {"id": "M2", "kind": "batch", "capacity": 4, "layout": "cross"},
            ],
            "robot": {"id": "R1", "home": "M0"},
            "transport": {
                "order": ["M0", "M1", "M2"],
                "matrix": [[0, 2, 3], [2, 0, 2], [3, 2, 0]],
            },
            "jobs": [
                {
                    "id": "J1",
                    "qty": 2,
                    "route": [
                        {"id": "J1.1", "machine": "M1", "p": 10},
                        {"id": "J1.2", "machine": "M2", "p": 10},
                    ],
                },
                {
                    "id": "J2",
                    "qty": 2,
                    "route": [
                        {"id": "J2.1", "machine": "M2", "p": 10},
                        {"id": "J2.2", "machine": "M1", "p": 10},
                    ],
                },
            ],
        }
        for vu in ("none", "trip_to_supply"):
            rules = _make_rules(transport_time="per_unit_at_batch", virtual_unload=vu)
            self._assert_valid(inst, rules, [0, 1, 1, 0])

    def test_fuzz_random_instances_all_rule_combos(self) -> None:
        rng = random.Random(20261125)
        combos = [
            ("cross", "per_trip", "none"),
            ("cross", "per_unit_at_batch", "none"),
            ("cross", "per_trip", "trip_to_supply"),
            ("circle", "per_unit_at_batch", "trip_to_supply"),
        ]
        for idx, (layout, tt, vu) in enumerate(combos):
            n_jobs = 4
            n_disc = 3
            machines: list[dict[str, Any]] = [
                {"id": "M0", "kind": "buffer", "capacity_lots": n_jobs},
            ]
            for d in range(1, n_disc + 1):
                machines.append({"id": f"M{d}", "kind": "discrete"})
            machines.append({"id": "MB", "kind": "batch", "capacity": 12, "layout": layout})

            order = [m["id"] for m in machines]
            n_m = len(order)
            mat = [[0] * n_m for _ in range(n_m)]
            for i in range(n_m):
                for j in range(i + 1, n_m):
                    v = rng.randint(1, 7)
                    mat[i][j] = v
                    mat[j][i] = v

            jobs = []
            for j in range(n_jobs):
                route = []
                # Mix discrete, consecutive same-machine, buffer, and batch ops.
                seq_m = ["M1", "M2", "M0", "MB", "M2", "M2", "M3"]
                rng.shuffle(seq_m)
                for k, mid in enumerate(seq_m):
                    p = 0 if mid == "M0" else (15 if mid == "MB" else rng.randint(1, 10))
                    route.append({"id": f"J{j+1}.{k+1}", "machine": mid, "p": p})
                jobs.append({"id": f"J{j+1}", "qty": rng.randint(1, 6), "route": route})

            inst = {
                "schema": "fsp-bpm-lb-t/instance@3",
                "time_unit": "0.1min",
                "machines": machines,
                "robot": {"id": "R1", "home": "M0"},
                "transport": {"order": order, "matrix": mat},
                "jobs": jobs,
            }
            rules = _make_rules(rule_id=f"fuzz-{idx}", transport_time=tt, virtual_unload=vu)
            res = solve_instance(
                inst,
                rules,
                seed=idx + 1,
                params={"pop_size": 20, "max_iter": 15},
            )
            self.assertIsNotNone(res.best_schedule)
            assert res.best_schedule is not None
            verdict = _judge_schedule(inst, rules, res.best_schedule)
            self.assertEqual(verdict["status"], "valid", f"Fuzz combo {idx} failed: {verdict}")
            self.assertTrue(verdict["objective_matches_claim"])


class TestBGAOperatorsAndDeterminism(unittest.TestCase):
    def test_bb_optimal_batching_fig4(self) -> None:
        # Ding 2024 Fig. 4: q = [6, 4, 1, 5], c = 12, cross -> 2 batches, 0 virtuals.
        items = [(0, 0, 6, 150), (1, 0, 4, 150), (2, 0, 1, 150), (3, 0, 5, 150)]
        sols = _bb_optimal_batching(items, cap=12, layout="cross", target_count=5, max_nodes=5000)
        self.assertGreaterEqual(len(sols), 2)
        for batches in sols:
            self.assertEqual(len(batches), 2)
            for b in batches:
                s = sum(x[2] for x in b)
                self.assertLessEqual(s, 12)
                self.assertEqual(s % 2, 0)

    def test_crossover_and_mutation_legality(self) -> None:
        rng = random.Random(42)
        target = [3, 2, 4, 2]
        p1 = [0, 0, 0, 1, 1, 2, 2, 2, 2, 3, 3]
        p2 = [2, 3, 0, 1, 2, 0, 3, 2, 1, 0, 2]

        def check_legal(c: list[int]) -> None:
            counts = [c.count(j) for j in range(len(target))]
            self.assertEqual(counts, target)

        for _ in range(30):
            c1, c2 = _crossover_spx(p1, p2, target, rng)
            check_legal(c1)
            check_legal(c2)
            c1, c2 = _crossover_tpx(p1, p2, target, rng)
            check_legal(c1)
            check_legal(c2)
            c1, c2 = _crossover_pox(p1, p2, len(target), rng)
            check_legal(c1)
            check_legal(c2)
            check_legal(_mutate(p1, rng))

    def test_msx_fig5d_progression(self) -> None:
        # Fig. 5(d): P1=[0,0,1,1,2,2,3], P2=[1,2,0,1,3,0,2] -> 3 intermediate swaps.
        p1 = [0, 0, 1, 1, 2, 2, 3]
        p2 = [1, 2, 0, 1, 3, 0, 2]
        seen: list[list[int]] = []

        def fake_eval(c: list[int]) -> int:
            seen.append(list(c))
            return 100 - len(seen) * 5  # monotonically improving

        children = _crossover_msx(p1, 100, p2, fake_eval, lambda: False)
        self.assertEqual(len(seen), 3)
        self.assertEqual(seen[0], [1, 0, 0, 1, 2, 2, 3])
        self.assertEqual(seen[1], [1, 2, 0, 1, 0, 2, 3])
        self.assertEqual(seen[2], [1, 2, 0, 1, 3, 2, 0])
        self.assertEqual(len(children), 2)
        self.assertEqual(children[0], seen[2])
        self.assertEqual(children[1], seen[1])

    def test_determinism_same_seed(self) -> None:
        inst, rules = _load_case("g11-trip")
        r1 = solve_instance(inst, rules, seed=77, params={"pop_size": 20, "max_iter": 25})
        r2 = solve_instance(inst, rules, seed=77, params={"pop_size": 20, "max_iter": 25})
        self.assertEqual(r1.best_objective, r2.best_objective)
        self.assertEqual(r1.fe, r2.fe)
        self.assertEqual(r1.best_schedule, r2.best_schedule)

    def test_reset_and_local_search_modes(self) -> None:
        inst, rules = _load_case("g11-trip")
        # Force high reset_threshold so reset branch executes cleanly, and verify
        # both local_search=True and local_search=False produce valid schedules.
        for ls in (True, False):
            res = solve_instance(
                inst,
                rules,
                seed=5,
                params={
                    "pop_size": 12,
                    "max_iter": 15,
                    "reset_threshold_pct": 100,
                    "reset_count": 4,
                    "local_search": ls,
                },
            )
            self.assertEqual(res.best_objective, 25)
            assert res.best_schedule is not None
            verdict = _judge_schedule(inst, rules, res.best_schedule)
            self.assertEqual(verdict["status"], "valid")
            self.assertTrue(verdict["objective_matches_claim"])


class TestSolverIOContract(unittest.TestCase):
    def test_anytime_and_oneshot_cli_and_subprocess(self) -> None:
        inst, rules = _load_case("g11-trip")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            in_dir = root / "input"
            out_any = root / "output_any"
            out_one = root / "output_one"
            work_dir = root / "work"
            in_dir.mkdir()
            (in_dir / "instance.json").write_bytes(jcs_bytes(inst))
            (in_dir / "rules.json").write_bytes(jcs_bytes(rules))
            (in_dir / "params.json").write_text(
                json.dumps(
                    {
                        "params": {"pop_size": 20, "max_iter": 20, "lrt_pct": 80},
                        "seed": 123,
                        "run_id": "r-test-anytime",
                        "wall_seconds": 30,
                    }
                ),
                encoding="utf-8",
            )

            # Subprocess argv-only execution (`python -m solvers.bga`).
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "solvers.bga",
                    "--input-dir",
                    str(in_dir),
                    "--output-dir",
                    str(out_any),
                    "--work-dir",
                    str(work_dir),
                    "--mode",
                    "anytime",
                ],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"CLI stderr: {proc.stderr}")

            cand_dir = out_any / "candidates"
            files = sorted(cand_dir.iterdir())
            self.assertGreaterEqual(len(files), 1)
            # No leftover .tmp files.
            for p in files:
                self.assertFalse(p.name.startswith("."))
                self.assertFalse(p.name.endswith(".tmp"))
                verdict = _ref.judge(inst, rules, p.read_bytes(), _VALIDATORS)
                self.assertEqual(verdict["status"], "valid", f"Candidate {p.name}: {verdict}")
                self.assertTrue(verdict["objective_matches_claim"])

            # Verify progress.jsonl telemetry.
            lines = (out_any / "progress.jsonl").read_text("utf-8").strip().splitlines()
            events = [json.loads(ln)["event"] for ln in lines]
            self.assertEqual(events[0], "start")
            self.assertEqual(events[-1], "done")
            self.assertIn("candidate", events)

            # Oneshot mode via run_cli.
            rc = run_cli(in_dir, out_one, work_dir, mode_override="oneshot")
            self.assertEqual(rc, 0)
            sol_path = out_one / "solution.json"
            self.assertTrue(sol_path.exists())
            verdict = _ref.judge(inst, rules, sol_path.read_bytes(), _VALIDATORS)
            self.assertEqual(verdict["status"], "valid")
            self.assertTrue(verdict["objective_matches_claim"])
            self.assertEqual(verdict["objective"], 25)

    def test_infeasible_instance_cli_clean_exit(self) -> None:
        inst, rules = _load_case("unbalanceable")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            in_dir = root / "input"
            out_dir = root / "output"
            work_dir = root / "work"
            in_dir.mkdir()
            (in_dir / "instance.json").write_bytes(jcs_bytes(inst))
            (in_dir / "rules.json").write_bytes(jcs_bytes(rules))
            (in_dir / "params.json").write_text(
                json.dumps(
                    {
                        "params": {"pop_size": 10, "max_iter": 10},
                        "seed": 0,
                        "run_id": "r-test-infeas",
                        "wall_seconds": 10,
                    }
                ),
                encoding="utf-8",
            )
            rc = run_cli(in_dir, out_dir, work_dir, mode_override="anytime")
            self.assertEqual(rc, 0)
            self.assertEqual(list((out_dir / "candidates").iterdir()), [])
            done_rec = json.loads(
                (out_dir / "progress.jsonl").read_text("utf-8").strip().splitlines()[-1]
            )
            self.assertEqual(done_rec["status"], "no_feasible_found")

    def test_wall_seconds_deadline_respected(self) -> None:
        # Build a larger synthetic instance so 5000 iterations would exceed 1s.
        rng = random.Random(99)
        n_jobs = 8
        machines = [
            {"id": "M0", "kind": "buffer", "capacity_lots": n_jobs},
            {"id": "M1", "kind": "discrete"},
            {"id": "M2", "kind": "discrete"},
            {"id": "M3", "kind": "discrete"},
            {"id": "M4", "kind": "batch", "capacity": 12, "layout": "cross"},
        ]
        order = [m["id"] for m in machines]
        mat = [[0 if i == j else 3 for j in range(5)] for i in range(5)]
        jobs = []
        for j in range(n_jobs):
            route = []
            for loop in range(3):
                for mid in ("M1", "M2", "M3"):
                    route.append({"id": f"J{j+1}.{len(route)+1}", "machine": mid, "p": rng.randint(2, 10)})
                if loop == 1:
                    route.append({"id": f"J{j+1}.{len(route)+1}", "machine": "M4", "p": 150})
            jobs.append({"id": f"J{j+1}", "qty": rng.randint(1, 6), "route": route})
        inst = {
            "schema": "fsp-bpm-lb-t/instance@3",
            "time_unit": "0.1min",
            "machines": machines,
            "robot": {"id": "R1", "home": "M0"},
            "transport": {"order": order, "matrix": mat},
            "jobs": jobs,
        }
        rules = _make_rules(transport_time="per_unit_at_batch", virtual_unload="none")

        t0 = time.monotonic()
        res = solve_instance(
            inst,
            rules,
            seed=1,
            params={"pop_size": 40, "max_iter": 5000},
            wall_seconds=0.4,
        )
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.0)
        self.assertEqual(res.stop_reason, "deadline")
        self.assertIsNotNone(res.best_schedule)
        assert res.best_schedule is not None
        verdict = _judge_schedule(inst, rules, res.best_schedule)
        self.assertEqual(verdict["status"], "valid")
        self.assertTrue(verdict["objective_matches_claim"])


class TestExtendedDecoderReachability(unittest.TestCase):
    """WP12b reachability tests: faithful default vs extended (detour + virtual preload)."""

    def test_tiny_v11_all_six_faithful_vs_extended(self) -> None:
        rel_dir = REPO_ROOT / "packages" / "scheduling" / "releases" / "tiny-v1.1"
        sched_base = REPO_ROOT / "packages" / "scheduling"
        if not (rel_dir / "catalog.json").is_file():
            self.skipTest("tiny-v1.1 release not present")
        cat = json.loads((rel_dir / "catalog.json").read_text("utf-8"))
        for entry in cat["entries"]:
            name = entry["name"]
            inst = _ref.strict_loads((sched_base / entry["instance"]["path"]).read_bytes())
            rules = _ref.strict_loads((sched_base / entry["rules"]["path"]).read_bytes())
            ref = json.loads(
                (
                    sched_base
                    / "refs"
                    / entry["instance"]["sha256"][7:]
                    / entry["rules"]["sha256"][7:]
                    / "tiny-v1.1"
                    / "reference.json"
                ).read_text("utf-8")
            )
            opt = int(ref["optimal"]["objective"])

            res_f = solve_instance(inst, rules, seed=1, params={"pop_size": 40, "max_iter": 60})
            res_e = solve_instance(
                inst, rules, seed=1, params={"pop_size": 40, "max_iter": 60, "decoder": "extended"}
            )
            assert res_f.best_schedule is not None and res_f.best_objective is not None
            assert res_e.best_schedule is not None and res_e.best_objective is not None

            for tag, res in (("faithful", res_f), ("extended", res_e)):
                v = _judge_schedule(inst, rules, res.best_schedule)
                self.assertEqual(v["status"], "valid", f"{name} ({tag}) invalid: {v}")
                self.assertTrue(v["objective_matches_claim"])
                self.assertGreaterEqual(v["objective"], opt, f"{name} ({tag}) below proven OPT")

            # Extended decoder closes both odd-pair (10->9) and buffer-detour (8->7) to exact OPT.
            self.assertEqual(res_e.best_objective, opt, f"{name} extended failed to reach OPT={opt}")
            if name == "odd-pair":
                self.assertEqual(res_f.best_objective, 10)
            elif name == "buffer-detour":
                self.assertEqual(res_f.best_objective, 8)
            else:
                self.assertEqual(res_f.best_objective, opt)

    def test_appendix_a_faithful_760_vs_extended_753(self) -> None:
        inst_u, rules_u = _load_case("appendix-a-units")
        prob = Problem.from_dicts(inst_u, rules_u)
        sched_f = FlexibleDecoder(prob, mode="faithful").decode_schedule([0] * 41)
        sched_e = FlexibleDecoder(prob, mode="extended").decode_schedule([0] * 41)
        assert sched_f is not None and sched_e is not None
        vf = _judge_schedule(inst_u, rules_u, sched_f)
        ve = _judge_schedule(inst_u, rules_u, sched_e)
        self.assertEqual(vf["status"], "valid")
        self.assertEqual(vf["objective"], 760)
        self.assertEqual(ve["status"], "valid")
        self.assertEqual(ve["objective"], 753)

    def test_extended_fuzz_nonmetric_and_multi_batch_valid(self) -> None:
        rng = random.Random(20261125)
        for trial in range(12):
            n_jobs = rng.randint(2, 5)
            n_disc = rng.randint(2, 3)
            machines: list[dict[str, Any]] = [
                {"id": "M0", "kind": "buffer", "capacity_lots": n_jobs},
            ]
            for d in range(1, n_disc + 1):
                machines.append({"id": f"M{d}", "kind": "discrete"})
            layout = "cross" if trial % 2 == 0 else "circle"
            cap = 4 if layout == "cross" else 6
            bm_id = f"M{n_disc + 1}"
            machines.append({"id": bm_id, "kind": "batch", "capacity": cap, "layout": layout})
            k = len(machines)
            # Intentionally create non-metric matrices where detouring through M0 is cheaper.
            mat = [[0] * k for _ in range(k)]
            for i in range(k):
                for j in range(i + 1, k):
                    val = 1 if i == 0 else rng.choice([2, 4, 5])
                    mat[i][j] = mat[j][i] = val
            jobs = []
            for j in range(n_jobs):
                q = rng.randint(1, 3)
                disc_ids = [f"M{d}" for d in range(1, n_disc + 1)]
                rng.shuffle(disc_ids)
                b_pos = rng.randint(0, len(disc_ids))
                seq = disc_ids[:b_pos] + [bm_id] + disc_ids[b_pos:]
                route = [
                    {"id": f"J{j+1}.{idx+1}", "machine": mid, "p": rng.randint(1, 6)}
                    for idx, mid in enumerate(seq)
                ]
                jobs.append({"id": f"J{j+1}", "qty": q, "route": route})
            inst = {
                "schema": "fsp-bpm-lb-t/instance@3",
                "time_unit": "0.1min",
                "machines": machines,
                "robot": {"id": "R1", "home": "M0"},
                "transport": {"order": [m["id"] for m in machines], "matrix": mat},
                "jobs": jobs,
            }
            tt_mode = "per_trip" if trial % 2 == 0 else "per_unit_at_batch"
            vu_mode = "none" if (trial // 2) % 2 == 0 else "trip_to_supply"
            rules = _make_rules(transport_time=tt_mode, virtual_unload=vu_mode)
            self.assertEqual(_ref.register(inst, rules, _VALIDATORS), [])
            prob = Problem.from_dicts(inst, rules)
            dec_e = FlexibleDecoder(prob, mode="extended")
            base_c = [ji for ji, jb in enumerate(prob.jobs) for _ in jb.route]
            for _ in range(5):
                rng.shuffle(base_c)
                ms = dec_e.decode_makespan(base_c)
                sched = dec_e.decode_schedule(base_c)
                if ms is None:
                    self.assertIsNone(sched)
                    continue
                assert sched is not None
                self.assertEqual(ms, sched["claimed_objective"])
                v = _judge_schedule(inst, rules, sched)
                self.assertEqual(v["status"], "valid", f"trial {trial} extended invalid: {v}")
                self.assertTrue(v["objective_matches_claim"])

    def test_invalid_decoder_mode_rejected(self) -> None:
        inst, rules = _load_case("g11-none")
        prob = Problem.from_dicts(inst, rules)
        with self.assertRaises(ValueError):
            FlexibleDecoder(prob, mode="magic")
        with self.assertRaises(ValueError):
            BGAConfig.from_params({"decoder": "magic"})


if __name__ == "__main__":
    unittest.main()
