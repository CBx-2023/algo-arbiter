"""MVP step 2-3 (docs/design/MVP.md §1, §4A): the algorithm seat edits BGA code, the auditor accepts it.

One call runs, in this order and on a fresh D3 authority:

1. trusted control container (D3 daemon + DockerBackend Runner), model gateway, and the seat
   container on an internal bridge (ops/seat/container_seat.py; real and fake differ only in
   the upstream behind the gateway);
2. the seat workspace is seeded with exactly the six BGA source files;
3. the operator registers the seats and issues one ``freeze_receipt`` card whose input is the
   generator v1 dev catalog (rules ``ding-m0-per-unit-at-batch-none``, the holdout family);
4. lab-lite-agent in ``--code`` mode reads, edits, dev.runs, freezes and calls task.done;
5. operator machine review (production Referee signatures for every assigned case on exactly
   the frozen bundle), acceptance card, and the independent auditor's deliverable.read and
   task.accept;
6. the accepted file map (from the auditor's deliverable.read) is checked against the frozen
   manifest digest and returned.

``root`` receives result.json (the return value, files base64), evidence.json (trace, meter,
isolation and key-scan proofs, event history) and seat-l0.tar (an export of the D3 L0 and dev-run
Referee ledgers). The live L0 is a Docker volume, so ownership and modes inside it are those the
daemon checked; see docs/reports/MVP-A.md.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

REPO = Path(__file__).resolve().parents[2]
BGA_FILES = ("solvers/bga/__init__.py", "solvers/bga/__main__.py", "solvers/bga/model.py",
             "solvers/bga/decoder.py", "solvers/bga/bga.py", "solvers/bga/cli.py")
ENTRY = ["python3", "-B", "-m", "solvers.bga", "--mode", "oneshot"]
MODEL = "deepseek-flash"
# One n=6 dev case for each m of the holdout pilot plan, with growing loop counts.
DEFAULT_DEV_CASES = ("n6_m3_L1/s0", "n6_m6_L2/s0", "n6_m10_L5/s0")
DEFAULT_LINUX_DEPS = Path.home() / ".sapper-lab" / "linux-deps"
OPERATOR = ["python", "-B", "-m", "ops.seat.mvp_operator"]
GATEWAY = ["python", "-B", "-m", "lab.gateway"]
MODES = {
    False: {"params": {"pop_size": 10, "max_iter": 10, "decoder": "faithful"}, "run_seconds": 20,
            "max_turns": 40, "deadline_minutes": 30, "agent_timeout": 900, "soft_seconds": 600},
    True: {"params": {"pop_size": 40, "max_iter": 100, "decoder": "faithful"}, "run_seconds": 60,
           "max_turns": 60, "deadline_minutes": 55, "agent_timeout": 1800, "soft_seconds": 540},
}
RESULT, EVIDENCE, STARTED, EXPORT = "result.json", "evidence.json", "started.json", "seat-l0.tar"


class SeatPhaseError(RuntimeError):
    pass


def sha(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def bundle_digest(files: dict[str, bytes]) -> str:
    """The CAS digest the daemon gives a lab/runner-bundle@1 manifest of these files."""
    from lab.runner.intake import frozen
    return sha(frozen.jcs({"schema": "lab/runner-bundle@1", "files": {k: sha(v) for k, v in files.items()}}))


def base_files() -> dict[str, bytes]:
    return {rel: (REPO / rel).read_bytes() for rel in BGA_FILES}


def identities(root: Path) -> dict:
    """Stable, schema-valid ids for this root, so a rerun refers to the same card and meter rows."""
    tag = re.sub(r"[^A-Za-z0-9_-]", "-", root.resolve().parent.name)[:24].strip("-") or "study"
    h = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:8]
    return {"task_id": f"MVP-{tag}-{h}-seat", "peer_task": f"MVP-{tag}-{h}-peer",
            "review_id": f"MVP-{tag}-{h}-review", "seat_id": f"seat-mvp-{h}",
            "state_volume": f"sapper-lab-mvp-{tag.lower()}-{h}-l0"}


def goal(cases, params) -> str:
    text = ("Improve the BGA solver code in solvers/bga/ so it finds smaller-makespan schedules on dev cases "
            + ", ".join(cases) + ". Entry, params " + json.dumps(params, separators=(",", ":"))
            + ", seed and budgets are fixed; only code changes count. dev.run the edited code on every case "
            "(all must stay valid), then freeze and task.done. The frozen code is compared with the original "
            "BGA on unseen instances of the same family.")
    return text[:500]


def _write_json(path: Path, obj) -> None:
    tmp = path.with_name("." + path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump(obj, out, indent=1, ensure_ascii=False, allow_nan=False)
        out.write("\n")
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)


def _decode(encoded: dict[str, str]) -> dict[str, bytes]:
    return {k: base64.b64decode(v, validate=True) for k, v in encoded.items()}


def _check_artifact(files: dict[str, bytes], manifest: dict, frozen: str) -> None:
    if manifest.get("schema") != "lab/runner-bundle@1" or set(files) != set(manifest["files"]):
        raise SeatPhaseError("accepted file map differs from the frozen manifest")
    if any(sha(raw) != manifest["files"][k] for k, raw in files.items()):
        raise SeatPhaseError("accepted file bytes differ from the frozen manifest")
    if bundle_digest(files) != frozen:
        raise SeatPhaseError("accepted files do not reproduce the frozen bundle digest")


def _load(root: Path) -> dict:
    """Return a completed phase. The stored files must still reproduce the frozen bundle."""
    stored = json.loads((root / RESULT).read_bytes())
    out = dict(stored)
    files = _decode(stored["artifact"]["files"])
    if stored["accepted"] and bundle_digest(files) != stored["freeze"]["artifact"]:
        raise SeatPhaseError("stored seat result no longer reproduces the accepted bundle")
    if bundle_digest(base_files()) != stored["base_digest"]:
        raise SeatPhaseError("repository BGA files changed since the seat phase")
    out["artifact"] = dict(stored["artifact"], files=files)
    return out


def _prepare_root(root: Path, real: bool) -> None:
    if root.exists():
        if root.is_symlink() or not root.is_dir():
            raise SeatPhaseError(f"{root} is not a directory")
        present = {p.name for p in root.iterdir()}
        if present:
            if present - {STARTED, EVIDENCE, EXPORT, "." + EVIDENCE + ".tmp", "." + RESULT + ".tmp"}:
                raise SeatPhaseError(f"{root} holds files that are not from a seat phase")
            started = json.loads((root / STARTED).read_bytes()) if STARTED in present else {}
            if real or started.get("real"):
                raise SeatPhaseError(
                    "a real seat phase started under this root and did not finish; it is not rerun automatically "
                    "(tokens were possibly spent). Inspect " + str(root / EVIDENCE) + " and the D3 volume "
                    + str(started.get("state_volume")) + ", then decide a reissue (D3 §8) or a new study root.")
            for name in present:  # an interrupted offline run is simply repeated
                (root / name).unlink()
    else:
        root.mkdir(mode=0o700)
    os.chmod(root, 0o700)


def _export_l0(box, path: Path) -> None:
    """Archive the D3 L0 and dev-run Referee ledgers read-only from the state volume."""
    from ops.seat.container_seat import IMAGE, vol
    code = ("import sys,tarfile\n"
            "with tarfile.open(fileobj=sys.stdout.buffer,mode='w|') as t:\n"
            "    for n in ('l0','dev-runs'):\n"
            "        t.add('/state/'+n,arcname=n)\n")
    with open(path, "wb") as out:
        subprocess.run(["docker", "run", "--rm", "--network", "none", "--read-only", "--cap-drop", "ALL",
                        "--user", box.op_user, *vol(box.state_volume, "/state"), IMAGE, "python", "-B", "-c", code],
                       stdout=out, stderr=subprocess.DEVNULL, check=True, timeout=300)
    os.chmod(path, 0o600)


def run_seat_phase(root: Path, *, real: bool, linux_deps: Path | None, dev_cases: list[str] | None,
                   token_budget: int = 200_000) -> dict:
    """Run (or reload) the seat phase under ``root``. See the module docstring and MVP.md §4A."""
    from lab.daemon.catalogs import GEN_CATALOG, GEN_DEV
    from ops.seat.container_seat import SeatContainers

    root = Path(root)
    if (root / RESULT).exists():
        return _load(root)
    cases = list(DEFAULT_DEV_CASES if dev_cases is None else dev_cases)
    if not 1 <= len(cases) <= 8 or len(set(cases)) != len(cases):
        raise ValueError("expected 1-8 distinct dev case names")
    if type(token_budget) is not int or not 1_000 <= token_budget <= 1_000_000:
        raise ValueError("token_budget must be an integer within the global limit")
    deps = Path(linux_deps) if linux_deps is not None else DEFAULT_LINUX_DEPS
    if not (deps / "jsonschema").is_dir() or not (deps / "psutil").is_dir():
        raise SeatPhaseError(f"Linux seat dependencies not found at {deps}; build them as ops/seat/WORKSPACE.md shows")
    mode = MODES[bool(real)]
    params = mode["params"]
    ids = identities(root)
    base = base_files()
    base_digest = bundle_digest(base)
    _prepare_root(root, bool(real))
    _write_json(root / STARTED, {"real": bool(real), "started_ms": time.time_ns() // 1_000_000,
                                 "state_volume": ids["state_volume"] if real else None, **ids})
    runs = 5 * len(cases)
    budget = {"dev_runs": runs, "cpu_seconds": runs * mode["run_seconds"], "wall_seconds": runs * mode["run_seconds"],
              "max_turns": mode["max_turns"], "tokens": {"limit": token_budget, "enforcement": "hard"}}
    cfg = {**{k: ids[k] for k in ("task_id", "peer_task", "review_id", "seat_id")}, "cases": cases,
           "catalog": GEN_CATALOG, "goal": goal(cases, params), "budget": budget,
           "deadline_minutes": mode["deadline_minutes"], "required_files": ["solvers/bga/__main__.py"]}
    evidence = {"phase": "real" if real else "fake", "model": MODEL, "thinking": "disabled", **ids,
                "config": cfg, "base_digest": base_digest}

    def save():
        _write_json(root / EVIDENCE, evidence)

    kwargs = ({"phase": "real", "state_volume": ids["state_volume"],
               "key_file": Path.home() / ".sapper-lab/secrets/deepseek.key"} if real else {"phase": "fake"})
    with SeatContainers(REPO, deps, seat_id=ids["seat_id"], seed_files=[Path(f).name for f in BGA_FILES],
                        dataset=GEN_DEV / "catalog.json", fake_scenario="code",
                        tasks=(ids["task_id"], ids["peer_task"]), prefix="mvp", **kwargs) as box:
        evidence.update(state_volume=box.state_volume, meter_volume=box.gateway_state_volume)
        save()
        if real:
            prior = json.loads(box.gateway([*GATEWAY, "report", "--state", "/meter"]))
            if any(row["task_id"] == ids["task_id"] or row["seat_id"] == ids["seat_id"] for row in prior["requests"]):
                raise SeatPhaseError("the global meter already holds requests for this seat or card")
            evidence["global_before"] = prior["global_committed"]
        versions = json.loads(box.operator([*OPERATOR, "prepare"], data=json.dumps(cfg)))
        box.generation, box.peer_generation = versions[ids["seat_id"]], versions["seat-lite-check"]
        evidence["same_role_checks"] = box.check_peers()
        box.deliver_auditor_token()
        box.gateway([*GATEWAY, "issue", "--state", "/meter", "--daemon-l0", box.control_state + "/l0",
                     "--seat-id", box.seat_id, "--generation", str(box.generation), "--task-id", ids["task_id"],
                     "--token-file", "/run/operator/gateway.token"])
        save()
        agent_args = ["--code", "--cases", *cases, "--catalog", GEN_CATALOG,
                      "--params", json.dumps(params, separators=(",", ":")),
                      "--cpu-seconds", str(mode["run_seconds"]), "--wall-seconds", str(mode["run_seconds"]),
                      "--soft-seconds", str(mode["soft_seconds"])]
        execution = box.agent(ids["task_id"], model=MODEL, max_turns=mode["max_turns"],
                              foreign_task_id=ids["peer_task"], extra_args=agent_args,
                              timeout=mode["agent_timeout"],
                              on_preflight=lambda o: (evidence.setdefault("preflight", []).append(o), save()))
        trace = []
        for line in execution["output"].splitlines():
            try:
                trace.append(json.loads(line))
            except ValueError:
                trace.append({"event": "unparsed_output"})
        evidence.update(trace=trace, isolation=execution["isolation"], exit_code=execution["exit_code"])
        meter = json.loads(box.gateway([*GATEWAY, "report", "--state", "/meter"]))
        rows = [r for r in meter["requests"] if r["task_id"] == ids["task_id"]]
        evidence["meter"] = {"rows": rows, "global_committed": meter["global_committed"],
                             "reserved_unconfirmed": meter["reserved_unconfirmed"], "denials": meter.get("denials")}
        evidence["key_audit"] = box.audit_logs()
        save()
        turns = [r for r in trace if r.get("event") == "turn"]
        if (len(turns) != len(rows) or len(rows) > mode["max_turns"] or meter["reserved_unconfirmed"] != 0
                or meter["global_committed"] > 1_000_000 or sum(r["total_tokens"] for r in rows) > token_budget
                or any(r["status"] != "reported" or r["seat_id"] != ids["seat_id"] for r in rows)
                or any([t["usage"][f] for t in turns] != [r[f] for r in rows]
                       for f in ("prompt_tokens", "completion_tokens", "total_tokens"))):
            raise SeatPhaseError("model turns, provider usage and budget ledger disagree")
        if any(r.get("provider_secret_scan") != "passed" for r in evidence["key_audit"].values()):
            raise SeatPhaseError("provider secret scan did not pass")
        usage = {"turns": len(rows), "input_tokens": sum(r["prompt_tokens"] for r in rows),
                 "output_tokens": sum(r["completion_tokens"] for r in rows)}
        accepted, files, freeze, verified, decision = False, {}, {}, None, None
        if execution["exit_code"] == 0 and turns:
            verified = json.loads(box.operator([*OPERATOR, "review"], data=json.dumps(cfg)))
            reply = json.loads(box.operator([*OPERATOR, "accept"], uid=(21003, 22003),
                                            data=json.dumps({"config": cfg, "expected": verified})))
            decision = reply["decision"]
            files = _decode(reply["artifact_files"])
            if reply["artifact"] != verified["frozen"]:
                raise SeatPhaseError("auditor read a different artifact")
            _check_artifact(files, reply["manifest"], verified["frozen"])
            accepted = (decision["state"], decision["task_id"]) == ("accepted", ids["task_id"])
            freeze = verified["freeze"]
        history = json.loads(box.operator([*OPERATOR, "history"], data=json.dumps(cfg)))
        evidence.update(verified=verified, decision=decision, history=history)
        save()
        _export_l0(box, root / EXPORT)
    events = [{"task_id": e["task_id"], "attempt": e["attempt"], "seq": e["seq"], "from": e["from"], "to": e["to"],
               "actor": e["actor"]["id"]} for e in history]
    stop = next((r for r in reversed(trace) if r.get("event") == "stop"), {})
    out = {"freeze": freeze, "accepted": accepted,
           "artifact": {"files": files, "entry": ENTRY, "params": params, "bundle": freeze.get("artifact")},
           "base_digest": base_digest, "usage": usage, "events": events,
           "task_id": ids["task_id"], "stop": {k: stop.get(k) for k in ("status", "turns", "errors", "error")},
           "dev_results": (verified or {}).get("cases", []),
           "changed_files": sorted(k for k in files if base.get(k) != files[k]) if accepted else []}
    _write_json(root / RESULT, dict(out, artifact=dict(out["artifact"], files={
        k: base64.b64encode(v).decode("ascii") for k, v in files.items()})))
    (root / STARTED).unlink()
    return out
