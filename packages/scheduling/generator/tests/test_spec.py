"""Tests for GeneratorSpec v0 schema, defaults, validation, and strict JCS compatibility."""
from __future__ import annotations

import copy
import importlib.util
import unittest
from pathlib import Path

from packages.scheduling.generator.spec import (
    DING_27_CONFIGS,
    GENERATOR_SPEC_SCHEMA_ID,
    GeneratorSpec,
    ding_replica_v0,
    is_solo_balanceable,
    validate_spec,
    validate_spec_dict,
)

REPO_ROOT = Path(__file__).resolve().parents[4]


def _load_ref():
    ref_path = REPO_ROOT / "spec" / "schema-v3" / "ding_m0_ref.py"
    spec = importlib.util.spec_from_file_location("ding_m0_ref_spec_test", ref_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestGeneratorSpecV0(unittest.TestCase):
    def test_ding_replica_default_valid_and_strict_integer_jcs(self) -> None:
        spec = ding_replica_v0()
        validate_spec(spec)
        d = spec.to_dict()
        self.assertEqual(d["schema"], GENERATOR_SPEC_SCHEMA_ID)
        self.assertEqual(len(DING_27_CONFIGS), 27)

        # Must pass ding_m0_ref.strict_loads (no floats, no duplicate keys, RFC 8785 JCS compatible)
        ref = _load_ref()
        raw = spec.canonical_bytes()
        parsed = ref.strict_loads(raw)
        self.assertEqual(ref.digest(parsed), spec.digest())

        # Round-trip from_dict preserves canonical digest
        rebuilt = GeneratorSpec.from_dict(parsed)
        self.assertEqual(rebuilt.digest(), spec.digest())

    def test_all_g1_g12_and_extra4_fields_present(self) -> None:
        d = ding_replica_v0().to_dict()
        # G1
        self.assertEqual(d["topology"]["machine_count_convention"], "m_processing_plus_separate_m0")
        self.assertEqual(d["topology"]["batch_capacity"], 12)
        self.assertEqual(d["topology"]["batch_layout"], "cross")
        # G2
        self.assertEqual(d["route"]["discrete_visit_order"], "sequential_per_loop")
        self.assertEqual(d["route"]["inter_op_buffer_return"], "none")
        # G3 & G9
        self.assertEqual(d["batch_op"]["ops_per_job"], 1)
        self.assertEqual(d["batch_op"]["position_policy"], "uniform_all_slots")
        # G4
        self.assertEqual(d["processing_time"]["discrete_min_ticks"], 1)
        self.assertEqual(d["processing_time"]["discrete_max_ticks"], 70)
        self.assertEqual(d["processing_time"]["batch_ticks"], 150)
        self.assertEqual(d["processing_time"]["discrete_hierarchy"], "per_job_op")
        # G5 & G12
        self.assertTrue(d["transport"]["symmetric"])
        self.assertEqual(d["transport"]["triangle_inequality"], "none")
        self.assertEqual(d["quantity"]["min_qty"], 1)
        self.assertEqual(d["quantity"]["max_qty"], 6)
        # G6, G8, G10, G11
        self.assertEqual(d["rules_contract"]["intended_qty_transport_mode"], "enter_bpm_by_q")
        self.assertEqual(d["rules_contract"]["empty_travel"], "ignored")
        self.assertFalse(d["route"]["append_terminal_buffer_op"])
        self.assertEqual(d["rules_contract"]["virtual_unload_intermediate_batch"], "none")
        self.assertEqual(d["rules_contract"]["virtual_unload_final_batch"], "none")
        # G7
        self.assertEqual(d["skip"]["target"], "discrete_only")
        self.assertEqual(d["skip"]["rate_bps_by_L"], {"1": 0, "2": 500, "5": 1000})
        # Extra #1-#4
        self.assertEqual(d["rules_contract"]["capacity_check_target"], "post_balance_loaded_qty")
        self.assertEqual(d["topology"]["buffer_capacity_mode"], "num_jobs")
        self.assertEqual(d["rules_contract"]["buffer_occupancy_unit"], "lot")
        self.assertEqual(len(d["seed_strategy"]["substreams"]), 6)
        self.assertEqual(d["time_scale"]["time_unit"], "0.1min")
        self.assertEqual(d["time_scale"]["ticks_per_minute"], 10)

    def test_invalid_specs_rejected(self) -> None:
        base = ding_replica_v0().to_dict()

        # Unknown extra field
        bad_extra = copy.deepcopy(base)
        bad_extra["unknown_key"] = 1
        with self.assertRaises(ValueError):
            validate_spec_dict(bad_extra)

        # robot_home != buffer_id
        bad_home = copy.deepcopy(base)
        bad_home["topology"]["robot_home"] = "M1"
        with self.assertRaises(ValueError):
            validate_spec_dict(bad_home)

        # qty exceeds batch_capacity
        bad_qty = copy.deepcopy(base)
        bad_qty["topology"]["batch_capacity"] = 4
        with self.assertRaises(ValueError):
            validate_spec_dict(bad_qty)

        # Same instance & algorithm domain
        bad_domain = copy.deepcopy(base)
        bad_domain["seed_strategy"]["algorithm_domain"] = bad_domain["seed_strategy"]["instance_domain"]
        with self.assertRaises(ValueError):
            validate_spec_dict(bad_domain)

        # Invalid triangle inequality mode
        bad_tt = copy.deepcopy(base)
        bad_tt["transport"]["triangle_inequality"] = "magic"
        with self.assertRaises(ValueError):
            validate_spec_dict(bad_tt)

    def test_solo_balanceable_helper(self) -> None:
        # Cross c=12: 1..12 all solo balanceable (odd q gets +1 virtual <= 12)
        for q in range(1, 13):
            self.assertTrue(is_solo_balanceable("cross", 12, q))
        # Cross c=5 (odd capacity): q=5 cannot add +1 virtual -> NOT solo balanceable
        self.assertFalse(is_solo_balanceable("cross", 5, 5))
        # Circle c=6: q=1 -> 1+1=2 OK; q=5 (c-1) -> 5+1=6 OK; q=6 OK
        for q in range(1, 7):
            self.assertTrue(is_solo_balanceable("circle", 6, q))


if __name__ == "__main__":
    unittest.main()
