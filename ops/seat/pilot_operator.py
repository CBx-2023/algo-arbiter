"""D-010 pilot control-plane preparation, independent judging and audit-seat acceptance."""
import argparse
import json
import os
from pathlib import Path
import time

from lab.daemon.client import call
from lab.daemon.policy import D3, digest
from lab.ledger import Ledger
from lab.referee import Referee

OP = Path("/run/operator")
SOCKETS = Path("/run/d3")
STATE = Path(os.environ.get("LAB_D3_STATE", "/nonexistent"))
TID = "M1-10a-work"
RID = "M1-10a-review"
ALGO = "seat-lite-1"
PI = "seat-pi-1"
AUD = "seat-aud-1"
PEER = "seat-lite-check"
PEER_TASK = "M1-10a-peer"
MODEL = "deepseek-flash"
TARGETS = ("odd-pair", "buffer-detour")
ROOT = D3.parents[2]
PKG = ROOT / "packages/scheduling"


def example(name):
    return json.loads((D3 / "examples" / (name + ".json")).read_bytes())


def result(reply):
    if not reply["ok"]:
        raise RuntimeError("D3 returned " + reply["error"])
    return reply["result"]


def admin(verb, **params):
    return result(call(SOCKETS / "admin.sock", (OP / "admin.token").read_text().strip(), verb, **params))


def catalog():
    lock = json.loads((PKG / "releases.lock.json").read_bytes())
    ref = lock["releases"]["tiny-v1.1"]["catalog"]
    data = (PKG / ref["path"]).read_bytes()
    from hashlib import sha256
    if "sha256:" + sha256(data).hexdigest() != ref["sha256"]:
        raise ValueError("pilot catalog digest mismatch")
    return ref["sha256"], {r["name"]: r["instance"]["sha256"] for r in json.loads(data)["entries"]}


def reissue_source(seats, cards, events, admissions, deliveries, generation):
    """Only the observed attempt-1 negative result is eligible under D-010 addenda 3–4."""
    if (set(seats) != {PI, ALGO, AUD, PEER} or len(cards) != 2 or admissions or deliveries
            or {c["task_id"] for c in cards} != {TID, PEER_TASK}):
        raise RuntimeError("reissue requires the original seats/cards and no development or delivery")
    if (seats[ALGO]["generation"] != generation or seats[ALGO]["budget"]["max_turns"] != 24
            or seats[ALGO]["budget"]["tokens"] != {"limit":200000,"enforcement":"hard"}):
        raise RuntimeError("attempt-1 seat does not match its original meter and budget")
    work, = (c for c in cards if c["task_id"] == TID)
    peer, = (c for c in cards if c["task_id"] == PEER_TASK)
    chain = [e for e in events if e["task_id"] == TID]
    side = [e for e in events if e["task_id"] == PEER_TASK]
    expected = [(1,None,"issued","service"),(2,"issued","acknowledged","seat"),
                (3,"acknowledged","in_progress","seat")]
    if (len(events) != 4 or len(side) != 1 or side[0]["to"] != "issued" or side[0]["card"] != digest(peer)
            or (work["seat_id"],work["revision"],work["attempt"]) != (ALGO,1,1)
            or work["budget"]["max_turns"] != 24 or work["budget"]["dev_runs"] != 3
            or work["budget"]["tokens"] != {"limit":200000,"enforcement":"hard"}
            or [(e["seq"],e["from"],e["to"],e["actor"]["kind"]) for e in chain] != expected
            or any((e["attempt"],e["revision"],e["card"]) != (1,1,digest(work)) for e in chain)
            or any((e["actor"]["id"],e["actor"]["generation"]) != (ALGO,generation) for e in chain[1:])):
        raise RuntimeError("reissue requires the exact original work chain and unchanged card")
    return work


