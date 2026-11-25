"""Project referee notes from the ledger's note-outbox into a sapper fact graph, idempotently (WP10, revised WP9b).

The graph is working memory, not evidence. Per the design (§3) a note carries ONLY identity and the receipt
digest: run_id, attempt, candidate seq and the digest of the signed verdict. It never carries the status or the
objective; whoever needs a score reads the authoritative verdict from L0 by that digest.

Idempotency is decided by the TARGET GRAPH, not by the ledger: each fact carries a unique `lab.note_key`, and every
run scans the graph and writes exactly the notes that are missing there. So a crash between the graph write and the
ledger record heals on the next run, and projecting the same L0 into a different or restored-empty graph rebuilds
all notes. `note-published` is an audit log keyed by (graph identity, note key). A note already in the graph whose
identity fields differ from the outbox, or a key present more than once, is reported as a ProjectionError instead
of being silently trusted. One writer per target graph at a time (flock on the graph directory), then per L0.
"""
import fcntl, hashlib, importlib.util, json, os
from contextlib import contextmanager
from pathlib import Path

SAPPER = Path(__file__).resolve().parents[2] / "deps" / "sapper" / "lib" / "sapper.py"
CREATOR = "lab-referee"


class ProjectionError(RuntimeError):
    pass


def load_sapper(path: Path = SAPPER):
    spec = importlib.util.spec_from_file_location("sapper_pinned", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def note_key(note):
    return f"{note['run_id']}/{note['attempt']}/{note['candidate_seq']}/{note['verdict']}"


def note_data(note):
    return {"lab.note_key": note_key(note), "lab.run_id": note["run_id"], "lab.attempt": note["attempt"],
            "lab.seq": note["candidate_seq"], "lab.verdict": note["verdict"]}


def graph_identity(store):
    """Identity of one graph instance, without writing anything into the graph: its resolved root, its project record,
    and the identity of its facts directory (inode + creation time at sub-second resolution), which `init` creates
    once and sapper never replaces (project.json itself is atomically replaced on every write, so it cannot serve). A graph re-created
    at the same path, even within the same second, gets a new identity; a graph restored by copying files is a new
    physical instance and is re-logged in full (the scan, not this id, decides what is missing). Earlier drafts used
    only the project's created_at, which has one-second resolution and collided."""
    proj = json.loads(Path(store.project_file).read_text())
    st = os.stat(Path(store.facts_dir), follow_symlinks=False)     # created once by `init`, never replaced
    born = getattr(st, "st_birthtime", None)
    born_ns = int(born * 1_000_000_000) if born is not None else st.st_ctime_ns
    basis = json.dumps({"root": str(Path(store.root).resolve()), "created_at": proj.get("created_at"), "origin": proj.get("origin"),
                        "inode": st.st_ino, "born_ns": born_ns}, sort_keys=True)
    return "graph-" + hashlib.sha256(basis.encode()).hexdigest()[:16]


@contextmanager
def _single_writer(l0_root: Path, graph_root: Path):
    """Serialize projections per target graph (flock on the graph directory itself, so two L0 copies cannot race on
    one graph), then per L0 (its note-published log). Lock order is always graph, then L0."""
    gfd = os.open(Path(graph_root), os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(gfd, fcntl.LOCK_EX)
        with open(Path(l0_root) / "notes.lock", "a+") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
    finally:
        fcntl.flock(gfd, fcntl.LOCK_UN); os.close(gfd)


def note_description(note):
    return f"verdict receipt {note['verdict']} for {note['run_id']} attempt {note['attempt']} seq {note['candidate_seq']}"


def _clean(fact, want, description):
    """True only for an exact identity-only note written by the referee projection: kind, creator, description and data
    exactly as the projection writes them, and no title, doc or source intent. Anything else (a restored legacy note,
    a score in any text field, a spoofed creator) is not clean. Only `id` and `created_at` are free."""
    data = fact.get("data") or {}
    return (fact.get("kind") == "note" and fact.get("creator") == CREATOR and fact.get("description") == description
            and fact.get("title") is None and fact.get("doc") is None and fact.get("source_intent") is None
            and set(data) == set(want) and all(str(data[k]) == str(v) for k, v in want.items()))


def publish_notes(ledger, l0_root, store_root, sapper=None, _crash_after_fact=None):
    """Returns (written, already_present). `_crash_after_fact` is a test hook: raise after the fact for this key."""
    sap = sapper or load_sapper()
    store = sap.Store(Path(store_root))
    store.require()
    written = present = 0
    with _single_writer(l0_root, store_root):
        gid = graph_identity(store)
        in_graph = {}
        for f in store.list_facts():
            k = (f.get("data") or {}).get("lab.note_key")
            if f.get("kind") == "note" and k:
                in_graph.setdefault(k, []).append(f)
        logged = {r["key"] for r in ledger.records("note-published")}
        for note in ledger.records("note-outbox"):
            key, want = note_key(note), note_data(note)
            facts = in_graph.get(key, [])
            if len(facts) > 1:
                raise ProjectionError(f"note {key} appears {len(facts)} times in graph {gid}")
            if facts:
                if not _clean(facts[0], want, note_description(note)):
                    raise ProjectionError(f"note {key} in graph {gid} is not a clean identity-only projection of the ledger "
                                          "(legacy or altered note); rebuild the projection into a fresh graph from L0")
                fid = facts[0]["id"]; present += 1
            else:
                fact = store.add_fact(description=note_description(note), creator=CREATOR, kind="note", data=want)
                fid = fact["id"]; in_graph[key] = [fact]; written += 1
                if _crash_after_fact == key:
                    raise RuntimeError("injected crash after add_fact, before the ledger record")
            log_key = f"{gid}/{key}"
            if log_key not in logged:
                ledger.append("note-published", {"key": log_key, "graph": gid, "note": key, "fact": fid}, log_key)
                logged.add(log_key)
    return written, present
