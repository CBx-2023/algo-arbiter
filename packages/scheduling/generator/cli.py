"""CLI entrypoint to generate, verify, and diagnose the WP11 54-instance draft batch."""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from .core import generate_batch, make_ding_m0_rules, write_batch_with_catalog
from .diagnostics import compare_tt_triangle_modes, diagnose_batch
from .spec import DING_27_CONFIGS, ding_replica_v0


def _load_ding_m0_ref(repo_root: Path) -> Any:
    """Black-box dynamic import of read-only spec/schema-v3/ding_m0_ref.py."""
    ref_path = repo_root / "spec" / "schema-v3" / "ding_m0_ref.py"
    if not ref_path.exists():
        raise FileNotFoundError(f"reference judge not found at {ref_path}")
    spec = importlib.util.spec_from_file_location("ding_m0_ref_blackbox", ref_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def verify_batch_blackbox(
    out_dir: Path,
    repo_root: Path,
    *,
    seeds: Sequence[int] = (0, 1),
    namespace: str = "dev",
) -> dict[str, Any]:
    """Verify all generated instances in out_dir via black-box ding_m0_ref and byte-exact regeneration."""
    ref = _load_ding_m0_ref(repo_root)
    validators = ref.load_validators(repo_root / "spec" / "schema-v3" / "schemas")
    catalog = json.loads((out_dir / "catalog.json").read_text(encoding="utf-8"))

    # Verify generator_spec.json passes strict_loads (zero floats!)
    spec_raw = (out_dir / "generator_spec.json").read_bytes()
    ref.strict_loads(spec_raw)

    rules_variants = [
        make_ding_m0_rules(rules_id=f"ding-m0-{tt.replace('_', '-')}-{ul.replace('_', '-')}", transport_time=tt, virtual_unload=ul)
        for tt in ("per_trip", "per_unit_at_batch")
        for ul in ("none", "trip_to_supply")
    ]

    reg_checked = 0
    for entry in catalog["entries"]:
        p = out_dir / entry["path"]
        raw = p.read_bytes()
        inst = ref.strict_loads(raw)
        if ref.raw_digest(raw) != entry["instance_digest"]:
            raise AssertionError(f"raw digest mismatch for {entry['path']}")
        if ref.digest(inst) != entry["instance_digest"]:
            raise AssertionError(f"canonical JCS digest mismatch for {entry['path']}")
        if ref.byte_bound(inst) != entry["byte_bound"]:
            raise AssertionError(f"byte_bound mismatch for {entry['path']}")
        for rules in rules_variants:
            errs = ref.register(inst, rules, validators)
            if errs:
                raise AssertionError(f"register failed for {entry['path']} under {rules['id']}: {errs}")
            reg_checked += 1

    # Verify byte-exact determinism on fresh regeneration
    spec = ding_replica_v0()
    regen = generate_batch(spec, configs=DING_27_CONFIGS, seeds=seeds, namespace=namespace)
    regen_by_digest = {item.digest: item.raw_bytes for item in regen}
    if len(regen_by_digest) != len(catalog["entries"]):
        raise AssertionError("regenerated batch count mismatch")
    for entry in catalog["entries"]:
        d = entry["instance_digest"]
        disk_bytes = (out_dir / entry["path"]).read_bytes()
        if d not in regen_by_digest or regen_by_digest[d] != disk_bytes:
            raise AssertionError(f"non-deterministic regeneration for {d}")

    return {
        "instances_verified": len(catalog["entries"]),
        "rules_variants_per_instance": len(rules_variants),
        "total_register_calls_passed": reg_checked,
        "strict_loads_passed": True,
        "byte_exact_regeneration_passed": True,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate and verify WP11 sample_54 batch.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "sample_54",
        help="Output directory inside packages/scheduling/generator/.",
    )
    parser.add_argument("--seeds", type=int, nargs="+", default=[0, 1])
    parser.add_argument("--namespace", default="dev")
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parents[3]
    spec = ding_replica_v0()
    items = generate_batch(spec, configs=DING_27_CONFIGS, seeds=args.seeds, namespace=args.namespace)
    catalog = write_batch_with_catalog(
        args.out_dir,
        spec,
        items,
        catalog_id="ding-replica-v0-sample54-draft",
        namespace=args.namespace,
    )
    diag = diagnose_batch(items)
    tt_cmp = compare_tt_triangle_modes(spec, configs=DING_27_CONFIGS, seeds=args.seeds, namespace=args.namespace)

    diag_report = {
        "generator_spec_id": spec.spec_id,
        "generator_spec_digest": spec.digest(),
        "catalog_id": catalog["catalog_id"],
        "namespace": args.namespace,
        "seeds": list(args.seeds),
        "summary": {k: v for k, v in diag.items() if k != "per_instance"},
        "tt_triangle_inequality_comparison": tt_cmp,
    }
    (args.out_dir / "diagnostics.json").write_text(
        json.dumps(diag_report, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )

    verif = verify_batch_blackbox(args.out_dir, repo_root, seeds=args.seeds, namespace=args.namespace)
    print(json.dumps({"catalog_count": catalog["count"], "verification": verif}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
