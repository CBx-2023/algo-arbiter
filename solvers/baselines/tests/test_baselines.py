"""Unit and referee-conformance tests for M1-6 baseline solvers (RKGA and LRPT)."""

from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from packages.scheduling.bounds import evaluate as evaluate_bounds
from solvers.baselines.lrpt import LRPTSolver, solve_lrpt
from solvers.baselines.model import Problem, jcs_bytes, jcs_digest
from solvers.baselines.rkga import RKGAConfig, RKGASolver, solve_rkga

REPO_ROOT = Path(__file__).resolve().parents[3]
BASELINES_DIR = Path(__file__).resolve().parents[1]
STDLIB_ONLY_MODULES = ("__init__.py", "model.py", "io_contract.py", "rkga.py", "lrpt.py")


def _load_frozen_ref() -> Any:
    ref_path = REPO_ROOT / "spec" / "schema-v3" / "ding_m0_ref.py"
    spec = importlib.util.spec_from_file_location("ding_m0_ref_m1_6_test", ref_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_rules_variants(base_rules: dict[str, Any]) -> list[dict[str, Any]]:
    variants: list[dict[str, Any]] = []
    for tt_mode in ("per_trip", "per_unit_at_batch"):
        for unload_mode in ("none", "trip_to_supply"):
            r = json.loads(json.dumps(base_rules))
            r["id"] = f"test-{tt_mode.replace('_', '-')}-{unload_mode.replace('_', '-')}"
            r["transport_time"] = tt_mode
            r["batch"]["virtual"]["unload"] = unload_mode
            variants.append(r)
    return variants


class TestBaselinesValidityAndContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ref = _load_frozen_ref()
        cls.validators = cls.ref.load_validators(REPO_ROOT / "spec" / "schema-v3" / "schemas")
        cls.d008_rules = cls.ref.strict_loads(
            (REPO_ROOT / "spec/schema-v3/examples/cases/appendix-a-units/rules.json").read_bytes()
        )
        cls.rules_variants = _make_rules_variants(cls.d008_rules)

        sched = REPO_ROOT / "packages/scheduling"
        tiny_cat = json.loads((sched / "releases/tiny-v1.1/catalog.json").read_text("utf-8"))
        cls.tiny_cases: list[tuple[str, dict[str, Any]]] = [
            (e["name"], cls.ref.strict_loads((sched / e["instance"]["path"]).read_bytes()))
            for e in tiny_cat["entries"]
        ]

        dev_dir = sched / "generator/v1/dev"
        dev_cat = json.loads((dev_dir / "catalog.json").read_text("utf-8"))
        dev_n6 = [e for e in dev_cat["entries"] if e["stratum"]["n"] == 6 and e["seed"] == 0]
        dev_n6.sort(key=lambda e: (e["stratum"]["m"], e["stratum"]["L"]))
        cls.dev_n6_cases: list[tuple[str, dict[str, Any]]] = [
            (e["stratum_key"], cls.ref.strict_loads((dev_dir / e["path"]).read_bytes()))
            for e in dev_n6
        ]

    def _assert_valid_schedule(
        self,
        inst: dict[str, Any],
        rules: dict[str, Any],
        sched: dict[str, Any] | None,
        expected_obj: int | None,
        label: str,
    ) -> int:
        self.assertIsNotNone(sched, f"{label}: expected feasible schedule")
        self.assertIsNotNone(expected_obj, f"{label}: expected integer objective")
        assert sched is not None and expected_obj is not None
        raw = jcs_bytes(sched)
        verdict = self.ref.judge(inst, rules, raw, self.validators)
        self.assertEqual(
            verdict["status"],
            "valid",
            f"{label}: referee rejected schedule: {verdict}",
        )
        self.assertTrue(
            verdict["objective_matches_claim"],
            f"{label}: objective mismatch: {verdict}",
        )
        self.assertEqual(int(verdict["objective"]), expected_obj, label)

        # Must never beat any applicable proven analytical lower bound.
        lbs = evaluate_bounds(inst, rules)
        for bname, binfo in lbs.items():
            if binfo["status"] == "ok" and binfo["ticks"] is not None:
                self.assertGreaterEqual(
                    expected_obj,
                    int(binfo["ticks"]),
                    f"{label}: objective {expected_obj} below LB {bname}={binfo['ticks']}",
                )
        return expected_obj

    def test_pure_stdlib_and_self_contained_imports(self) -> None:
        stdlib_names = set(sys.stdlib_module_names)
        for fname in STDLIB_ONLY_MODULES:
            path = BASELINES_DIR / fname
            tree = ast.parse(path.read_text("utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        self.assertIn(top, stdlib_names, f"{fname} imports non-stdlib {alias.name!r}")
                elif isinstance(node, ast.ImportFrom):
                    if node.level > 0:
                        continue  # intra-package relative import inside solvers.baselines
                    assert node.module is not None
                    top = node.module.split(".")[0]
                    self.assertIn(top, stdlib_names, f"{fname} imports non-stdlib {node.module!r}")

    def test_tiny_v1_1_all_four_rules_variants_valid_for_rkga_and_lrpt(self) -> None:
        # Proven optima under D-008 (appendix-a-units: per_unit_at_batch, unload=none)
        d008_opt = {
            "odd-pair": 10,
            "buffer-detour": 7,
            "same-machine": 7,
            "four-ops": 7,
            "circle-unload": 14,
            "batch-window": 15,
        }
        for name, inst in self.tiny_cases:
            for rules in self.rules_variants:
                r_lrpt = solve_lrpt(inst, rules)
                obj_l = self._assert_valid_schedule(
                    inst, rules, r_lrpt.schedule, r_lrpt.objective, f"LRPT/{name}/{rules['id']}"
                )
                r_rkga = solve_rkga(inst, rules, seed=42, params={"pop_size": 20, "max_iter": 40})
                obj_r = self._assert_valid_schedule(
                    inst, rules, r_rkga.best_schedule, r_rkga.best_objective, f"RKGA/{name}/{rules['id']}"
                )
                if rules["transport_time"] == "per_unit_at_batch" and rules["batch"]["virtual"]["unload"] == "none":
                    self.assertGreaterEqual(obj_l, d008_opt[name])
                    self.assertGreaterEqual(obj_r, d008_opt[name])

    def test_dev_n6_nine_strata_and_appendix_a_valid(self) -> None:
        self.assertEqual(len(self.dev_n6_cases), 9)
        for name, inst in self.dev_n6_cases:
            r_lrpt = solve_lrpt(inst, self.d008_rules)
            self._assert_valid_schedule(
                inst, self.d008_rules, r_lrpt.schedule, r_lrpt.objective, f"LRPT/{name}"
            )
            r_rkga = solve_rkga(inst, self.d008_rules, seed=7, params={"pop_size": 16, "max_iter": 15})
            self._assert_valid_schedule(
                inst, self.d008_rules, r_rkga.best_schedule, r_rkga.best_objective, f"RKGA/{name}"
            )

        # Published Appendix A (41 ops, explicit M0 ops, non-metric TT)
        app_a = self.ref.strict_loads(
            (REPO_ROOT / "spec/schema-v3/examples/cases/appendix-a-units/instance.json").read_bytes()
        )
        r_lrpt_a = solve_lrpt(app_a, self.d008_rules)
        obj_la = self._assert_valid_schedule(
            app_a, self.d008_rules, r_lrpt_a.schedule, r_lrpt_a.objective, "LRPT/appendix-a"
        )
        self.assertGreaterEqual(obj_la, 753)
        r_rkga_a = solve_rkga(app_a, self.d008_rules, seed=11, params={"pop_size": 16, "max_iter": 15})
        obj_ra = self._assert_valid_schedule(
            app_a, self.d008_rules, r_rkga_a.best_schedule, r_rkga_a.best_objective, "RKGA/appendix-a"
        )
        self.assertGreaterEqual(obj_ra, 753)

    def test_stress_dev_circle_and_staggered_valid(self) -> None:
        stress_root = REPO_ROOT / "packages/scheduling/generator/v1/stress_dev"
        for family in ("balance_capacity_conflict", "staggered_batch_arrival"):
            fdir = stress_root / family
            cat = json.loads((fdir / "catalog.json").read_text("utf-8"))
            for entry in cat["entries"][:4]:
                inst = self.ref.strict_loads((fdir / entry["path"]).read_bytes())
                r_lrpt = solve_lrpt(inst, self.d008_rules)
                self._assert_valid_schedule(
                    inst, self.d008_rules, r_lrpt.schedule, r_lrpt.objective, f"LRPT/{family}/{entry['stratum_key']}"
                )
                r_rkga = solve_rkga(inst, self.d008_rules, seed=3, params={"pop_size": 12, "max_iter": 10})
                self._assert_valid_schedule(
                    inst, self.d008_rules, r_rkga.best_schedule, r_rkga.best_objective, f"RKGA/{family}/{entry['stratum_key']}"
                )

    def test_edge_case_solo_unbalanceable_circle_c3(self) -> None:
        # circle layout with c=3: q=1 is NOT solo-balanceable (1+1=2 is balanced, 1 alone is forbidden)
        # Tests both LRPT batch deferral and RKGA DP fallback!
        inst = {
            "schema": "fsp-bpm-lb-t/instance@3",
            "time_unit": "0.1min",
            "machines": [
                {"id": "M0", "kind": "buffer", "capacity_lots": 2},
                {"id": "M1", "kind": "discrete"},
                {"id": "M2", "kind": "batch", "capacity": 3, "layout": "circle"},
            ],
            "robot": {"id": "R1", "home": "M0"},
            "transport": {
                "order": ["M0", "M1", "M2"],
                "matrix": [[0, 1, 2], [1, 0, 1], [2, 1, 0]],
            },
            "jobs": [
                {"id": "J1", "qty": 1, "route": [{"id": "O1", "machine": "M1", "p": 2}, {"id": "O2", "machine": "M2", "p": 5}]},
                {"id": "J2", "qty": 1, "route": [{"id": "O3", "machine": "M1", "p": 3}, {"id": "O4", "machine": "M2", "p": 5}]},
            ],
        }
        r_lrpt = solve_lrpt(inst, self.d008_rules)
        self._assert_valid_schedule(inst, self.d008_rules, r_lrpt.schedule, r_lrpt.objective, "LRPT/circle-c3")
        r_rkga = solve_rkga(inst, self.d008_rules, seed=5, params={"pop_size": 12, "max_iter": 20})
        self._assert_valid_schedule(inst, self.d008_rules, r_rkga.best_schedule, r_rkga.best_objective, "RKGA/circle-c3")

    def test_determinism_and_seed_invariance(self) -> None:
        _, inst = self.dev_n6_cases[0]
        # LRPT is strictly deterministic (byte-identical across runs)
        l1 = solve_lrpt(inst, self.d008_rules)
        l2 = solve_lrpt(inst, self.d008_rules)
        self.assertEqual(l1.objective, l2.objective)
        self.assertEqual(jcs_bytes(l1.schedule), jcs_bytes(l2.schedule))

        # RKGA is deterministic for identical seed
        r1 = solve_rkga(inst, self.d008_rules, seed=101, params={"pop_size": 16, "max_iter": 20})
        r2 = solve_rkga(inst, self.d008_rules, seed=101, params={"pop_size": 16, "max_iter": 20})
        self.assertEqual(r1.best_objective, r2.best_objective)
        self.assertEqual(r1.fe, r2.fe)
        self.assertEqual(jcs_bytes(r1.best_schedule), jcs_bytes(r2.best_schedule))

    def test_section12_cli_stdlib_isolated_anytime_and_oneshot(self) -> None:
        _, inst = self.dev_n6_cases[0]
        for module, params in (
            ("solvers.baselines.rkga", {"pop_size": 16, "max_iter": 20}),
            ("solvers.baselines.lrpt", {}),
        ):
            for mode in ("anytime", "oneshot"):
                with tempfile.TemporaryDirectory() as td_s:
                    td = Path(td_s)
                    in_d, out_d, work_d = td / "in", td / "out", td / "work"
                    in_d.mkdir()
                    out_d.mkdir()
                    work_d.mkdir()
                    (in_d / "instance.json").write_bytes(self.ref.jcs(inst))
                    (in_d / "rules.json").write_bytes(self.ref.jcs(self.d008_rules))
                    (in_d / "params.json").write_text(
                        json.dumps(
                            {
                                "params": params,
                                "seed": 101,
                                "run_id": f"test-{mode}",
                                "wall_seconds": 10,
                            }
                        ),
                        encoding="utf-8",
                    )
                    proc = subprocess.run(
                        [
                            sys.executable,
                            "-B",
                            "-S",
                            "-m",
                            module,
                            "--input-dir",
                            str(in_d),
                            "--output-dir",
                            str(out_d),
                            "--work-dir",
                            str(work_d),
                            "--mode",
                            mode,
                        ],
                        cwd=REPO_ROOT,
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(proc.returncode, 0, f"{module} ({mode}) stderr: {proc.stderr}")

                    prog_lines = [
                        json.loads(line)
                        for line in (out_d / "progress.jsonl").read_text("utf-8").splitlines()
                        if line.strip()
                    ]
                    self.assertEqual(prog_lines[0]["event"], "start")
                    self.assertEqual(prog_lines[-1]["event"], "done")
                    self.assertEqual(prog_lines[-1]["status"], "ok")

                    if mode == "anytime":
                        cands = sorted((out_d / "candidates").glob("*.json"))
                        self.assertGreaterEqual(len(cands), 1)
                        prev_obj: int | None = None
                        for cf in cands:
                            raw = cf.read_bytes()
                            v = self.ref.judge(inst, self.d008_rules, raw, self.validators)
                            self.assertEqual(v["status"], "valid", f"{module} {cf.name}: {v}")
                            self.assertTrue(v["objective_matches_claim"])
                            if prev_obj is not None:
                                self.assertLess(int(v["objective"]), prev_obj)
                            prev_obj = int(v["objective"])
                    else:
                        sol_path = out_d / "solution.json"
                        self.assertTrue(sol_path.exists())
                        v = self.ref.judge(inst, self.d008_rules, sol_path.read_bytes(), self.validators)
                        self.assertEqual(v["status"], "valid", f"{module} oneshot: {v}")
                        self.assertTrue(v["objective_matches_claim"])

    def test_lrpt_cli_seed_invariance_byte_identical(self) -> None:
        _, inst = self.dev_n6_cases[1]
        digests: list[str] = []
        for seed in (101, 202):
            with tempfile.TemporaryDirectory() as td_s:
                td = Path(td_s)
                in_d, out_d, work_d = td / "in", td / "out", td / "work"
                in_d.mkdir(); out_d.mkdir(); work_d.mkdir()
                (in_d / "instance.json").write_bytes(self.ref.jcs(inst))
                (in_d / "rules.json").write_bytes(self.ref.jcs(self.d008_rules))
                (in_d / "params.json").write_text(
                    json.dumps({"params": {}, "seed": seed, "run_id": f"s{seed}", "wall_seconds": 10}),
                    encoding="utf-8",
                )
                proc = subprocess.run(
                    [sys.executable, "-B", "-S", "-m", "solvers.baselines.lrpt",
                     "--input-dir", str(in_d), "--output-dir", str(out_d), "--work-dir", str(work_d)],
                    cwd=REPO_ROOT, capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                cands = sorted((out_d / "candidates").glob("*.json"))
                self.assertEqual(len(cands), 1)
                digests.append(jcs_digest(json.loads(cands[0].read_text("utf-8"))))
        self.assertEqual(digests[0], digests[1])

    def test_redaction_guard_no_personal_paths(self) -> None:
        forbidden = ("/Users/", "/home/", "C:\\Users\\", "@gmail.com")
        self_path = Path(__file__).resolve()
        for path in BASELINES_DIR.rglob("*"):
            if not path.is_file() or path.resolve() == self_path:
                continue
            if path.suffix.lower() not in (".py", ".json", ".txt", ".md"):
                continue
            text = path.read_text("utf-8")
            for tok in forbidden:
                self.assertNotIn(tok, text, f"Forbidden token {tok!r} in {path.relative_to(BASELINES_DIR)}")


if __name__ == "__main__":
    unittest.main()
