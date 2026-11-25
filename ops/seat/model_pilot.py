"""Operator harness for the one-card D-010 experiment. Fake is the default."""
import argparse
import json
from pathlib import Path
import sys

from .container_seat import SeatContainers

ROOT = Path(__file__).resolve().parents[2]
TASK = "M1-10a-work"
MODEL = "deepseek-flash"
OPERATOR = ["python", "-B", "-m", "ops.seat.pilot_operator"]
GATEWAY = ["python", "-B", "-m", "lab.gateway"]


def run(*, deps, real=False, out, resume=False):
    if resume and not real:
        raise ValueError("only the persistent real preflight can resume")
    path = Path(out)
    # Do not overwrite a previous pilot, even if it ended partway through.
    with path.open("x") as f:
        f.write("{}\n")
    evidence = {"phase": "real" if real else "fake", "model": MODEL, "thinking": "disabled",
                "task_id": TASK, "hard_limits": {"card":200_000, "global":1_000_000}}
    def save():
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n")
        tmp.replace(path)
    kwargs = {"phase": "real", "state_volume": "sapper-lab-m1-10a-real-l0",
              "key_file": Path.home()/".sapper-lab/secrets/deepseek.key"} if real else {"phase": "fake"}
    if resume:
        kwargs["resume_preflight"] = True
    with SeatContainers(ROOT, deps, **kwargs) as box:
        evidence.update(state_volume=box.state_volume, meter_volume=box.gateway_state_volume)
        save()
        if real:
            prior = json.loads(box.gateway([*GATEWAY, "report", "--state", "/meter"]))
            if any(row["task_id"] == TASK for row in prior["requests"]):
                raise RuntimeError("an upstream request for this one-time pilot already exists")
        versions = json.loads(box.operator([*OPERATOR, "resume-preflight" if resume else "prepare"]))
        box.generation = versions[box.seat_id]
        box.peer_generation = versions["seat-lite-check"]
        evidence["same_role_checks"] = box.check_peers()
        save()
        box.deliver_auditor_token()
        box.gateway([*GATEWAY, "issue", "--state", "/meter", "--daemon-l0", box.control_state+"/l0",
                     "--seat-id", box.seat_id, "--generation", str(box.generation), "--task-id", TASK,
                     "--token-file", "/run/operator/gateway.token"])
        def mark_preflight(observation):
            evidence.setdefault("preflight", []).append(observation)
            save()

        try:
            execution = box.agent(TASK, model=MODEL, max_turns=24, foreign_task_id="M1-10a-peer",
                                  on_preflight=mark_preflight)
        except Exception as exc:
            # Only a local static diagnostic may be persisted, never command output.
            known = {"unexpected agent network", "unexpected internal bridge membership or routing",
                     "unexpected gateway network membership", "unexpected agent mount configuration",
                     "gateway provider-key mount mismatch"}
            evidence["preflight_error"] = str(exc) if type(exc) is RuntimeError and str(exc) in known else type(exc).__name__
            evidence["meter"] = json.loads(box.gateway([*GATEWAY, "report", "--state", "/meter"]))
            save()
            raise
        evidence["trace"] = [json.loads(line) for line in execution["output"].splitlines()]
        evidence["isolation"] = execution["isolation"]
        evidence["exit_code"] = execution["exit_code"]
        usage = json.loads(box.gateway([*GATEWAY,"report","--state","/meter"]))
        evidence["meter"] = usage
        evidence["history"] = json.loads(box.operator([*OPERATOR, "history"]))
        evidence["key_audit"] = box.audit_logs()
        save()
        if execution["exit_code"] != 0:
            raise RuntimeError("agent stopped before delivery; metadata preserved")
        turns = [r for r in evidence["trace"] if r["event"] == "turn"]
        charges = [r for r in usage["requests"] if r["task_id"] == TASK and r["seat_id"] == box.seat_id]
        if (not turns or len(turns) != len(charges) or any(r["status"] != "reported" for r in charges)
                or usage["global_committed"] > 1_000_000
                or sum(r["total_tokens"] for r in charges) > 200_000
                or [r["usage"]["total_tokens"] for r in turns] != [r["total_tokens"] for r in charges]):
            raise ValueError("model turns, provider usage and budget ledger disagree")
        verified = json.loads(box.operator([*OPERATOR, "review-card"]))
        decision = json.loads(box.operator([*OPERATOR,"accept"], data=json.dumps(verified), uid=(21003,22003)))
        if decision["state"] != "accepted":
            raise ValueError("independent auditor did not accept")
        evidence.update(verified=verified, decision=decision, history=json.loads(box.operator([*OPERATOR, "history"])))
        save()
    return evidence


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--linux-deps", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--real", action="store_true", help="run the paid D-010 pilot; never use this flag in CI")
    p.add_argument("--resume-preflight", action="store_true", help="same card and global meter; requires zero prior upstream requests")
    args = p.parse_args()
    try:
        report = run(deps=args.linux_deps, real=args.real, out=args.out, resume=args.resume_preflight)
    except Exception as exc:
        # Never print captured HTTP bodies or docker-exec input.
        print("Pilot failed:", type(exc).__name__, file=sys.stderr)
        return 1
    print(json.dumps({"phase":report["phase"], "decision":report["decision"]["state"],
                      "turns":len(report["meter"]["requests"]), "total_tokens":report["meter"]["total_tokens"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
