"""Small-batch reference run for the appendix-derived draft: CP-SAT bounds and BGA (faithful decoder) under the D-008
replication rules (per_unit_at_batch, the published appendix-a-units rules). Every BGA candidate is judged by the
frozen reference. Run from the repo root: python -B -m packages.scheduling.derived.appendix.reference_run SECONDS"""
import json, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from packages.scheduling.derived.appendix.build import ref  # noqa: E402


def bga(inst, rules, seed, R, V):
    with tempfile.TemporaryDirectory() as td:
        td = Path(td); i, o, w = td / "in", td / "out", td / "work"
        for d in (i, o, w): d.mkdir()
        (i / "instance.json").write_bytes(R.jcs(inst)); (i / "rules.json").write_bytes(R.jcs(rules))
        (i / "params.json").write_text(json.dumps({"params": {}, "seed": seed, "run_id": "appendix-ref", "wall_seconds": 60}))
        subprocess.run([sys.executable, "-S", "-m", "solvers.bga", "--input-dir", str(i), "--output-dir", str(o), "--work-dir", str(w)],
                       cwd=ROOT, capture_output=True, timeout=180)
        vs = [R.judge(inst, rules, c.read_bytes(), V, None) for c in sorted((o / "candidates").glob("*.json"))]
        bad = sum(1 for v in vs if v["status"] != "valid" or not v["objective_matches_claim"])
        return min((v["objective"] for v in vs if v["status"] == "valid"), default=None), len(vs), bad


def main(seconds):
    R = ref(); V = R.load_validators(ROOT / "spec/schema-v3/schemas")
    rules = R.strict_loads((ROOT / "spec/schema-v3/examples/cases/appendix-a-units/rules.json").read_bytes())
    cat = json.loads((HERE / "draft/catalog.json").read_text()); rows = []
    rp = HERE / "draft" / "_rules.json"; rp.write_bytes(R.jcs(rules))
    for e in cat["entries"]:
        inst = R.strict_loads((HERE / "draft" / e["path"]).read_bytes())
        c = json.loads(subprocess.run([sys.executable, "-B", "-m", "conformance.cpsat", str(HERE / "draft" / e["path"]), str(rp), "--seconds", str(seconds)],
                                      cwd=ROOT, capture_output=True, text=True).stdout or "{}")
        b = [bga(inst, rules, s, R, V) for s in (11, 12)]
        best = min((x[0] for x in b if x[0] is not None), default=None)
        lb = c.get("best_bound", c.get("bound"))
        rows.append({"family": e["family"], "qty": e["qty"], "ops": e["operations"], "cpsat_status": c.get("status"), "cpsat_objective": c.get("objective"),
                     "cpsat_bound": lb, "bga_best": best, "bga_candidates": sum(x[1] for x in b), "bga_invalid": sum(x[2] for x in b),
                     "bga_not_below_bound": best is None or lb is None or best >= lb})
        print(json.dumps(rows[-1]))
    rp.unlink()
    (HERE / "draft" / "reference-run.json").write_text(json.dumps({"rules": R.digest(rules), "cpsat_seconds": seconds, "rows": rows}, indent=2) + "\n")


if __name__ == "__main__":
    main(float(sys.argv[1]) if len(sys.argv) > 1 else 30)
