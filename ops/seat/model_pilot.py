"""Operator harness for the one-card D-010 experiment. Fake is the default."""
import argparse
import json
from pathlib import Path
import sys

from lab.gateway.meter import GLOBAL_LIMIT

from .container_seat import SeatContainers

ROOT = Path(__file__).resolve().parents[2]
TASK = "M1-10a-work"
MODEL = "deepseek-flash"
OPERATOR = ["python", "-B", "-m", "ops.seat.pilot_operator"]
GATEWAY = ["python", "-B", "-m", "lab.gateway"]


def previous_attempt(meter):
    rows = meter["requests"]
    generations = {r["generation"] for r in rows}
    if (len(rows) != 24 or len(generations) != 1 or meter["admitted_turns"] != 24
            or meter["global_limit"] != GLOBAL_LIMIT or meter["global_committed"] != 11_805
            or meter["total_tokens"] != 11_805 or meter["reserved_unconfirmed"] != 0
            or meter.get("denials")
            or any((r["task_id"], r["seat_id"], r["model"], r["revision"], r["attempt"], r["status"])
                   != (TASK, "seat-lite-1", MODEL, 1, 1, "reported") for r in rows)
            or any(type(r["total_tokens"]) is not int or r["total_tokens"] < 0
                   or r["prompt_tokens"] + r["completion_tokens"] != r["total_tokens"] for r in rows)
            or sum(r["total_tokens"] for r in rows) != 11_805):
        raise RuntimeError("reissue requires exactly the 24 settled attempt-one calls and their original 11805 tokens")
    return generations.pop()


def run(*, deps, real=False, out, resume=False, attempt_two=False):
    if attempt_two and (not real or resume):
        raise ValueError("attempt two is a separate operator-approved real reissue")
    if resume and not real:
        raise ValueError("only the persistent real preflight can resume")
    path = Path(out)
    # Do not overwrite a previous pilot, even if it ended partway through.
    with path.open("x") as f:
        f.write("{}\n")
    evidence = {"phase": "real" if real else "fake", "model": MODEL, "thinking": "disabled",
                "task_id": TASK, "hard_limits": {"card":200_000, "global":GLOBAL_LIMIT}}
    def save():
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n")
        tmp.replace(path)
    kwargs = {"phase": "real", "state_volume": "sapper-lab-m1-10a-real-l0",
              "key_file": Path.home()/".sapper-lab/secrets/deepseek.key"} if real else {"phase": "fake"}
    if resume or attempt_two:
        kwargs["resume_preflight"] = True
    with SeatContainers(ROOT, deps, **kwargs) as box:
        evidence.update(state_volume=box.state_volume, meter_volume=box.gateway_state_volume)
        save()
        prior_rows = []
        generation = None
        if real:
            prior = json.loads(box.gateway([*GATEWAY, "report", "--state", "/meter"]))
            if attempt_two:
                generation = previous_attempt(prior)
                prior_rows = prior["requests"]
                evidence["prior_meter"] = prior
                evidence["hard_limits"].update(seat_turns=48, segment_turns=24, seat_tokens=200_000)
                evidence["work_attempt"] = 2
                save()
            elif any(row["task_id"] == TASK for row in prior["requests"]):
                raise RuntimeError("an upstream request for this one-time pilot already exists")
        operation = "reissue-attempt-two" if attempt_two else ("resume-preflight" if resume else "prepare")
        versions = json.loads(box.operator([*OPERATOR, operation], data=json.dumps(generation) if attempt_two else None))
        if attempt_two:
            evidence["history_before_model"] = json.loads(box.operator([*OPERATOR,"history"]))
            save()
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
        turns = [r for r in evidence["trace"] if r["event"] == "turn"]
        attempt = 2 if attempt_two else 1
        all_charges = usage["requests"]
        if all_charges[:len(prior_rows)] != prior_rows:
            raise ValueError("prior usage changed across reissue")
        charges = all_charges[len(prior_rows):]
        evidence["segment_usage"] = {"attempt":attempt, "turns":len(charges),
                                     "tokens":sum(r["total_tokens"] or 0 for r in charges)}
        evidence["cumulative_usage"] = {"seat_turns":len(all_charges),
                                        "seat_tokens":sum(r["total_tokens"] or 0 for r in all_charges),
                                        "global_tokens":usage["global_committed"]}
        save()
        if (len(turns) != len(charges) or len(charges) > 24
                or any((r["task_id"], r["seat_id"], r["generation"], r["attempt"], r["status"])
                       != (TASK, box.seat_id, box.generation, attempt, "reported") for r in charges)
                or len(all_charges) > (48 if attempt_two else 24)
                or usage["reserved_unconfirmed"] != 0 or usage["global_committed"] > GLOBAL_LIMIT
                or sum(r["total_tokens"] for r in all_charges) > 200_000
                or any([r["usage"][field] for r in turns] != [r[field] for r in charges]
                       for field in ("prompt_tokens","completion_tokens","total_tokens"))):
            raise ValueError("model turns, provider usage and budget ledger disagree")
        if execution["exit_code"] != 0 or not turns:
            raise RuntimeError("agent stopped before delivery; metadata preserved")
        verified = json.loads(box.operator([*OPERATOR, "review-card"]))
        decision = json.loads(box.operator([*OPERATOR,"accept"], data=json.dumps(verified), uid=(21003,22003)))
        if (decision["state"],decision["task_id"],decision["attempt"]) != ("accepted",TASK,attempt):
            raise ValueError("independent auditor did not accept")
        evidence.update(verified=verified, decision=decision, history=json.loads(box.operator([*OPERATOR, "history"])))
        save()
    return evidence


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--linux-deps", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--real", action="store_true", help="run the paid D-010 pilot; never use this flag in CI")
    options = p.add_mutually_exclusive_group()
    options.add_argument("--resume-preflight", action="store_true", help="same card and global meter; requires zero prior upstream requests")
    options.add_argument("--reissue-attempt-two", action="store_true", help="D-010 addendum 4; original authority and meter only")
    args = p.parse_args()
    try:
        report = run(deps=args.linux_deps, real=args.real, out=args.out, resume=args.resume_preflight, attempt_two=args.reissue_attempt_two)
    except Exception as exc:
        # Never print captured HTTP bodies or docker-exec input.
        print("Pilot failed:", type(exc).__name__, file=sys.stderr)
        return 1
    print(json.dumps({"phase":report["phase"], "decision":report["decision"]["state"],
                      "turns":len(report["meter"]["requests"]), "total_tokens":report["meter"]["total_tokens"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
