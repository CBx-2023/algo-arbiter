"""One small concurrency tier of the M1-8 Docker/Runner deadline experiment."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import json
import os
from pathlib import Path
import platform
import subprocess
import tempfile
import time

from lab.daemon.dev_engine import GEN_CATALOG, GEN_DEV, _inputs
from lab.runner.bench_bga_deadline import BUNDLE_FILES, DRIVER_PATH, StaggeredRunner
from lab.runner.bench_deadline import utc
from lab.runner.intake import frozen, SPEC_DIR
from lab.sandbox import DEFAULT_SOLVER_IMAGE, ensure_solver_image

ROOT = Path(__file__).resolve().parents[4]
WALL, GAP_MS = 10, 75


def command(*args):
    return subprocess.check_output(args, text=True, cwd=ROOT).strip()


def cases():
    entries = json.loads((GEN_DEV / "catalog.json").read_bytes())["entries"]
    result = {}
    for n in (6, 10):
        item, = (e for e in entries if e["stratum_key"] == f"n{n}_m6_L2" and e["seed"] == 0)
        catalog, instance, rules = _inputs(GEN_CATALOG, item["instance_digest"])
        result[n] = catalog, json.loads(instance), json.loads(rules)
    return result


class MeasuredRunner(StaggeredRunner):
    def _at(self, stage):
        if stage == "before_manifest_seal":
            self.owner.before_pacing_ns = time.monotonic_ns()
        super()._at(stage)

    def timed_run(self, rid):
        start = time.monotonic_ns()
        try:
            out = self.child(rid)
        except Exception as exc:
            out = {"state": "error", "error": str(exc)}
            try:
                self.backend.kill(self.root / "attempts" / rid / "1")
            except Exception as cleanup:
                out["cleanup_error"] = str(cleanup)
        return dict(start_ns=start, end_ns=time.monotonic_ns(), outcome=out,
                    before_pacing_ns=getattr(self.owner, "before_pacing_ns", None))


def spec_for(runner, index, case, bundle):
    catalog, inst, rules = case
    iid, rule = runner.register(inst, rules)
    spec = json.loads((SPEC_DIR / "examples/runtime/runspec.json").read_bytes())
    spec.update(idempotency_key=f"m1-scale-{index}", instances=[iid], rules=rule,
                package=runner.ledger.put(catalog), seeds=[1001 + index], artifact={
                    "bundle": bundle, "entry": ["python3", "-B", "/solver/measured_bga.py"], "resources": []},
                params={"decoder": "faithful", "pop_size": 40, "max_iter": 100000})
    spec["budget"].update(wall_seconds=WALL, total_wall_seconds=30, cpu_seconds=20, threads=1,
                          mem_mib=512, counted_phases=["solve"])
    spec["protocol"].update(close_tolerance_ms=150, min_interval_ms=0, max_candidates=256,
                            max_total_candidate_bytes=64 << 20)
    return spec


def collect(runner, row, case, streams, validators):
    rid = row["run_id"]
    for name, target in [("attempt-plans", "plan"), ("manifests", "manifest"), ("attempt-close", "close")]:
        row[target] = next((r for r in streams[name] if r["run_id"] == rid), None)
    receipts = [r for r in streams["receipts"] if r["run_id"] == rid]
    accepted = [r for r in receipts if r["status"] == "accepted"]
    live = [r["captured_at_ms"] for r in accepted if r["basis"] == "live_capture"]
    row.update(accepted=len(accepted), first_live_ms=min(live, default=None),
               witness=None, solver_tail=None, solver_returned=False)
    detail = {"run_id": rid, "index": row["index"], "receipts": receipts}
    if accepted:
        rec = accepted[-1]
        raw = runner.ledger.get(rec["raw_sha256"])
        verdict = frozen.judge(case[1], case[2], raw, validators)
        row["witness"] = {"seq": rec["seq"], "digest": rec["raw_sha256"], "status": verdict["status"],
                          "objective": verdict["objective"], "matches": verdict["objective_matches_claim"]}
        detail["final_candidate"] = raw.decode()
    path = runner.root / "attempts" / rid / "1/.docker/snapshot/progress.jsonl"
    detail["progress"] = path.read_text() if path.is_file() else ""
    for line in detail["progress"].splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue  # Freeze can interrupt the last line; the raw text is retained.
        row["solver_tail"] = item
        if item["event"] == "returned":
            row["solver_returned"] = True
    return detail


def wave(width, number, data, files, validators):
    with tempfile.TemporaryDirectory(prefix="m1-scale-") as tmp:
        runner = MeasuredRunner(tmp, GAP_MS)
        bundle = runner.bundle(files)
        rows = []
        for index in range(number * width, (number + 1) * width):
            n = 6 if index % 2 == 0 else 10
            spec = spec_for(runner, index, data[n], bundle)
            admission = runner.submit(spec)
            if admission["errors"] or len(admission["new"]) != 1:
                raise ValueError(admission)
            rows.append(dict(index=index, seed=1001 + index, n=n, run_id=admission["new"][0],
                             instance=spec["instances"][0], rules=spec["rules"], bundle=bundle))
        start = time.monotonic_ns()
        with ThreadPoolExecutor(max_workers=width) as pool:
            jobs = [pool.submit(runner.timed_run, r["run_id"]) for r in rows]
            for row, future in zip(rows, jobs):
                row.update(future.result())
        end = time.monotonic_ns()
        streams = {s: runner.ledger.records(s) for s in ("attempt-plans","manifests","attempt-close","receipts")}
        details = [collect(runner, r, data[r["n"]], streams, validators) for r in rows]
        return {"width": width, "wave": number + 1, "start_ns": start, "end_ns": end, "rows": rows}, details


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--width", required=True, type=int, choices=(1, 2, 4))
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    width, out = args.width, args.out
    out.mkdir(parents=True, exist_ok=True)
    ensure_solver_image(DEFAULT_SOLVER_IMAGE)
    files = {name: (ROOT / name).read_bytes() for name in BUNDLE_FILES}
    files["measured_bga.py"] = DRIVER_PATH.read_bytes()
    data = cases()
    validators = frozen.load_validators(SPEC_DIR / "schemas")
    with (out / f"meta-c{width}.json").open("x") as meta:
        json.dump(dict(start_utc=utc(), git=command("git","rev-parse","HEAD"), width=width,
                       measured_runs=32, host=platform.platform(), host_cpus=os.cpu_count(),
                       docker=command("docker","info","--format","{{.NCPU}} CPUs; {{.MemTotal}} bytes; {{.ServerVersion}}"),
                       image=command("docker","image","inspect","--format","{{.Id}}",DEFAULT_SOLVER_IMAGE),
                       catalog=GEN_CATALOG, stagger_ms=GAP_MS,
                       runspec_example=spec_template(data, files, width)), meta, ensure_ascii=False, indent=2)
        meta.write("\n")
    with (out / f"raw-c{width}.jsonl").open("x") as raw, (out / f"details-c{width}.jsonl.gz").open("xb") as detail:
        for number in range(32 // width):
            record, evidence = wave(width, number, data, files, validators)
            with gzip.GzipFile(fileobj=detail, mode="wb", mtime=0) as archive:
                archive.write((json.dumps(evidence,separators=(",", ":")) + "\n").encode())
            detail.flush()
            os.fsync(detail.fileno())
            raw.write(json.dumps(record, separators=(",", ":")) + "\n")
            raw.flush()
            os.fsync(raw.fileno())
            print(width, number + 1, [(r["outcome"].get("state"), r["close"]["confirmed_ms"]-r["close"]["deadline_ms"]
                                       if r["close"] else None) for r in record["rows"]], flush=True)


def spec_template(data, files, width):
    with tempfile.TemporaryDirectory(prefix="m1-scale-input-") as tmp:
        runner = MeasuredRunner(tmp, GAP_MS)
        return spec_for(runner, 0, data[6], runner.bundle(files))


if __name__ == "__main__":
    main()
