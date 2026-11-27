"""`lab` command line (WP10): one entry point over the dataset, Runner, Referee, notes and the M0 acceptance.

Every command that touches L0 takes --l0 (a private 0700 directory, never in git). Output is JSON on stdout;
diagnostics go to stderr; the exit code is 0 only on success.

  lab dataset verify RELEASE --lock LOCK
  lab ledger verify --l0 DIR
  lab run register INSTANCE.json RULES.json --l0 DIR          -> {"instance": digest, "rules": digest}
  lab run bundle SOLVER_DIR --l0 DIR                           -> {"bundle": digest}
  lab run submit RUNSPEC.json --l0 DIR                         -> {"errors": [...], "new": [...], "reused": [...]}
  lab run start RUN_ID --l0 DIR [--attempt N] [--backend local|docker]
  lab run recover --l0 DIR [--backend local|docker]
  lab judge RUN_ID --l0 DIR [--attempt N]                      -> judge every accepted receipt, then select
  lab notes publish --l0 DIR --graph DIR
  lab m0 accept [--out DIR] [--no-docker]       (--no-docker skips C6 and therefore never passes)
  lab doctor                                    -> checks Python, packages, the sapper submodule and Docker

Commands that only read an L0 (ledger verify, run start/recover, judge, notes publish) refuse a directory without a
ledger instead of creating one. `run start` and `run recover` require an explicit --backend: `local` runs the solver
as the host user and is for trusted development code only.
"""
import argparse, json, sys
from pathlib import Path


def _out(obj, code=0):
    print(json.dumps(obj, indent=2, sort_keys=True, ensure_ascii=False))
    return code


def _backend(name):
    if name == "docker":
        from lab.runner.docker_backend import DockerBackend
        return DockerBackend()
    return None                                        # Runner's default: LocalProcessBackend (trusted dev code only)


