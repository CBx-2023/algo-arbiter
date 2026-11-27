"""MVP code-improvement card: control-plane preparation, machine review and audit-seat acceptance.

Runs inside the trusted control container (like pilot_operator.py, whose helpers it reuses).
Every action reads one JSON configuration object on stdin, written by lab/mvp/seat_phase.py:

  {"task_id", "peer_task", "review_id", "seat_id", "cases": [names], "catalog": digest,
   "goal", "budget": {...}, "deadline_minutes", "required_files": [...]}

The configuration only selects identities and the card; every check below reads the
authoritative D3 ledger and the production Referee, never seat-supplied claims.
"""
import argparse
import json
import os
import sys
import time

from lab.daemon.client import call
from lab.daemon.policy import digest
from lab.ledger import Ledger
from lab.referee import Referee
from ops.seat.pilot_operator import MODEL, OP, SOCKETS, STATE, admin, example, result

PI, AUD, PEER = "seat-pi-1", "seat-aud-1", "seat-lite-check"
ALLOWED = ["task.list", "task.show", "task.ack", "task.start", "input.list", "input.path",
           "dev.run", "dev.result", "dev.logs", "freeze", "task.done"]


def _token(name, credential):
    with os.fdopen(os.open(OP / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        out.write(credential["token"] + "\n")


def prepare(cfg):
    ledger = Ledger(STATE / "l0")
    if ledger.records("cards") or ledger.records("seats"):
        raise RuntimeError("the MVP seat phase requires an unused D3 authority")
    algo = cfg["seat_id"]
    now = time.time_ns() // 1_000_000
    exp = now + cfg["deadline_minutes"] * 60_000
    budget = dict(cfg["budget"])
    versions = {}
    for name, sid, uid, gid, tokenfile in [
        ("seat-pi-1", PI, 21002, 22002, None),
        ("seat-algorithm-container", algo, 21001, 22001, "seat.token"),
        ("seat-auditor-1", AUD, 21003, 22003, "auditor.token"),
        ("seat-algorithm-container", PEER, 21004, 22004, "peer-old.token"),
    ]:
        seat = example(name)
        seat.update(seat_id=sid, generation=1, endpoint=str(SOCKETS / (sid + ".sock")), approval=f"Approve-{sid}-1")
        if sid in (algo, PEER):
            seat.update(adapter="lab-lite-agent", model=MODEL, workspace="/seat-work" if sid == algo else "/peer-work",
                        allowed_verbs=ALLOWED)
            seat["budget"].update(budget)
        credential = admin("seat.register", seat=seat, expires_utc_ms=exp, owner_uid=uid, socket_gid=gid,
                           renew_on_activity=True)
        versions[sid] = 1
        if tokenfile:
            _token(tokenfile, credential)
        if sid == PEER:
            # A rotated generation lets the peer check prove that a retired credential is refused.
            seat.update(generation=2, approval=f"Rotate-{PEER}-2")
            _token("peer.token", admin("seat.register", seat=seat, expires_utc_ms=exp, owner_uid=uid, socket_gid=gid))
            versions[sid] = 2
    card = example("task-card-example")
    card.update(task_id=cfg["task_id"], seat_id=algo, role="algorithm", issued_by=PI, hypothesis=None,
                goal=cfg["goal"], inputs=[{"kind": "dataset", "digest": cfg["catalog"]}], allowed_verbs=ALLOWED,
                deadline_utc_ms=exp,
                prohibitions=["Change only files in this seat's workspace; access only the assigned dev cases."])
    card["acceptance"]["human_criteria"] = [
        "Every assigned dev case has a signed valid verdict on exactly the frozen bundle; the bundle keeps the "
        "solvers.bga entry point."]
    card["budget"].update(budget)
    admin("card.issue", card=card)
    admin("card.issue", card=dict(card, seat_id=PEER, task_id=cfg["peer_task"],
                                   goal="Identity check only; no model grant or development execution."))
    return versions


def _members(catalog):
    from lab.daemon.catalogs import visible_catalogs
    [cat] = visible_catalogs([{"kind": "dataset", "digest": catalog}])
    return {row["instance"]: row["name"] for row in cat["instances"]}


def review(cfg):
    """Machine checks after delivery; then issue the acceptance card to the independent auditor."""
    tid, algo = cfg["task_id"], cfg["seat_id"]
    ledger = Ledger(STATE / "l0")
    events = [e for e in ledger.records("task-events") if e["task_id"] == tid]
    head = events[-1]
    if head["to"] != "delivered":
        raise ValueError("agent did not deliver")
    receipt = head["evidence"]
    [delivery] = [r for r in ledger.records("task-deliveries") if digest(r) == receipt]
    if ((delivery["task_id"], delivery["revision"], delivery["attempt"], delivery["card"])
            != (tid, head["revision"], head["attempt"], head["card"]) or delivery["kind"] != "freeze_receipt"):
        raise ValueError("delivery evidence outside the current work segment")
    manifest = json.loads(ledger.get(delivery["artifact"]))
    if manifest.get("schema") != "lab/runner-bundle@1" or not set(cfg["required_files"]) <= set(manifest["files"]):
        raise ValueError("frozen bundle lost the solvers.bga entry point")
    checks = json.loads(ledger.get(delivery["checks"]))
    if checks["bundle"] != delivery["artifact"]:
        raise ValueError("freeze evidence is bound to another bundle")
    names = _members(cfg["catalog"])
    jobs = {r["dev_run_id"]: r for r in ledger.records("dev-admissions")}
    verified = []
    for evidence in checks["runs"]:
        job = jobs[evidence["dev_run_id"]]
        if (job["task_id"] != tid or job["seat_id"] != algo or job["bundle"] != delivery["artifact"]
                or (job["attempt"], job["revision"], job["card"]) != (head["attempt"], head["revision"], head["card"])
                or job["instance"] != evidence["instance"] or job["catalog"] != cfg["catalog"]
                or evidence["status"] != "completed" or evidence["verdict"] != "valid"):
            raise ValueError("development evidence outside the card or not valid")
        ref = Referee(STATE / "dev-runs" / job["dev_run_id"])
        [sel] = ref.ledger.records("selections")
        seq = sel["selected_seq"]
        if sel["outcome"] != "selected" or digest(sel) != evidence["selection_digest"]:
            raise ValueError("selection mismatch")
        verdict = ref.published_verdicts(sel["run_id"], 1)[seq]
        if (not ref.verify_signature(verdict) or digest(verdict) != evidence["verdict_digest"]
                or verdict["status"] != "valid" or verdict["objective"] != evidence["objective"]
                or verdict["instance"] != job["instance"] or verdict["rules"] != job["rules"]):
            raise ValueError("signed verdict mismatch")
        verified.append({"case": names[job["instance"]], "dev_run_id": job["dev_run_id"],
                         "objective": verdict["objective"], "verdict_digest": digest(verdict),
                         "selection_digest": digest(sel)})
    if sorted(r["case"] for r in verified) != sorted(cfg["cases"]):
        raise ValueError("the frozen bundle lacks exactly one valid signed verdict per assigned case")
    card = example("task-card-acceptance-example")
    card.update(task_id=cfg["review_id"], seat_id=AUD, issued_by=PI, hypothesis=None,
                goal=f"Review the frozen code delivered for {tid} and its verified dev outcomes.",
                target={"task_id": tid, "revision": head["revision"], "attempt": head["attempt"],
                        "deliverer_seat": algo, "receipt": receipt},
                deadline_utc_ms=time.time_ns() // 1_000_000 + 600_000)
    admin("card.issue", card=card)
    return {"auditor_generation": next(s["generation"] for s in reversed(ledger.records("seats")) if s["seat_id"] == AUD),
            "target": card["target"], "cases": verified, "frozen": delivery["artifact"], "checks": delivery["checks"],
            "receipt": receipt, "machine_checks": delivery.get("machine_checks"),
            "freeze": {k: delivery[k] for k in ("task_id", "revision", "attempt", "card", "kind", "artifact", "checks")}
            | {"receipt": receipt, "machine_checks": delivery.get("machine_checks")}}


def accept(cfg, expected):
    """As the auditor (own UID, socket and credential): read the delivery, compare, accept."""
    cred = (OP.parent / "auditor" / "auditor.token").read_text().strip()
    coords = dict(task_id=cfg["review_id"], revision=1, attempt=1)

    def invoke(verb, **kw):
        return result(call(SOCKETS / (AUD + ".sock"), cred, verb, seat_id=AUD,
                           generation=expected["auditor_generation"], **coords, **kw))
    invoke("task.ack", expected_seq=1, request_key="audit-claim")
    delivered = invoke("deliverable.read")
    if any(delivered[k] != expected[e] for k, e in (("artifact", "frozen"), ("receipt", "receipt"), ("checks", "checks"))):
        raise ValueError("review receipt mismatch")
    observed = {r["verdict_digest"] for r in delivered["checks_content"]["runs"] if r["verdict"] == "valid"}
    if observed != {r["verdict_digest"] for r in expected["cases"]}:
        raise ValueError("reviewed checks differ")
    files = delivered["artifact_files"]
    if set(files) != set(delivered["artifact_content"]["files"]):
        raise ValueError("delivered file map differs from the frozen manifest")
    decision = invoke("task.accept", expected_seq=delivered["target_seq"], checks=delivered["checks"],
                      request_key="audit-accept")
    return {"decision": decision, "artifact": delivered["artifact"], "manifest": delivered["artifact_content"],
            "artifact_files": files}


def history(cfg):
    ledger = Ledger(STATE / "l0")
    keep = ("task_id", "revision", "attempt", "card", "seq", "from", "to", "actor", "evidence")
    return [{k: r.get(k) for k in keep} for r in ledger.records("task-events")
            if r["task_id"] in (cfg["task_id"], cfg["review_id"])]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("prepare", "review", "accept", "history"))
    action = parser.parse_args().action
    payload = json.load(sys.stdin)
    if action == "accept":
        answer = accept(payload["config"], payload["expected"])
    else:
        answer = {"prepare": prepare, "review": review, "history": history}[action](payload)
    print(json.dumps(answer, ensure_ascii=False))
