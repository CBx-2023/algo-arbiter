"""Build the appendix-derived-dev draft (M1-2): ER-1 expansions of Appendix A, registered under four rules variants.
Run from the repo root: python -B -m packages.scheduling.derived.appendix.build [--out DIR]"""
import argparse, glob, importlib.util, json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from packages.scheduling.derived.appendix.expand import instance  # noqa: E402

FAMILIES = {"single-q": [[q] for q in range(1, 7)],
            "multi-job": [[3, 3], [1, 2], [2, 5], [1, 2, 3], [3, 3, 3]]}


def ref():
    spec = importlib.util.spec_from_file_location("ding_m0_ref_app", ROOT / "spec/schema-v3/ding_m0_ref.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


def rules_variants(R):
    """Every distinct published ding-m0 rules@3 object whose layout matches Appendix A's batch machine."""
    out = {}
    for f in sorted(glob.glob(str(ROOT / "spec/schema-v3/examples/cases/*/rules.json"))):
        r = R.strict_loads(Path(f).read_bytes()); out.setdefault(R.digest(r), r)
    return out


def build(out_dir):
    R = ref(); V = R.load_validators(ROOT / "spec/schema-v3/schemas")
    base = R.strict_loads((ROOT / "spec/schema-v3/examples/cases/appendix-a-units/instance.json").read_bytes())
    rules = rules_variants(R)
    (out_dir / "instances").mkdir(parents=True, exist_ok=True)
    entries = []
    for family, groups in FAMILIES.items():
        for qs in groups:
            inst = instance(base, qs); raw = R.jcs(inst); dig = R.digest(inst)
            (out_dir / "instances" / f"{dig[7:]}.json").write_bytes(raw)
            compatible = sorted(d for d, r in rules.items() if not R.register(inst, r, V))
            entries.append({"family": family, "qty": qs, "instance_digest": dig, "operations": sum(len(j["route"]) for j in inst["jobs"]),
                            "bytes": len(raw), "path": f"instances/{dig[7:]}.json", "compatible_rules": compatible})
    catalog = {"schema": "sapper-lab/draft-catalog@0", "catalog_id": "appendix-derived-dev-draft", "expansion_rule": "ER-1 (expand.py)",
               "base": R.digest(base), "count": len(entries), "entries": entries}
    (out_dir / "catalog.json").write_text(json.dumps(catalog, indent=2, sort_keys=True) + "\n")
    return catalog


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--out", type=Path, default=HERE / "draft")
    c = build(ap.parse_args().out)
    print(json.dumps({"count": c["count"], "families": {f: len(g) for f, g in FAMILIES.items()}}, sort_keys=True))
