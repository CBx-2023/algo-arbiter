"""Local append-only streams with a durable publication intent and independent heads."""
from collections import defaultdict
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
STREAM = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
GENESIS = "sha256:" + "0" * 64
FORMAT = b"sapper-lab L0 ledger v1\n"


class IntegrityError(RuntimeError):
    """A previously durable object, log or checkpoint is inconsistent."""


def _hash(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _replace(path, data):
    with tempfile.NamedTemporaryFile(prefix=".pending-", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
        _sync_dir(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


def _check_stream(stream):
    if not isinstance(stream, str) or not STREAM.fullmatch(stream):
        raise ValueError("invalid stream name")


def _entry(stream, seq, key, obj, previous):
    entry = dict(stream=stream, seq=seq, key=key, object=obj, previous=previous)
    entry["hash"] = _hash(b"sapper-lab/ledger-entry/v1\0" + _encode(entry))
    return entry


class Ledger:
    def __init__(self, root):
        self.root = Path(root).absolute()
        if self.root.is_symlink():
            raise ValueError("L0 root must not be a symlink")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.root.stat().st_uid != os.getuid():
            raise PermissionError("L0 must belong to the current user")
        # Do not chmod an unrelated directory passed by mistake.
        if not (self.root / "FORMAT").is_file():
            allowed = {".lock", "objects", "streams", "catalog.sqlite3", "catalog.sqlite3-journal"}
            if any(p.name not in allowed and not p.name.startswith(".pending-") for p in self.root.iterdir()):
                raise ValueError("L0 initialization requires a dedicated directory")
        os.chmod(self.root, 0o700)
        self.objects = self.root / "objects"
        self.streams = self.root / "streams"
        self.catalog = self.root / "catalog.sqlite3"
        with self._lock():
            marker = self.root / "FORMAT"
            if marker.exists():
                if marker.read_bytes() != FORMAT or not self.catalog.is_file():
                    raise IntegrityError("missing or invalid catalog/format checkpoint")
                if not self.objects.is_dir() or not self.streams.is_dir():
                    raise IntegrityError("missing ledger directory")
            else:
                # Initialization interrupted before the marker may resume only on empty streams.
                allowed = {".lock", "objects", "streams", "catalog.sqlite3", "catalog.sqlite3-journal"}
                if any(p.name not in allowed and not p.name.startswith(".pending-") for p in self.root.iterdir()):
                    raise ValueError("L0 initialization requires a dedicated directory")
                if self.streams.exists() and any(self.streams.iterdir()):
                    raise IntegrityError("missing format marker on populated ledger")
                self.objects.mkdir(mode=0o700, exist_ok=True)
                self.streams.mkdir(mode=0o700, exist_ok=True)
                with self._db() as db:
                    db.executescript("""
                        CREATE TABLE IF NOT EXISTS heads(
                            stream TEXT PRIMARY KEY, seq INTEGER NOT NULL, hash TEXT NOT NULL, size INTEGER NOT NULL);
                        CREATE TABLE IF NOT EXISTS entries(
                            stream TEXT NOT NULL, key TEXT NOT NULL, seq INTEGER NOT NULL,
                            object TEXT NOT NULL, hash TEXT NOT NULL,
                            PRIMARY KEY(stream,key), UNIQUE(stream,seq));
                        CREATE TABLE IF NOT EXISTS pending(
                            stream TEXT PRIMARY KEY, offset INTEGER NOT NULL, suffix BLOB NOT NULL);
                    """)
                _replace(marker, FORMAT)
                _sync_dir(self.root.parent)
        self.recover()

    @contextmanager
    def _lock(self):
        fd = os.open(self.root / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.catalog)
        try:
            db.execute("PRAGMA synchronous=EXTRA")
            db.execute("PRAGMA fullfsync=ON")
            yield db
        except sqlite3.DatabaseError as exc:
            raise IntegrityError(f"invalid ledger catalog: {exc}") from exc
        finally:
            db.close()

    def _at(self, stage):
        """Private fault-injection seam, overridden only by crash tests."""

    def _write_suffix(self, file, data):
        file.write(data)

    def _put(self, data):
        if not isinstance(data, bytes):
            raise TypeError("put requires bytes")
        digest = _hash(data)
        path = self.objects / digest[7:]
        if path.exists():
            self.get(digest)
        else:
            _replace(path, data)
        return digest

    def put(self, data):
        with self._lock():
            return self._put(data)

    def get(self, digest):
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise ValueError("invalid object digest")
        try:
            data = (self.objects / digest[7:]).read_bytes()
        except FileNotFoundError as exc:
            raise IntegrityError(f"missing object {digest}") from exc
        if _hash(data) != digest:
            raise IntegrityError(f"corrupted object {digest}")
        return data

    def append(self, stream, record, key):
        """Return 'new', 'existing' or 'conflict'. Keys are scoped to one stream."""
        return self.append_batch([(stream, record, key)])[0]

    def append_batch(self, items):
        """All-or-none publication. A conflict aborts every item (all return 'conflict')."""
        prepared = []
        for stream, record, key in items:
            _check_stream(stream)
            if not isinstance(key, str) or not key:
                raise ValueError("key must be a nonempty string")
            if not isinstance(record, dict):
                raise TypeError("record must be a JSON object")
            data = _encode(record)
            if json.loads(data) != record:
                raise ValueError("record does not round-trip as JSON")
            prepared.append((stream, key, data))
        with self._lock(), self._db() as db:
            self._finish(db)
            statuses = []
            tails = defaultdict(bytearray)
            offsets = {}
            with db:
                for stream, key, data in prepared:
                    obj = _hash(data)
                    old = db.execute("SELECT object FROM entries WHERE stream=? AND key=?",
                                     (stream, key)).fetchone()
                    if old:
                        if old[0] != obj:
                            db.rollback()
                            return ["conflict"] * len(prepared)
                        self.get(obj)
                        statuses.append("existing")
                        continue
                    head = db.execute("SELECT seq,hash,size FROM heads WHERE stream=?", (stream,)).fetchone()
                    seq, prev, size = head or (0, GENESIS, 0)
                    if stream not in offsets:
                        path = self.streams / (stream + ".jsonl")
                        if (path.stat().st_size if path.is_file() else 0) != size:
                            raise IntegrityError(f"{stream}: length differs from committed head")
                        offsets[stream] = size
                    self._put(data)
                    self._at("object_durable")
                    entry = _entry(stream, seq+1, key, obj, prev)
                    line = _encode(entry) + b"\n"
                    tails[stream].extend(line)
                    db.execute("INSERT INTO entries VALUES(?,?,?,?,?)",(stream,key,seq+1,obj,entry["hash"]))
                    db.execute("INSERT OR REPLACE INTO heads VALUES(?,?,?,?)",
                               (stream,seq+1,entry["hash"],size+len(line)))
                    statuses.append("new")
                for stream, tail in tails.items():
                    db.execute("INSERT INTO pending VALUES(?,?,?)",(stream,offsets[stream],bytes(tail)))
            if tails:
                self._at("intent_committed")
                self._finish(db)
            return statuses

    def _finish(self, db):
        # Row insertion order follows batch order. Recovery is safe after any stream prefix.
        rows = db.execute("SELECT stream,offset,suffix FROM pending ORDER BY rowid").fetchall()
        for stream, offset, suffix in rows:
            _check_stream(stream)
            path = self.streams / (stream + ".jsonl")
            if not path.exists() and offset:
                raise IntegrityError(f"{stream}: missing previously committed stream")
            with path.open("a+b") as f:
                size = f.seek(0, os.SEEK_END)
                if not offset <= size <= offset + len(suffix):
                    raise IntegrityError(f"{stream}: invalid pending length")
                f.seek(offset)
                prefix = f.read()
                if not suffix.startswith(prefix):
                    raise IntegrityError(f"{stream}: pending bytes have been modified")
                self._write_suffix(f, suffix[len(prefix):])
                f.flush()
                os.fsync(f.fileno())
            _sync_dir(self.streams)
            self._at("stream_durable:" + stream)
        if rows:
            with db:
                db.execute("DELETE FROM pending")

    def _verify(self, db):
        heads = db.execute("SELECT stream,seq,hash,size FROM heads").fetchall()
        names = {s + ".jsonl" for s, *_ in heads}
        if names != {p.name for p in self.streams.iterdir()}:
            raise IntegrityError("stream files differ from committed heads")
        total = 0
        for stream, count, tip, size in heads:
            path = self.streams / (stream + ".jsonl")
            if path.stat().st_size != size:
                raise IntegrityError(f"{stream}: length differs from committed head")
            prev = GENESIS
            with path.open("rb") as f:
                for seq,key,obj,idx_hash in db.execute(
                        "SELECT seq,key,object,hash FROM entries WHERE stream=? ORDER BY seq",(stream,)):
                    entry = _entry(stream,seq,key,obj,prev)
                    if entry["hash"] != idx_hash or f.readline() != _encode(entry)+b"\n":
                        raise IntegrityError(f"{stream}: invalid record {seq}")
                    self.get(obj)
                    prev = idx_hash
                if f.read(1) or prev != tip:
                    raise IntegrityError(f"{stream}: invalid tail")
            actual = db.execute("SELECT count(*),max(seq) FROM entries WHERE stream=?", (stream,)).fetchone()
            if actual!=(count,count):
                raise IntegrityError(f"{stream}: index length differs from committed head")
            total += count
        if total != db.execute("SELECT count(*) FROM entries").fetchone()[0]:
            raise IntegrityError("orphaned index rows")
        return {s:n for s,n,*_ in heads}

    def recover(self):
        """Complete durable intents, then check all committed streams, indexes and objects."""
        with self._lock(), self._db() as db:
            self._finish(db)
            for directory in (self.root,self.objects):
                for tmp in directory.glob(".pending-*"):
                    tmp.unlink()
            return self._verify(db)

    def verify(self):
        with self._lock(), self._db() as db:
            self._finish(db)
            return self._verify(db)

    def records(self, stream):
        """Return a verified snapshot of the stream's JSON records in publication order."""
        _check_stream(stream)
        with self._lock(), self._db() as db:
            self._finish(db)
            self._verify(db)
            return [json.loads(self.get(obj)) for obj, in db.execute(
                "SELECT object FROM entries WHERE stream=? ORDER BY seq", (stream,))]
