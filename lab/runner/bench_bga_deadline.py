"""WP8e: bounded four-way deadline experiment on WP11's public n=6 instance.

Every container executes the repository's faithful BGA. Only its benchmark driver
changes completion policy: the production Runner, rather than BGA's optional
9.5-second soft timer, stops work at D. There is no synthetic worker load.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import tempfile
import threading
import time

from lab.runner import Runner
from lab.runner.bench_deadline import distribution, measures, utc
from lab.runner.docker_backend import DockerBackend
from lab.runner.intake import SPEC_DIR, frozen
from lab.sandbox import DEFAULT_SOLVER_IMAGE, ensure_solver_image

ROOT = Path(__file__).resolve().parents[2]
GENERATOR = ROOT / "packages/scheduling/generator/sample_54"
STRATUM = "n6_m10_L5"
WALL_S = 10
TOLERANCE_MS = 150
WIDTH = 4
BUNDLE_FILES = (
    "solvers/bga/__init__.py",
    "solvers/bga/bga.py",
    "solvers/bga/model.py",
    "solvers/bga/decoder.py",
    "solvers/bga/cli.py",
)
DRIVER_PATH = Path(__file__).with_name("bench_bga_solver.py")


def dataset():
    catalog = frozen.strict_loads((GENERATOR / "catalog.json").read_bytes())
    (entry,) = [
        e for e in catalog["entries"] if e["stratum_key"] == STRATUM and e["seed"] == 0
    ]
    instance = frozen.strict_loads((GENERATOR / entry["path"]).read_bytes())
    if frozen.digest(instance) != entry["instance_digest"]:
        raise ValueError("WP11 public instance digest mismatch")
    rules = frozen.strict_loads(
        (ROOT / "packages/scheduling/rules/by-unit-v1.json").read_bytes()
    )
    return instance, rules


class StaggeredRunner(Runner):
    """Pace benchmark setup only, before deadline sealing or execution."""

    def __init__(self, l0, stagger_ms):
        super().__init__(l0, DockerBackend())
        self.gate = threading.Lock()
        self.next_slot = 0.0
        self.owner = threading.local()
        self.stagger_s = stagger_ms / 1000

    def _at(self, stage):
        if stage == "before_manifest_seal":
            self.gate.acquire()
            self.owner.holds_gate = True
            time.sleep(max(0, self.next_slot - time.monotonic()))

    def _leave_slot(self):
        if getattr(self.owner, "holds_gate", False):
            self.next_slot = time.monotonic() + self.stagger_s
            self.owner.holds_gate = False
            self.gate.release()

    def _publish(self, rows):
        result = super()._publish(rows)
        if any(stream == "manifests" for stream, _, _ in rows):
            self._leave_slot()
        return result

    def child(self, run_id):
        try:
            return self.run(run_id)
        finally:
            self._leave_slot()


def make_spec(runner, wave, seed_start, instance, rules):
    iid, rid = runner.register(instance, rules)
    files = {name: (ROOT / name).read_bytes() for name in BUNDLE_FILES}
    files["measured_bga.py"] = DRIVER_PATH.read_bytes()
    spec = frozen.strict_loads(
        (SPEC_DIR / "examples/runtime/runspec.json").read_bytes()
    )
    spec.update(
        idempotency_key=f"wp8e-bga-wave-{wave}",
        instances=[iid],
        rules=rid,
        seeds=list(range(seed_start, seed_start + WIDTH)),
        package=runner.ledger.put(b"wp8e-wp11-public-n6-real-bga"),
        artifact={
            "bundle": runner.bundle(files),
            "entry": ["python3", "-B", "/solver/measured_bga.py"],
            "resources": [],
        },
        params={"decoder": "faithful", "pop_size": 40, "max_iter": 100000},
    )
    spec["budget"].update(
        wall_seconds=WALL_S,
        total_wall_seconds=30,
        cpu_seconds=20,
        threads=1,
        mem_mib=512,
        counted_phases=["solve"],
    )
    spec["protocol"].update(
        close_tolerance_ms=TOLERANCE_MS,
        min_interval_ms=0,
        max_candidates=256,
        max_total_candidate_bytes=64 << 20,
    )
    return spec


def run_wave(wave, stagger_ms):
    instance, rules = dataset()
    validators = frozen.load_validators(SPEC_DIR / "schemas")
    with tempfile.TemporaryDirectory(prefix="wp8e-bga-") as tmp:
        root = Path(tmp)
        runner = StaggeredRunner(root, stagger_ms)
        seeds = 1000 + wave * WIDTH
        spec = make_spec(runner, wave, seeds, instance, rules)
        admission = runner.submit(spec)
        if admission["errors"] or len(admission["new"]) != WIDTH:
            raise RuntimeError(str(admission))
        ids = admission["new"]
        out = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=WIDTH) as workers:
            futures = {rid: workers.submit(runner.child, rid) for rid in ids}
            for rid, f in futures.items():
                try:
                    out[rid] = f.result()
                except Exception as ex:
                    out[rid] = {"error": f"{type(ex).__name__}: {ex}"}
                    try:
                        runner.backend.kill(root / "attempts" / rid / "1")
                    except Exception as cleanup:
                        out[rid]["cleanup_error"] = str(cleanup)

        streams = {
            stream: runner.ledger.records(stream)
            for stream in ("receipts", "manifests", "attempt-close")
        }
        rows = []
        for i, rid in enumerate(ids):

            def records(stream):
                return [
                    x
                    for x in streams[stream]
                    if x["run_id"] == rid and x["attempt"] == 1
                ]

            receipts = records("receipts")
            accepted = [x for x in receipts if x["status"] == "accepted"]
            live = [x for x in accepted if x["basis"] == "live_capture"]
            m = next(iter(records("manifests")), {})
            close = next(iter(records("attempt-close")), None)
            outcome = out[rid]
            usage = outcome.get("usage") or {}
            row = dict(
                wave=wave,
                seed=seeds + i,
                run_id=rid,
                outcome=outcome,
                close=close,
                deadline_ms=m.get("deadline_ms"),
                sealed_ms=m.get("sealed_ms"),
                instance=m.get("instance"),
                rules=m.get("rules"),
                bundle=spec["artifact"]["bundle"],
                receipts=len(receipts),
                accepted=len(accepted),
                live_accepted=len(live),
                first_live_ms=min((x["captured_at_ms"] for x in live), default=None),
                cpu_seconds=usage.get("cpu_seconds"),
            )
            if accepted:
                # Prove the final accepted object is a real feasible BGA schedule.
                rec = accepted[-1]
                raw = runner.ledger.get(rec["raw_sha256"])
                verdict = frozen.judge(instance, rules, raw, validators)
                row["witness"] = {
                    "seq": rec["seq"],
                    "digest": rec["raw_sha256"],
                    "status": verdict["status"],
                    "objective": verdict["objective"],
                    "matches": verdict["objective_matches_claim"],
                }
            # Solver telemetry is untrusted; take only the frozen copy and accompany
            # its FE/iteration figures with the independently metered cgroup CPU.
            progress = root / "attempts" / rid / "1/.docker/snapshot/progress.jsonl"
            row["solver_tail"] = None
            if progress.is_file():
                telemetry = []
                for line in progress.read_bytes().splitlines():
                    try:
                        telemetry.append(json.loads(line))
                    except ValueError:
                        pass  # freeze can interrupt the final telemetry line
                if telemetry:
                    row["solver_tail"] = telemetry[-1]
                row["solver_returned"] = any(
                    t.get("event") == "returned" for t in telemetry
                )
            row["metrics_ms"] = measures(row)
            rows.append(row)
        return rows


def analyze(rows):
    waves = {}
    for row in rows:
        waves.setdefault(row["wave"], []).append(row)
    eligible = []
    all_deadlines = []
    wave_evidence = []
    for wave, group in waves.items():
        ds = sorted(r["deadline_ms"] for r in group if r.get("deadline_ms") is not None)
        gaps = [b - a for a, b in zip(ds, ds[1:])]
        live = [r["first_live_ms"] for r in group if r.get("first_live_ms") is not None]
        overlap = ds[0] - max(live) if len(ds) == len(live) == WIDTH else None
        geometry = (
            len(gaps) == WIDTH - 1
            and min(gaps) >= 75
            and overlap is not None
            and overlap > 0
        )

        # Four *computing* solvers must really reach the deadline. An early exit
        # of a member weakens the load for the others: exclude the entire wave
        # from the target cohort, but keep it in all-attempt and all-deadline data.
        def timed_bga(row):
            c = row.get("close") or {}
            t = row.get("solver_tail") or {}
            w = row.get("witness") or {}
            return (
                c.get("kind") == "deadline"
                and (row.get("outcome") or {}).get("reason") == "timeout"
                and not row.get("solver_returned", True)
                and t.get("fe", 0) > 0
                and w.get("status") == "valid"
                and w.get("matches") is True
                and (row.get("cpu_seconds") or 0) > 0
            )

        eligible_wave = geometry and all(timed_bga(r) for r in group)
        for row in group:
            c = row.get("close") or {}
            if c.get("kind") == "deadline":
                all_deadlines.append(c["confirmed_ms"] - c["deadline_ms"])
            if eligible_wave:
                eligible.append(row)
        wave_evidence.append(
            dict(
                wave=wave,
                deadlines=ds,
                gaps_ms=gaps,
                overlap_ms=overlap,
                measured_wave=eligible_wave,
            )
        )
    delays = [r["close"]["confirmed_ms"] - r["close"]["deadline_ms"] for r in eligible]
    cpu = [r["cpu_seconds"] / WALL_S for r in eligible]
    return dict(
        attempts=len(rows),
        deadline_closes=len(all_deadlines),
        measured=len(eligible),
        all_deadlines_ms=distribution(all_deadlines),
        qualifying_F_minus_D_ms=distribution(delays),
        all_deadlines_over_150=sum(x > TOLERANCE_MS for x in all_deadlines),
        qualifying_over_150=sum(x > TOLERANCE_MS for x in delays),
        cpu_to_wall=distribution(cpu),
        min_cpu_to_wall=min(cpu, default=None),
        outcomes={
            s: sum(r["outcome"].get("state", "unknown") == s for r in rows)
            for s in sorted({r["outcome"].get("state", "unknown") for r in rows})
        },
        waves=wave_evidence,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--waves", type=int, default=8)
    parser.add_argument(
        "--extra-waves",
        type=int,
        default=3,
        help="maximum top-up waves if any fail the workload geometry",
    )
    parser.add_argument("--stagger-ms", type=int, default=300)
    parser.add_argument("--target", type=int, default=30)
    args = parser.parse_args()
    if not (
        1 <= args.waves <= 10
        and 0 <= args.extra_waves <= 4
        and 75 <= args.stagger_ms <= 1250
        and 1 <= args.target <= WIDTH * (args.waves + args.extra_waves)
    ):
        parser.error("invalid small-batch size or stagger")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x"):
        pass

    def cmd(*argv):
        return subprocess.check_output(argv, cwd=ROOT, text=True).strip()

    info = dict(
        benchmark="wp8e-real-bga@1",
        start_utc=utc(),
        git=cmd("git", "rev-parse", "HEAD"),
        dirty=cmd("git", "status", "--porcelain"),
        host=platform.platform(),
        cpu_count=os.cpu_count(),
        driver_sha256=hashlib.sha256(DRIVER_PATH.read_bytes()).hexdigest(),
        stratum=STRATUM,
        instance_seed=0,
        seed_start=1000 + WIDTH,
        solver="WP12 BGASolver with faithful decoder",
        pop_size=40,
        max_iter=100000,
        soft_timer=None,
        threads=1,
        cpu_limit_s=20,
        wall_s=WALL_S,
        total_wall_s=30,
        tolerance_ms=TOLERANCE_MS,
        concurrency=WIDTH,
        stagger_ms=args.stagger_ms,
        full_waves=args.waves,
        extra_waves=args.extra_waves,
        target=args.target,
        rows=[],
    )

    def save():
        info["summary"] = analyze(info["rows"])
        partial = args.out.with_suffix(args.out.suffix + ".partial")
        partial.write_text(json.dumps(info, indent=2, allow_nan=False) + "\n")
        partial.replace(args.out)

    save()
    ensure_solver_image(DEFAULT_SOLVER_IMAGE)
    for wave in range(1, args.waves + args.extra_waves + 1):
        if wave > args.waves and info["summary"]["measured"] >= args.target:
            break
        try:
            rows = run_wave(wave, args.stagger_ms)
        except Exception as ex:
            rows = [
                dict(
                    wave=wave,
                    seed=1000 + wave * WIDTH + n,
                    outcome={"error": f"{type(ex).__name__}: {ex}"},
                )
                for n in range(WIDTH)
            ]
        info["rows"].extend(rows)
        save()
        print(
            wave,
            [
                (
                    r["seed"],
                    r.get("cpu_seconds"),
                    r.get("metrics_ms", {}).get("F_minus_D_ms"),
                )
                for r in rows
            ],
            info["summary"]["waves"][-1],
            flush=True,
        )
    info["end_utc"] = utc()
    save()
    return int(info["summary"]["measured"] < args.target)


if __name__ == "__main__":
    raise SystemExit(main())
