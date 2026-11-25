"""Reconcile the two private read-only D-010 volumes with published metadata; no provider key."""
import argparse
from collections import Counter
from contextlib import closing, contextmanager
import fcntl
import json
from pathlib import Path
import sqlite3

from lab.ledger import Ledger
from lab.ledger.store import FORMAT
from lab.daemon.policy import digest, events_errors


class View:
    get = Ledger.get

    def __init__(self, root, db):
        self.objects, self.streams, self.db = root/"objects", root/"streams", db
        if (root/"FORMAT").read_bytes() != FORMAT or db.execute("SELECT 1 FROM pending LIMIT 1").fetchone():
            raise ValueError("invalid or unrecovered ledger")
        Ledger._verify(self, db)

    def records(self, name):
        return [json.loads(self.get(h)) for (h,) in self.db.execute(
            "SELECT object FROM entries WHERE stream=? ORDER BY seq", (name,))]


@contextmanager
def view(root):
    with (root/".lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        if any(p.exists() and p.stat().st_size for p in (root/"catalog.sqlite3-journal", root/"catalog.sqlite3-wal")):
            raise ValueError("active recovery journal")
        with closing(sqlite3.connect((root/"catalog.sqlite3").as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
            yield View(root, db)


def reconcile(d3, meter, original, completed):
    charges = meter.records("gateway-usage")
    reservations = meter.records("gateway-reservations")
    if ({r["request_id"] for r in reservations} != {r["request_id"] for r in charges}
            or len(reservations) != len(charges) or len(charges) != 32):
        raise ValueError("reservation / settlement mismatch")
    by_id = {r["request_id"]:r for r in reservations}
    usage = Counter()
    for segment, report in ((1,original), (2,completed)):
        evidence = [r for r in report["turns"] if r["event"] == "turn"]
        rows = [r for r in charges if r["attempt"] == segment]
        if len(rows) != len(evidence):
            raise ValueError("turn count mismatch")
        for row, turn in zip(rows, evidence):
            reserve = by_id[row["request_id"]]
            if (row["status"] != "reported" or row["model"] != "deepseek-flash" or
                    row["total_tokens"] > reserve["reserved_tokens"] or
                    any(turn["usage"][k] != row[k] for k in ("prompt_tokens","completion_tokens","total_tokens"))):
                raise ValueError("usage mismatch")
            usage[segment] += row["total_tokens"]
    if usage != {1:11805,2:5167}:
        raise ValueError("unexpected pilot totals")

    events = d3.records("task-events")
    work = [e for e in events if e["task_id"]=="M1-10a-work"]
    review = [e for e in events if e["task_id"]=="M1-10a-review"]
    if (events_errors(work) or events_errors(review) or work[-1]["to"] != "accepted"
            or work[-1]["actor"]["id"] != "seat-aud-1" or len({r["card"] for r in work}) != 1):
        raise ValueError("invalid task chain")
    chain = [e for e in events if e["task_id"] in ("M1-10a-work", "M1-10a-review")]
    for snapshot, observed in ((original["events"], chain[:3]), (completed["events"], chain)):
        if len(snapshot) != len(observed) or any(
                saved != {k: current[k] for k in saved} for saved, current in zip(snapshot, observed)):
            raise ValueError("recorded event history differs")
    jobs = d3.records("dev-admissions")
    if len(jobs) != 2 or any(job["attempt"] != 2 for job in jobs):
        raise ValueError("unexpected development admissions")
    cases = completed["verified"]["cases"]
    if {r["dev_run_id"] for r in cases} != {r["dev_run_id"] for r in jobs}:
        raise ValueError("development IDs differ")
    for case in cases:
        verdict = json.loads(d3.get(case["verdict_digest"]))
        selection = json.loads(d3.get(case["selection_digest"]))
        if (verdict["status"] != "valid" or verdict["objective"] != case["objective"]
                or selection["selected_seq"] != verdict["candidate_seq"] or selection["outcome"] != "selected"):
            raise ValueError("published dev result differs")
    decision, = d3.records("task-decisions")
    if decision["review"]["attempt"] != 1 or decision["target"]["attempt"] != 2 or digest(decision) != work[-1]["evidence"]:
        raise ValueError("decision not bound to the approved reissue")
    return {"usage_by_attempt":dict(usage),"work_events":len(work),"review_events":len(review),
            "card_digest":work[0]["card"],"decision_digest":digest(decision),"status":work[-1]["to"]}


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--d3",type=Path,required=True)
    p.add_argument("--meter",type=Path,required=True)
    p.add_argument("--evidence",type=Path,required=True)
    a=p.parse_args()
    with view(a.d3/"l0") as d3, view(a.meter/"ledger") as meter:
        print(json.dumps(reconcile(d3,meter,*(json.loads((a.evidence/f"m1-10a-attempt{n}.json").read_bytes())
                                               for n in (1,2))),sort_keys=True))
