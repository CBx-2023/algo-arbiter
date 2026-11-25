"""Publish referee notes from the ledger's note-outbox into a sapper fact graph, idempotently (WP10).

The graph is working memory, not evidence: a note carries only run/attempt/seq, the verdict digest, status and
objective. Idempotency does not rely on sapper (add_fact always allocates a new ID): each fact carries a unique
`lab.note_key`; before writing, the graph is scanned for that key; after writing, the ledger records it in
`note-published`. A crash between the two steps is healed on the next run by the scan. One writer at a time
(fcntl lock in L0).
"""
import fcntl, importlib.util
from contextlib import contextmanager
from pathlib import Path

SAPPER = Path(__file__).resolve().parents[2] / "deps" / "sapper" / "lib" / "sapper.py"
CREATOR = "lab-referee"


def load_sapper(path: Path = SAPPER):
    spec = importlib.util.spec_from_file_location("sapper_pinned", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def note_key(note):
    return f"{note['run_id']}/{note['attempt']}/{note['candidate_seq']}/{note['verdict']}"


@contextmanager
def _single_writer(l0_root: Path):
    with open(Path(l0_root) / "notes.lock", "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def publish_notes(ledger, l0_root, store_root, sapper=None, _crash_after_fact=None):
    """Returns (written, already_present). `_crash_after_fact` is a test hook: raise after the fact for this key."""
    sap = sapper or load_sapper()
    store = sap.Store(Path(store_root))
    store.require()
    written = present = 0
    with _single_writer(l0_root):
        done = {r["key"] for r in ledger.records("note-published")}
        in_graph = {}
        for f in store.list_facts():
            k = (f.get("data") or {}).get("lab.note_key")
            if f.get("kind") == "note" and k:
                in_graph[k] = f["id"]
        for note in ledger.records("note-outbox"):
            key = note_key(note)
            if key in done:
                present += 1
                continue
            fid = in_graph.get(key)
            if fid is None:
                fact = store.add_fact(
                    description=f"verdict {note['status']} objective {note['objective']} for {note['run_id']} attempt {note['attempt']} seq {note['candidate_seq']}",
                    creator=CREATOR, kind="note",
                    data={"lab.note_key": key, "lab.run_id": note["run_id"], "lab.attempt": note["attempt"],
                          "lab.seq": note["candidate_seq"], "lab.verdict": note["verdict"], "lab.status": note["status"],
                          "lab.objective": "" if note["objective"] is None else note["objective"]})
                fid = fact["id"]; in_graph[key] = fid; written += 1
                if _crash_after_fact == key:
                    raise RuntimeError("injected crash after add_fact, before the ledger record")
            else:
                present += 1
            ledger.append("note-published", {"key": key, "fact": fid}, key)
            done.add(key)
    return written, present