def _json(path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("ding_m0_ref_cli", Path(__file__).resolve().parents[2] / "spec/schema-v3/ding_m0_ref.py")
    ref = importlib.util.module_from_spec(spec); spec.loader.exec_module(ref)
    return ref.strict_loads(Path(path).read_bytes())


class CliError(RuntimeError):
    pass


def _existing_l0(l0):
    if not (Path(l0) / "ledger" / "FORMAT").is_file():
        raise CliError(f"{l0} holds no ledger (expected {Path(l0) / 'ledger' / 'FORMAT'}); nothing was created")
    return Path(l0)


def doctor():
    import importlib.util, shutil, subprocess
    root = Path(__file__).resolve().parents[2]
    checks = {"python>=3.10": sys.version_info >= (3, 10)}
    for mod in ("jsonschema", "psutil", "ortools", "highspy"):
        checks[f"python package {mod}"] = importlib.util.find_spec(mod) is not None
    checks["sapper submodule (git submodule update --init deps/sapper)"] = (root / "deps/sapper/lib/sapper.py").is_file()
    docker = shutil.which("docker")
    checks["docker engine reachable"] = bool(docker) and subprocess.run([docker, "info"], capture_output=True, timeout=30).returncode == 0
    return {"python": sys.executable, "version": sys.version.split()[0], "checks": checks, "ok": all(checks.values())}


def judge_run(l0, run_id, attempt=1):
    """Judge every accepted receipt of one attempt through the production entry points, then select. Idempotent."""
    from lab.referee import Referee
    ref = Referee(l0)
    published = {}
    for r in sorted(ref.ledger.records("receipts"), key=lambda r: r["seq"]):
        if r["run_id"] != run_id or r["attempt"] != attempt or r["status"] != "accepted":
            continue
        v = ref.judge_capture(run_id, attempt, r["capture_id"])
        st = ref.publish_verdict(v)
        if "conflict" in st:
            raise CliError(f"seq {r['seq']}: a different verdict is already published at this key ({st})")
        published[r["seq"]] = {"status": v["status"], "objective": v["objective"], "ledger": st}
    sel, st = ref.select_attempt(run_id, attempt)
    return {"run_id": run_id, "attempt": attempt, "verdicts": published,
            "selection": {"outcome": sel["outcome"], "selected_seq": sel["selected_seq"], "ledger": st}}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["mvp"]:                     # MVP study runner (docs/design/MVP.md); its own parser
        from lab.mvp.__main__ import main as mvp_main
        return mvp_main(argv[1:])
    if argv[:1] == ["images"]:                  # Docker images and seat site-packages (README "Docker 与镜像")
        from lab.images.__main__ import main as images_main
        return images_main(argv[1:])
    p = argparse.ArgumentParser(prog="lab", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    ds = sub.add_parser("dataset").add_subparsers(dest="sub", required=True)
    v = ds.add_parser("verify"); v.add_argument("release", type=Path); v.add_argument("--lock", required=True, type=Path)
    lg = sub.add_parser("ledger").add_subparsers(dest="sub", required=True)
    lg.add_parser("verify").add_argument("--l0", required=True, type=Path)
    rn = sub.add_parser("run").add_subparsers(dest="sub", required=True)
    a = rn.add_parser("register"); a.add_argument("instance", type=Path); a.add_argument("rules", type=Path); a.add_argument("--l0", required=True, type=Path)
    a = rn.add_parser("bundle"); a.add_argument("solver_dir", type=Path); a.add_argument("--l0", required=True, type=Path)
    a = rn.add_parser("submit"); a.add_argument("runspec", type=Path); a.add_argument("--l0", required=True, type=Path)
    a = rn.add_parser("start"); a.add_argument("run_id"); a.add_argument("--l0", required=True, type=Path)
    a.add_argument("--attempt", type=int, default=1); a.add_argument("--backend", choices=["local", "docker"], required=True)
    a = rn.add_parser("recover"); a.add_argument("--l0", required=True, type=Path); a.add_argument("--backend", choices=["local", "docker"], required=True)
    a = sub.add_parser("judge"); a.add_argument("run_id"); a.add_argument("--l0", required=True, type=Path); a.add_argument("--attempt", type=int, default=1)
    nt = sub.add_parser("notes").add_subparsers(dest="sub", required=True)
    a = nt.add_parser("publish"); a.add_argument("--l0", required=True, type=Path); a.add_argument("--graph", required=True, type=Path)
    m0 = sub.add_parser("m0").add_subparsers(dest="sub", required=True)
    a = m0.add_parser("accept"); a.add_argument("--out", type=Path, default=None); a.add_argument("--no-docker", action="store_true")
    sub.add_parser("doctor")
    args = p.parse_args(argv)

    try:
        if args.cmd == "dataset":
            from lab.dataset.verify import DatasetError, verify
            try:
                n, ok, bad = verify(args.release, args.lock)
            except DatasetError as exc:
                print(f"dataset verify: {exc}", file=sys.stderr); return 1
            return _out({"release": args.release.name, "instances": n, "valid_witnesses": ok, "invalid_witnesses": bad})
        if args.cmd == "doctor":
            d = doctor(); return _out(d, 0 if d["ok"] else 1)
        if args.cmd == "ledger":
            from lab.ledger import Ledger
            _existing_l0(args.l0)
            return _out({"ledger": str(args.l0 / "ledger"), "verify": Ledger(args.l0 / "ledger").verify()})
        if args.cmd == "run":
            from lab.runner import Runner
            if args.sub == "register":
                i, r = Runner(args.l0).register(_json(args.instance), _json(args.rules))
                return _out({"instance": i, "rules": r})
            if args.sub == "bundle":
                files = {str(f.relative_to(args.solver_dir)): f.read_bytes() for f in sorted(args.solver_dir.rglob("*"))
                         if f.is_file() and not f.is_symlink() and "__pycache__" not in f.parts}
                return _out({"bundle": Runner(args.l0).bundle(files), "files": sorted(files)})
            if args.sub == "submit":
                res = Runner(args.l0).submit(_json(args.runspec))
                return _out(res, 1 if res.get("errors") else 0)
            if args.sub in ("start", "recover"):
                _existing_l0(args.l0)
                if args.backend == "local":
                    print("lab run: backend=local runs the solver as the host user (trusted development code only)", file=sys.stderr)
            if args.sub == "start":
                return _out(Runner(args.l0, backend=_backend(args.backend)).run(args.run_id, args.attempt))
            if args.sub == "recover":
                return _out(Runner(args.l0, backend=_backend(args.backend)).recover())
        if args.cmd == "judge":
            _existing_l0(args.l0)
            return _out(judge_run(args.l0, args.run_id, args.attempt))
        if args.cmd == "notes":
            from lab.ledger import Ledger
            from lab.notes import publish_notes
            _existing_l0(args.l0)
            w, present = publish_notes(Ledger(args.l0 / "ledger"), args.l0, args.graph)
            return _out({"written": w, "already_present": present})
        if args.cmd == "m0":
            from lab.m0.acceptance import run_acceptance
            report = run_acceptance(out=args.out, docker=not args.no_docker)
            return _out({k: report[k] for k in ("passed", "summary", "report_dir")}, 0 if report["passed"] else 1)
    except Exception as exc:                                       # one line, no traceback, non-zero
        print(f"lab {args.cmd}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
