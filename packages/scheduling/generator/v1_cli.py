"""Reproducible CLI to generate and black-box verify M1-1 GeneratorSpec v1 partitions."""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from typing import Any, Sequence

from .cli import _load_ding_m0_ref
from .core import make_ding_m0_rules
from .spec_v1 import (
    GeneratorSpecV1,
    ding_replica_v1,
    stress_balance_capacity_conflict_v1,
    stress_staggered_batch_arrival_v1,
    validate_spec_v1_dict,
)
from .v1_partitions import generate_all_v1_partitions


def verify_v1_tree_blackbox(
    v1_root: Path,
    repo_root: Path,
    *,
    smoke: bool = False,
) -> dict[str, Any]:
    """Black-box verify `v1/` via `ding_m0_ref`, schema validation, holdout invariant, and byte-exact regen."""
    v1_root = Path(v1_root)
    ref = _load_ding_m0_ref(repo_root)
    validators = ref.load_validators(repo_root / "spec" / "schema-v3" / "schemas")

    rules_variants = [
        make_ding_m0_rules(
            rules_id=f"ding-m0-{tt.replace('_', '-')}-{ul.replace('_', '-')}",
            transport_time=tt,
            virtual_unload=ul,
        )
        for tt in ("per_trip", "per_unit_at_batch")
        for ul in ("none", "trip_to_supply")
    ]

    partition_dirs = [
        ("dev", v1_root / "dev", ding_replica_v1()),
        (
            "stress_dev/balance_capacity_conflict",
            v1_root / "stress_dev" / "balance_capacity_conflict",
            stress_balance_capacity_conflict_v1(),
        ),
        (
            "stress_dev/staggered_batch_arrival",
            v1_root / "stress_dev" / "staggered_batch_arrival",
            stress_staggered_batch_arrival_v1(),
        ),
    ]

    total_instances = 0
    total_register_calls = 0
    per_partition_counts: dict[str, int] = {}

    for label, pdir, expected_spec in partition_dirs:
        spec_raw = (pdir / "generator_spec.json").read_bytes()
        spec_obj = ref.strict_loads(spec_raw)
        validate_spec_v1_dict(spec_obj)
        rebuilt = GeneratorSpecV1.from_dict(spec_obj)
        if rebuilt.digest() != expected_spec.digest():
            raise AssertionError(f"{label}: generator_spec digest mismatch")
        if ref.digest(spec_obj) != expected_spec.digest():
            raise AssertionError(f"{label}: ref.digest(spec) mismatch")

        cat_raw = (pdir / "catalog.json").read_bytes()
        catalog = ref.strict_loads(cat_raw)
        if catalog["generator_spec_digest"] != expected_spec.digest():
            raise AssertionError(f"{label}: catalog generator_spec_digest mismatch")
        if catalog["count"] != catalog["unique_digests"]:
            raise AssertionError(f"{label}: duplicate digests inside partition")

        for entry in catalog["entries"]:
            inst_path = pdir / entry["path"]
            raw = inst_path.read_bytes()
            inst = ref.strict_loads(raw)
            if ref.raw_digest(raw) != entry["instance_digest"]:
                raise AssertionError(f"{label}: raw digest mismatch on {entry['path']}")
            if ref.digest(inst) != entry["instance_digest"]:
                raise AssertionError(f"{label}: canonical JCS digest mismatch on {entry['path']}")
            if ref.byte_bound(inst) != entry["byte_bound"]:
                raise AssertionError(f"{label}: byte_bound mismatch on {entry['path']}")
            for rules in rules_variants:
                errs = ref.register(inst, rules, validators)
                if errs:
                    raise AssertionError(
                        f"{label}: register failed on {entry['path']} under {rules['id']}: {errs}"
                    )
                total_register_calls += 1
            total_instances += 1
        per_partition_counts[label] = len(catalog["entries"])

    # Verify stress_dev/index.json passes strict_loads and reports zero cross-partition overlap
    stress_index = ref.strict_loads((v1_root / "stress_dev" / "index.json").read_bytes())
    iso = stress_index["cross_partition_isolation"]
    if not iso["zero_exact_duplicates"] or not iso["zero_job_isomorphisms"]:
        raise AssertionError(f"cross-partition isolation failed: {iso}")

    # Verify holdout/ spec-only invariant (ZERO instance files!)
    holdout_dir = v1_root / "holdout"
    holdout_files = sorted(p.relative_to(holdout_dir).as_posix() for p in holdout_dir.rglob("*") if p.is_file())
    if holdout_files != ["generator_spec.json", "holdout_spec.json"]:
        raise AssertionError(f"holdout must contain ONLY generator_spec.json and holdout_spec.json, got {holdout_files}")
    holdout_spec_raw = (holdout_dir / "holdout_spec.json").read_bytes()
    holdout_spec = ref.strict_loads(holdout_spec_raw)
    holdout_gen_spec = ref.strict_loads((holdout_dir / "generator_spec.json").read_bytes())
    validate_spec_v1_dict(holdout_gen_spec)
    if holdout_spec["namespace"] != "holdout":
        raise AssertionError("holdout_spec namespace must be 'holdout'")
    if holdout_spec["instances_generated"] != 0 or holdout_spec["instances_committed"] != 0:
        raise AssertionError("holdout_spec must assert 0 instances generated/committed")
    if holdout_spec["generator_spec_digest"] != ding_replica_v1().digest():
        raise AssertionError("holdout_spec generator_spec_digest does not bind ding-replica-v1")
    if ref.digest(holdout_gen_spec) != ding_replica_v1().digest():
        raise AssertionError("holdout generator_spec.json digest mismatch")

    # Verify full byte-exact regeneration of the entire v1/ tree into a fresh temp dir
    with tempfile.TemporaryDirectory() as tmp:
        regen_root = Path(tmp) / "v1"
        generate_all_v1_partitions(regen_root, smoke=smoke)
        orig_files = sorted(p.relative_to(v1_root).as_posix() for p in v1_root.rglob("*") if p.is_file())
        regen_files = sorted(p.relative_to(regen_root).as_posix() for p in regen_root.rglob("*") if p.is_file())
        if orig_files != regen_files:
            raise AssertionError(f"regenerated file list differs: orig={len(orig_files)} vs regen={len(regen_files)}")
        for rel in orig_files:
            if (v1_root / rel).read_bytes() != (regen_root / rel).read_bytes():
                raise AssertionError(f"non-deterministic byte mismatch on regenerated file {rel}")

    return {
        "total_instances_verified": total_instances,
        "per_partition_counts": per_partition_counts,
        "rules_variants_per_instance": len(rules_variants),
        "total_register_calls_passed": total_register_calls,
        "strict_loads_passed": True,
        "holdout_spec_only_verified": True,
        "byte_exact_regeneration_passed": True,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate and black-box verify M1-1 GeneratorSpec v1 partitions."
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "v1",
        help="Output root for v1/ partitions (default: packages/scheduling/generator/v1).",
    )
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="Generate tiny smoke subset (6 dev + 4 stress + holdout spec) for fast validation.",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Skip generation and only black-box verify an existing --out-dir.",
    )
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parents[3]
    gen_summary: dict[str, Any] | None = None
    if not args.verify_only:
        gen_summary = generate_all_v1_partitions(args.out_dir, smoke=args.smoke)

    verif = verify_v1_tree_blackbox(args.out_dir, repo_root, smoke=args.smoke)
    print(json.dumps({"generation": gen_summary, "verification": verif}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