def prepare(resume=False, reissue_generation=None):
    ledger = Ledger(STATE / "l0")
    prior = {s["seat_id"]: s for s in ledger.records("seats")}
    cards = ledger.records("cards")
    reissue = reissue_generation is not None
    existing = resume or reissue
    if reissue:
        work = reissue_source(prior, cards, ledger.records("task-events"), ledger.records("dev-admissions"),
                              ledger.records("task-deliveries"), reissue_generation)
    elif resume:
        events = ledger.records("task-events")
        if (set(prior) != {PI, ALGO, AUD, PEER} or len(events) != 2 or len(cards) != 2
                or {e["task_id"] for e in events} != {TID, PEER_TASK}
                or any((e["seq"], e["to"], e["attempt"]) != (1, "issued", 1) for e in events)
                or ledger.records("dev-admissions")):
            raise RuntimeError("only an unclaimed, never-executed pilot can resume preflight")
    elif cards or prior:
        raise RuntimeError("pilot requires an unused D3 authority")
    versions = {}
    now = time.time_ns() // 1_000_000
    exp = now + 55 * 60_000
    if existing:
        approvals = {r["id"]:r for r in ledger.records("approvals")}
        exp = min(*(c["deadline_utc_ms"] for c in cards), *(approvals[s["approval"]]["expires_utc_ms"] for s in prior.values()))
        if exp <= now:
            raise RuntimeError("original approval or card deadline has expired; reissue needs a new decision")
    allowed = ["task.list", "task.show", "task.ack", "task.start", "input.list", "input.path",
               "dev.run", "dev.result", "dev.logs", "freeze", "task.done"]
    for name, sid, uid, gid, tokenfile in [
        ("seat-pi-1", PI, 21002, 22002, None),
        ("seat-algorithm-container", ALGO, 21001, 22001, "seat.token"),
        ("seat-auditor-1", AUD, 21003, 22003, "auditor.token"),
        ("seat-algorithm-container", PEER, 21004, 22004, "peer-old.token"),
    ]:
        seat = dict(prior[sid]) if existing else example(name)
        gen = prior[sid]["generation"] + 1 if existing else 1
        versions[sid] = gen
        seat.update(seat_id=sid, generation=gen, endpoint=str(SOCKETS / (sid + ".sock")),
                    approval=f"Approve-{sid}-{gen}")
        if reissue and sid == ALGO:
            seat["approval"] = f"D010-A4-{ALGO}-{gen}"
            seat["budget"] = dict(seat["budget"], max_turns=48)
        if not existing and sid in (ALGO, PEER):
            seat.update(adapter="lab-lite-agent", model=MODEL, workspace="/seat-work" if sid == ALGO else "/peer-work",
                        allowed_verbs=allowed)
            seat["budget"].update(dev_runs=3, cpu_seconds=60, wall_seconds=60, max_turns=24,
                                  tokens={"limit": 200000, "enforcement": "hard"})
        credential = admin("seat.register", seat=seat, expires_utc_ms=exp, owner_uid=uid, socket_gid=gid,
                           renew_on_activity=True)
        if tokenfile:
            with os.fdopen(os.open(OP / tokenfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
                out.write(credential["token"] + "\n")
        if sid == PEER:
            versions[sid] = gen + 1
            seat.update(generation=gen + 1, approval=f"Rotate-{PEER}-{gen+1}")
            current = admin("seat.register", seat=seat, expires_utc_ms=exp, owner_uid=uid, socket_gid=gid)
            with os.fdopen(os.open(OP / "peer.token", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
                out.write(current["token"] + "\n")
    if reissue:
        changed = dict(work, attempt=2)
        rcpt = admin("card.issue", card=changed)
        head = [e for e in ledger.records("task-events") if e["task_id"] == TID][-1]
        if (rcpt["seq"], head["to"], head["attempt"], head["revision"], head["card"]) != (4,"issued",2,1,digest(work)):
            raise RuntimeError("same-revision reissue did not preserve the authoritative card")
    if existing:
        return versions
    card = example("task-card-example")
    card.update(task_id=TID, seat_id=ALGO, role="algorithm", issued_by=PI, hypothesis=None,
                goal="Run the preloaded faithful BGA on tiny-v1.1 odd-pair and buffer-detour. Verify each valid result, freeze that code, then deliver.",
                inputs=[{"kind":"dataset", "digest":catalog()[0]}], allowed_verbs=allowed,
                deadline_utc_ms=exp, prohibitions=["Access only the assigned catalog and this seat's workspace."])
    card["acceptance"]["human_criteria"] = ["Frozen source matches the supplied faithful BGA; both named cases have signed valid selections."]
    card["budget"].update(dev_runs=3, cpu_seconds=60, wall_seconds=60, max_turns=24,
                          tokens={"limit":200000,"enforcement":"hard"})
    admin("card.issue", card=card)
    admin("card.issue", card=dict(card, seat_id=PEER, task_id=PEER_TASK,
                                   goal="Identity check only; no model grant or development execution."))
    return versions


def review_card():
    ledger = Ledger(STATE/"l0")
    events = [e for e in ledger.records("task-events") if e["task_id"] == TID]
    if events[-1]["to"] != "delivered":
        raise ValueError("agent did not deliver")
    head = events[-1]
    receipt = head["evidence"]
    [delivery] = [r for r in ledger.records("task-deliveries") if digest(r) == receipt]
    if (delivery["task_id"],delivery["revision"],delivery["attempt"],delivery["card"]) != (TID,head["revision"],head["attempt"],head["card"]):
        raise ValueError("delivery evidence outside the current work segment")
    manifest = json.loads(ledger.get(delivery["artifact"]))
    source = {"solvers/bga/" + p.name: digest_bytes(p.read_bytes()) for p in (ROOT/"solvers/bga").glob("*.py")}
    if manifest["files"] != source:
        raise ValueError("freeze differs from the trusted staged solver")
    members = catalog()[1]
    names = {members[name]:name for name in TARGETS}
    verified = []
    checks = json.loads(ledger.get(delivery["checks"]))
    if checks["bundle"] != delivery["artifact"] or len(checks["runs"]) != 2:
        raise ValueError("incomplete freeze evidence")
    jobs = {r["dev_run_id"]:r for r in ledger.records("dev-admissions")}
    for evidence in checks["runs"]:
        job = jobs[evidence["dev_run_id"]]
        if (job["task_id"] != TID or job["seat_id"] != ALGO or job["bundle"] != delivery["artifact"]
                or (job["attempt"],job["revision"],job["card"]) != (head["attempt"],head["revision"],head["card"])
                or job["instance"] != evidence["instance"] or job["params"].get("decoder") != "faithful"
                or evidence["status"] != "completed" or evidence["verdict"] != "valid"):
            raise ValueError("development evidence outside the pilot")
        ref = Referee(STATE/"dev-runs"/job["dev_run_id"])
        [sel] = ref.ledger.records("selections")
        seq = sel["selected_seq"]
        if sel["outcome"] != "selected" or digest(sel) != evidence["selection_digest"]:
            raise ValueError("selection mismatch")
        verdict = ref.published_verdicts(sel["run_id"], 1)[seq]
        if (not ref.verify_signature(verdict) or digest(verdict) != evidence["verdict_digest"]
                or verdict["status"] != "valid" or verdict["objective"] != evidence["objective"]
                or verdict["instance"] != job["instance"] or verdict["rules"] != job["rules"]):
            raise ValueError("signed verdict mismatch")
        verified.append({"case":names[job["instance"]],"dev_run_id":job["dev_run_id"],
                         "objective":verdict["objective"],"verdict_digest":digest(verdict),"selection_digest":digest(sel)})
    if {r["case"] for r in verified} != set(TARGETS):
        raise ValueError("pilot cases differ")
    card = example("task-card-acceptance-example")
    card.update(task_id=RID, seat_id=AUD, issued_by=PI, hypothesis=None, goal="Review the two verified tiny outcomes and frozen source.",
                target={"task_id":TID, "revision":head["revision"], "attempt":head["attempt"], "deliverer_seat":ALGO, "receipt":receipt},
                deadline_utc_ms=time.time_ns()//1_000_000+600_000)
    admin("card.issue", card=card)
    return {"auditor_generation": next(s["generation"] for s in reversed(ledger.records("seats")) if s["seat_id"] == AUD),
            "target":card["target"], "cases":verified,"frozen":delivery["artifact"],"checks":delivery["checks"],"receipt":receipt}


def digest_bytes(raw):
    from hashlib import sha256
    return "sha256:" + sha256(raw).hexdigest()


def accept(expected):
    cred = (Path("/run/auditor")/"auditor.token").read_text().strip()
    coords = dict(task_id=RID, revision=1, attempt=1)
    def invoke(verb, **kw):
        return result(call(SOCKETS/(AUD+".sock"), cred, verb, seat_id=AUD, generation=expected["auditor_generation"], **coords, **kw))
    invoke("task.ack", expected_seq=1, request_key="audit-claim")
    delivered = invoke("deliverable.read")
    if any(delivered[k] != expected[e] for k,e in (("artifact","frozen"),("receipt","receipt"),("checks","checks"))):
        raise ValueError("review receipt mismatch")
    observed = {r["verdict_digest"] for r in delivered["checks_content"]["runs"] if r["verdict"]=="valid"}
    if len(observed) != 2 or observed != {r["verdict_digest"] for r in expected["cases"]}:
        raise ValueError("reviewed checks differ")
    return invoke("task.accept", expected_seq=delivered["target_seq"], checks=delivered["checks"], request_key="audit-accept")


def history():
    ledger = Ledger(STATE/"l0")
    fields = ("task_id","revision","attempt","card","seq","from","to","actor","evidence")
    return [{k:r[k] for k in fields} for r in ledger.records("task-events") if r["task_id"] in (TID,RID)]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("prepare","resume-preflight","reissue-attempt-two","review-card","accept","history"))
    action = parser.parse_args().action
    if action == "accept":
        import sys
        answer = accept(json.load(sys.stdin))
    elif action == "reissue-attempt-two":
        import sys
        prior_generation = json.load(sys.stdin)
        if type(prior_generation) is not int or prior_generation < 1:
            raise SystemExit("expected the verified original seat generation")
        answer = prepare(reissue_generation=prior_generation)
    elif action == "resume-preflight":
        answer = prepare(resume=True)
    else:
        answer = {"prepare":prepare, "review-card":review_card, "history":history}[action]()
    print(json.dumps(answer, ensure_ascii=False))
