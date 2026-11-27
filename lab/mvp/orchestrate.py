"""Run one MVP study end to end, strictly in order, re-entrant after a crash at any point (docs/design/MVP.md §1, §4C).

Order (no step may run early):
  preregister -> seat phase (code edit, dev.run, freeze, acceptance) -> approve derive -> derive holdout
  -> paired holdout evaluation -> decide -> close -> approve reveal -> retire + offline verify -> report

Every step first looks for its stage record and reuses it. The Holdout service, Runner and Referee calls are themselves
idempotent, so a rerun with the same study id continues from the last durable step: nothing is redrawn, re-judged or
re-approved with different parameters (approval ids and expiries are recorded before the approval is issued).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable

from lab.holdout.service import Holdout, StudyRejected, verify_release
from lab.ledger import IntegrityError
from .study import CLAIM_PREFIX, StudyError, StudyRoot, baseline_files, build_study, now_ms, sha256_hex

APPROVAL_TTL_MS = 24 * 3600 * 1000


def _blob(sr: StudyRoot, obj) -> str:
    """Store a JSON value in the study ledger; NaN/Infinity are rejected rather than written as invalid JSON."""
    return sr.ledger.put(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode("utf-8"))


def _default_seat():
    from .seat_phase import run_seat_phase
    return run_seat_phase


def _default_eval():
    from .holdout_eval import decide, run_holdout_comparison
    return run_holdout_comparison, decide


def _default_rule():
    from .holdout_eval import RULE
    return RULE


def _approve(sr: StudyRoot, hold: Holdout, study: str, action: str, target: str) -> dict:
    """Record the approval intent first, so a rerun replays the identical approval instead of issuing a new one."""
    name = f"{action}-approval"
    intent = sr.stage(name) or sr.record(name, approval_id=f"mvp-{study}-{action}"[:64], target=target,
                                         expires_ms=now_ms() + APPROVAL_TTL_MS,
                                         decision="D-006 (Claude, project lead, delegated by the user)")
    if intent["target"] != target:
        raise IntegrityError(f"{action} approval was recorded for another object")
    return hold.approve(study, action, target, intent["approval_id"], intent["expires_ms"])


def run_study(root: Path, *, study: str, mode: str, linux_deps: Path | None = None,
              seat_fn: Callable | None = None, eval_fn: Callable | None = None, decide_fn: Callable | None = None,
              rule: dict | None = None, dev_cases=None, concurrency: int = 4, harness: str = "pi",
              log=print) -> dict:
    sr = StudyRoot(root)
    hold = Holdout(sr.holdout)

    # 1. preregister: the study document is immutable and its digest is the holdout claim.
    pre = sr.stage("preregistered")
    if pre is None:
        doc = build_study(study, mode, rule if rule is not None else _default_rule(), dev_cases=dev_cases,
                          harness=harness)
        doc_digest = sr.write_study(doc)
        reg = hold.preregister(study, CLAIM_PREFIX + doc_digest, doc["holdout_plan"])
        pre = sr.record("preregistered", study=study, study_doc=doc_digest,
                        holdout_preregistration=reg["preregistration"], commitment=reg["commitment"])
    doc = sr.load_study()
    if doc["study"] != study or doc["mode"] != mode or doc["seat"].get("harness", "lite") != harness:
        raise StudyError("this root holds a different study, mode or seat harness")
    log(f"[mvp] preregistered {study}: study {pre['study_doc'][:19]}… commitment {pre['commitment'][:19]}…")

    # 2. seat phase: only an accepted frozen bundle becomes the candidate; its bytes are copied into the study ledger
    #    now, so nothing the seat does later can change what is evaluated.
    seat = sr.stage("seat")
    if seat is None:
        from .seat_phase import SeatPhaseError
        try:
            out = (seat_fn or _default_seat())(sr.seat, real=(mode == "real"), linux_deps=linux_deps,
                                               dev_cases=doc["seat"]["dev_cases"],
                                               token_budget=doc["seat"]["token_budget"],
                                               harness=doc["seat"].get("harness", "lite"))
        except SeatPhaseError as exc:
            # The seat phase ran (tokens may be spent) but produced no accepted delivery: the preregistered
            # no_candidate clause applies. The holdout is never derived, so nothing is unblinded (D-018).
            log(f"[mvp] seat phase failed: {exc}")
            out = {"accepted": False, "artifact": {}, "seat_error": str(exc)[:500]}
        accepted = bool(out.get("accepted")) and bool((out.get("artifact") or {}).get("files"))
        seat = sr.record("seat", accepted=accepted,
                         files=sr.put_files(out["artifact"]["files"]) if accepted else {},
                         seat_entry=(out.get("artifact") or {}).get("entry"),
                         seat_params=(out.get("artifact") or {}).get("params"),
                         freeze=_blob(sr, out.get("freeze") or {}), base_digest=out.get("base_digest"),
                         usage=out.get("usage") or {}, events=out.get("events") or [],
                         **({"seat_error": out["seat_error"]} if out.get("seat_error") else {}))
    log(f"[mvp] seat phase: accepted={seat['accepted']} files={len(seat['files'])} usage={seat['usage']}")

    if not seat["accepted"]:
        sr.stage("concluded") or sr.record("concluded", conclusion="no_candidate", decision={"conclusion": "no_candidate"})
        return _finish(sr, doc, pre, log)

    # 3–4. derive the holdout only now, under an approval bound to the exact preregistration.
    _approve(sr, hold, study, "derive", pre["holdout_preregistration"])
    derived = sr.stage("derived")
    if derived is None:
        try:
            derived = sr.record("derived", **hold.derive(study))
        except StudyRejected:
            # Every preregistered salt epoch collided with a public partition (holdout_spec policy). The study ends
            # here; it is never redrawn under another study id.
            sr.stage("concluded") or sr.record("concluded", conclusion="inconclusive", decision={
                "conclusion": "inconclusive",
                "reason": "holdout_rejected: every preregistered salt epoch collided with a public partition"})
            log("[mvp] holdout rejected under the preregistered epoch policy: inconclusive, no redraw")
            return _finish(sr, doc, pre, log)
    log(f"[mvp] holdout derived: {derived['count']} members, batch {derived['batch'][:19]}…")

    # 5–6. paired evaluation on the holdout, from the stored copies only.
    run_eval, decide = (eval_fn, decide_fn) if eval_fn else _default_eval()
    evaluated = sr.stage("evaluated")
    if evaluated is None:
        base = baseline_files()
        if {rel: sha256_hex(raw) for rel, raw in base.items()} != doc["baseline"]["files"]:
            raise IntegrityError("baseline solver files changed since preregistration")
        candidate = {"files": sr.get_files(seat["files"]), "entry": doc["candidate"]["entry"],
                     "params": doc["candidate"]["params"]}
        baseline = {"files": base, "entry": doc["baseline"]["entry"], "params": doc["baseline"]["params"]}
        result = run_eval(sr.holdout, study, candidate, baseline, seeds=tuple(doc["seeds"]),
                          concurrency=doc.get("eval_concurrency", concurrency), budget=doc["eval_budget"])
        decision = decide(result, doc["rule"])
        evaluated = sr.record("evaluated", result=_blob(sr, result), decision=decision)
    log(f"[mvp] evaluated: {evaluated['decision'].get('conclusion')}")
    sr.stage("concluded") or sr.record("concluded", conclusion=evaluated["decision"]["conclusion"],
                                       decision=evaluated["decision"])

    # 7. close, approve reveal, retire and verify offline from the release bytes alone.
    closed = sr.stage("closed") or sr.record("closed", **hold.close(study))
    _approve(sr, hold, study, "reveal", closed["close"])
    release = sr.root / "release" / f"{study}-holdout-release.json"
    hold.retire(study, release)
    retired = sr.stage("retired")
    if retired is None:
        check = verify_release(release, pre["holdout_preregistration"])
        if check["batch"] != derived["batch"] or check["count"] != derived["count"]:
            raise IntegrityError("released batch differs from the derived batch")
        retired = sr.record("retired", release=release.name, release_sha256=sha256_hex(release.read_bytes()),
                            verify=check)
    log(f"[mvp] retired: release {retired['release']} verified offline ({retired['verify']['count']} members)")
    return _finish(sr, doc, pre, log)


def _finish(sr: StudyRoot, doc: dict, pre: dict, log) -> dict:
    from .report import write_report
    paths = write_report(sr, doc, pre)
    log(f"[mvp] report: {paths['markdown']}")
    return {"study": doc["study"], "conclusion": sr.stage("concluded")["conclusion"], **paths}


def default_root(study: str) -> Path:
    return Path(os.environ.get("LAB_MVP_HOME", Path.home() / ".sapper-lab" / "mvp")) / study
