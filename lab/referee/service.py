"""Trusted referee service (WP9, revised in WP9b after the independent review R-WP9).

Wraps the FROZEN reference judge (spec/schema-v3/ding_m0_ref.py, the single source of judging semantics) with
what production needs:

* inputs come from the AUTHORITATIVE L0 records, never only from the caller: the sealed manifest (stream
  `manifests`, one per run/attempt, naming this checker), the Runner's receipt (stream `receipts`), the close record
  (stream `attempt-close`) and the selection rule sealed in the manifest's protocol. Caller-supplied copies are
  accepted only if they are identical to those records;
* candidate bytes come only from the ledger's content store; the byte limit is the sealed protocol's
  `max_candidate_bytes` (min'd with the instance byte bound and 32 MiB, never changeable by a caller) and is
  enforced BEFORE reading the whole object;
* every verdict is signed and then schema-checked; nothing is returned or published unless the check passes;
* the signing identity (key + key_id) lives in L0, is created once under a lock, and is re-opened only if it is
  complete and private: an incomplete or foreign identity stops signing instead of silently rotating the key;
* verdict + note-outbox are published atomically and idempotently; selection binds receipts to verdicts first.

Production entry points: `judge_capture(run_id, attempt, capture_id)` and `select_attempt(run_id, attempt)`.
`judge_receipt` / `select_and_publish` keep their signatures but enforce the same authority checks.
"""
import errno, fcntl, hashlib, hmac, importlib.util, os, re, secrets, stat
from pathlib import Path

from lab.ledger import Ledger

SPEC = Path(__file__).resolve().parents[2] / "spec" / "schema-v3"
KEY_BYTES = 32
KEY_ID = re.compile(r"referee-[0-9a-f]{12}\Z")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")


class RefereeError(RuntimeError):
    pass


class BindingError(RefereeError):
    pass


def _load_reference(spec_dir: Path):
    spec = importlib.util.spec_from_file_location("ding_m0_ref_frozen", spec_dir / "ding_m0_ref.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------------------------- signing identity
def _read_private(dir_fd: int, name: str, max_bytes: int) -> bytes:
    """Read a small private regular file owned by us, without following symlinks."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise RefereeError(f"signing identity file {name} must be a private regular file owned by this user")
        if st.st_size > max_bytes:
            raise RefereeError(f"signing identity file {name} is too large")
        return os.read(fd, max_bytes + 1)
    finally:
        os.close(fd)


def _write_private(dir_fd: int, name: str, data: bytes) -> None:
    tmp = f".{name}.{secrets.token_hex(4)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    try:
        os.write(fd, data); os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)


def _open_lock(dfd: int) -> int:
    # macOS occasionally returns ENOENT from a concurrent O_CREAT of the same new name; the retry is bounded.
    for _ in range(100):
        try:
            return os.open(".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
        except FileNotFoundError:
            continue
    raise RefereeError("cannot create the signing-identity lock")


def load_or_create_key(l0_root: Path, used_key_ids=()):
    """Signing identity in <L0>/keys/: referee.key (32 random bytes, 0600) + referee.key_id. Returns (key_id, key).

    Creation is serialized by a lock and ordered so that the key appears LAST: until referee.key exists nothing can
    have been signed, so a crash before that point is safely completed by the next start. Once the key exists, the
    pair is only ever re-opened; anything incomplete, short, foreign-owned or readable by others raises.

    `used_key_ids` is the signing history (key_ids found on published verdicts). A marker `referee.initialized` is
    written once the identity is complete. A missing key is a safe-to-complete first start ONLY when there is neither
    a marker nor any signing history; otherwise the identity was in use and is lost, and the referee stops (restore
    the backup, keep the key_id). An identity whose key_id is absent from a non-empty history is refused too."""
    kdir = Path(l0_root) / "keys"
    kdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    dfd = os.open(kdir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(dfd)
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise RefereeError(f"{kdir} must be a private directory owned by this user (0700)")
        lfd = _open_lock(dfd)
        try:
            fcntl.flock(lfd, fcntl.LOCK_EX)
            try:
                os.stat("referee.key", dir_fd=dfd, follow_symlinks=False)
                exists = True
            except FileNotFoundError:
                exists = False
            used = set(used_key_ids)
            try:
                os.stat("referee.initialized", dir_fd=dfd, follow_symlinks=False)
                initialized = True
            except FileNotFoundError:
                initialized = False
            if not exists:
                if initialized or used:
                    raise RefereeError("the signing identity of this L0 was in use and its key is missing; restore the "
                                       "matching backup (same key_id). A new identity is never created over a history.")
                _write_private(dfd, "referee.key_id", ("referee-" + secrets.token_hex(6) + "\n").encode())
                _write_private(dfd, "referee.key", secrets.token_bytes(KEY_BYTES))
                os.fsync(dfd)
            key = _read_private(dfd, "referee.key", KEY_BYTES)
            try:
                kid = _read_private(dfd, "referee.key_id", 64).decode("ascii").strip()
            except (FileNotFoundError, UnicodeDecodeError) as exc:
                raise RefereeError("signing identity is incomplete (key without a valid key_id); restore it from backup") from exc
            if len(key) != KEY_BYTES or not KEY_ID.match(kid):
                raise RefereeError("signing identity is incomplete or malformed; restore it from backup, do not rotate silently")
            if used and kid not in used:
                raise RefereeError(f"identity {kid} does not match this L0's signing history {sorted(used)}; restore the matching backup")
            if not initialized:
                _write_private(dfd, "referee.initialized", kid.encode() + b"\n"); os.fsync(dfd)
            return kid, key
        finally:
            fcntl.flock(lfd, fcntl.LOCK_UN); os.close(lfd)
    finally:
        os.close(dfd)


DEFAULT_SIGNER = "referee-m0"


def pin_signer(l0_root: Path, requested=None, used_signers=()):
    """The signer name is part of the signing identity: it is pinned in <L0>/keys/referee.signer on first use and can
    never change afterwards (a different name would make every published verdict fail verification and brick
    selection). An L0 created before pinning adopts its history's single signer (or the default if it has none)."""
    kdir = Path(l0_root) / "keys"
    dfd = os.open(kdir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        lfd = _open_lock(dfd)
        try:
            fcntl.flock(lfd, fcntl.LOCK_EX)
            used = set(used_signers)
            try:
                pinned = _read_private(dfd, "referee.signer", 128).decode("ascii").strip()
            except FileNotFoundError:
                if len(used) > 1:
                    raise RefereeError(f"this L0's history carries several signers {sorted(used)}; restore the pinned identity")
                pinned = next(iter(used)) if used else (requested or DEFAULT_SIGNER)
                _write_private(dfd, "referee.signer", (pinned + "\n").encode()); os.fsync(dfd)
            if requested is not None and requested != pinned:
                raise RefereeError(f"this L0's referee identity is pinned to signer {pinned!r}; refusing {requested!r}")
            if used and used != {pinned}:
                raise RefereeError(f"pinned signer {pinned!r} does not match the signing history {sorted(used)}")
            return pinned
        finally:
            fcntl.flock(lfd, fcntl.LOCK_UN); os.close(lfd)
    finally:
        os.close(dfd)


class Referee:
    def __init__(self, l0_root, spec_dir: Path = SPEC, signer=None):
        self.l0 = Path(l0_root)
        self.ledger = Ledger(self.l0 / "ledger")
        self.ref = _load_reference(spec_dir)
        self.V = self.ref.load_validators(spec_dir / "schemas")
        self.checker = "sha256:" + hashlib.sha256((spec_dir / "ding_m0_ref.py").read_bytes()).hexdigest()
        history = [v.get("receipt") or {} for v in self.ledger.records("verdicts")]
        used = {r.get("key_id") for r in history} - {None}
        self.key_id, self._key = load_or_create_key(self.l0, used)
        self.signer = pin_signer(self.l0, signer, {r.get("signer") for r in history} - {None})

    # ------------------------------------------------------------------ signing
    def _sign(self, verdict):
        verdict["receipt"] = {"alg": "HMAC-SHA256", "key_id": self.key_id, "signer": self.signer,
                              "covers": "jcs(verdict with receipt.sig removed)", "sig": ""}
        verdict["receipt"]["sig"] = hmac.new(self._key, self.ref.signing_bytes(verdict), hashlib.sha256).hexdigest()
        return verdict

    def verify_signature(self, verdict):
        r = verdict.get("receipt") or {}
        if r.get("key_id") != self.key_id or r.get("signer") != self.signer:
            return False
        want = hmac.new(self._key, self.ref.signing_bytes(verdict), hashlib.sha256).hexdigest()
        return hmac.compare_digest(want, r.get("sig", ""))

    # ------------------------------------------------------------------ authoritative records
    def _where(self, stream, **match):
        return [r for r in self.ledger.records(stream) if all(r.get(k) == v for k, v in match.items())]

    def sealed_manifest(self, run_id, attempt):
        found = self._where("manifests", run_id=run_id, attempt=attempt)
        if len(found) != 1:
            raise RefereeError(f"{run_id}/{attempt}: expected exactly one sealed manifest, found {len(found)}")
        m = found[0]
        if m.get("checker") != self.checker:
            raise RefereeError(f"{run_id}/{attempt}: the sealed manifest names checker {m.get('checker')}, this referee is {self.checker}")
        return m

    def protocol_of(self, manifest):
        p = manifest.get("protocol")
        if isinstance(p, str):                                  # sealed by digest: the bytes must be in the CAS
            p = self.ref.strict_loads(self.ledger.get(p))
        if not isinstance(p, dict) or "selection" not in p or "max_candidate_bytes" not in p:
            raise RefereeError("the sealed manifest carries no usable protocol")
        return p

    def _sealed_and_matching(self, manifest, run_id, attempt):
        sealed = self.sealed_manifest(run_id, attempt)
        if manifest is not None and self.ref.digest(manifest) != self.ref.digest(sealed):
            raise RefereeError(f"{run_id}/{attempt}: the given manifest is not the sealed manifest")
        return sealed

    def authoritative_receipt(self, run_id, attempt, seq=None, capture_id=None):
        match = {"run_id": run_id, "attempt": attempt}
        if seq is not None:
            match["seq"] = seq
        if capture_id is not None:
            match["capture_id"] = capture_id
        found = self._where("receipts", **match)
        if len(found) != 1:
            raise RefereeError(f"{run_id}/{attempt}: expected one Runner receipt for {match}, found {len(found)}")
        r = found[0]
        errs = list(self.V["lab/candidate-receipt@3"].iter_errors(r))
        if errs:
            raise RefereeError("the stored receipt is not a valid candidate-receipt@3: " + errs[0].message)
        return r

    # ------------------------------------------------------------------ candidate bytes, limit enforced before reading
    def _candidate_bytes(self, digest, declared, limit):
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            raise RefereeError("bad candidate digest")
        path = self.ledger.objects / digest[7:]
        try:
            size = os.stat(path, follow_symlinks=False).st_size
        except FileNotFoundError as exc:
            raise RefereeError(f"candidate {digest} is not in the content store") from exc
        if size != declared:
            raise RefereeError("stored candidate size differs from the receipt")
        if limit is not None and size > limit:
            with open(path, "rb") as fh:                       # over the limit: the verdict is R.bytes either way;
                return fh.read(limit + 1)                      # never read more than limit + 1 bytes
        return self.ledger.get(digest)                         # within the limit: full integrity-checked read

    # ------------------------------------------------------------------ judging
    def judge_capture(self, run_id, attempt, capture_id):
        """Production entry: everything is read from L0 by identity. Returns a signed (unpublished) verdict@3."""
        sealed = self.sealed_manifest(run_id, attempt)
        receipt = self.authoritative_receipt(run_id, attempt, capture_id=capture_id)
        instance = self.ref.strict_loads(self.ledger.get(sealed["instance"]))
        rules = self.ref.strict_loads(self.ledger.get(sealed["rules"]))
        return self.judge_receipt(instance, rules, receipt, sealed)

    def judge_receipt(self, instance, rules, receipt, manifest):
        """Judge one accepted receipt. The receipt and manifest must be identical to the L0 records. The byte limit is
        fixed by the sealed inputs alone (frozen §11: min(instance byte bound, sealed protocol limit, 32 MiB)); a caller
        cannot change it, so one sealed manifest + one checker + one receipt yields exactly one publishable verdict."""
        if receipt.get("status") != "accepted":
            raise RefereeError(f"receipt seq {receipt.get('seq')} is {receipt.get('status')}, only accepted receipts are judged")
        sealed = self._sealed_and_matching(manifest, receipt.get("run_id"), receipt.get("attempt"))
        stored = self.authoritative_receipt(receipt["run_id"], receipt["attempt"], seq=receipt.get("seq"))
        if stored != receipt:
            raise RefereeError(f"receipt seq {receipt.get('seq')} differs from the Runner's stored receipt")
        if self.ref.digest(instance) != sealed["instance"] or self.ref.digest(rules) != sealed["rules"]:
            raise RefereeError("instance/rules do not match the sealed manifest")
        sealed_limit = self.protocol_of(sealed)["max_candidate_bytes"]
        limit = min(self.ref.byte_bound(instance), self.ref.ABS_CAP, sealed_limit)
        raw = self._candidate_bytes(stored["raw_sha256"], stored["bytes"], limit)
        out = self.ref.judge(instance, rules, raw, self.V, sealed_limit)
        canonical = None
        if out["status"] != "resource_limit":                  # canonical digest only for structurally valid schedules
            try:
                s = self.ref.strict_loads(raw)
                if not list(self.V["fsp-bpm-lb-t/schedule@3"].iter_errors(s)):
                    canonical = self.ref.digest(self.ref.canonical_schedule(s))
            except self.ref.Reject:
                canonical = None
        v = {"schema": "lab/verdict@3", "run_id": stored["run_id"], "attempt": stored["attempt"], "candidate_seq": stored["seq"],
             "manifest": self.ref.digest(sealed), "instance": sealed["instance"], "rules": sealed["rules"], "checker": self.checker,
             "schedule_raw": stored["raw_sha256"], "schedule_canonical": canonical, "status": out["status"], "objective": out["objective"],
             "claimed_objective": out["claimed_objective"], "objective_matches_claim": out["objective_matches_claim"],
             "violations": out["violations"]}
        self._sign(v)
        errs = list(self.V["lab/verdict@3"].iter_errors(v))      # nothing leaves the service unless this passes
        if errs:
            raise RefereeError("verdict failed verdict@3 preflight: " + errs[0].message)
        return v

    def verdict_key(self, v):
        return f"{v['run_id']}/{v['attempt']}/{v['candidate_seq']}/{v['checker']}"

    def publish_verdict(self, v):
        """Atomically publish the verdict and its note-outbox entry. Returns the ledger statuses."""
        if not self.verify_signature(v):
            raise RefereeError("refusing to publish a verdict this referee did not sign")
        stored = self.authoritative_receipt(v["run_id"], v["attempt"], seq=v["candidate_seq"])
        if stored["status"] != "accepted" or stored["raw_sha256"] != v["schedule_raw"]:
            raise RefereeError("the verdict does not belong to an accepted Runner receipt")
        if v["manifest"] != self.ref.digest(self.sealed_manifest(v["run_id"], v["attempt"])):
            raise RefereeError("the verdict does not name the sealed manifest")
        key = self.verdict_key(v)
        note = {"kind": "verdict", "run_id": v["run_id"], "attempt": v["attempt"], "candidate_seq": v["candidate_seq"],
                "verdict": self.ref.digest(v)}
        return self.ledger.append_batch([("verdicts", v, key), ("note-outbox", note, "note/" + key)])

    def published_verdicts(self, run_id, attempt):
        out = {}
        for v in self.ledger.records("verdicts"):
            if v["run_id"] == run_id and v["attempt"] == attempt and v["checker"] == self.checker:
                if not self.verify_signature(v):
                    raise RefereeError(f"published verdict {run_id}/{attempt}/{v['candidate_seq']} fails signature check")
                out[v["candidate_seq"]] = v
        return out

    # ------------------------------------------------------------------ selection
    def select_attempt(self, run_id, attempt):
        """Production entry: select from the sealed rule, the stored close record and the complete receipt set."""
        sealed = self.sealed_manifest(run_id, attempt)
        closes = self._where("attempt-close", run_id=run_id, attempt=attempt)
        if len(closes) != 1:
            raise RefereeError(f"{run_id}/{attempt}: no unique close record yet ({len(closes)}); selection must wait")
        receipts = sorted(self._where("receipts", run_id=run_id, attempt=attempt), key=lambda r: r["seq"])
        return self.select_and_publish(receipts, closes[0], sealed, self.protocol_of(sealed)["selection"])

    def select_and_publish(self, receipts, close_rec, manifest, rule):
        """Returns (selection, "new"|"existing"). Raises if any input differs from L0 or a different selection exists."""
        run_id, attempt = close_rec.get("run_id"), close_rec.get("attempt")
        sealed = self._sealed_and_matching(manifest, run_id, attempt)
        sealed_rule = self.protocol_of(sealed)["selection"]
        if rule != sealed_rule:
            raise RefereeError(f"selection rule {rule!r} differs from the sealed rule {sealed_rule!r}")
        closes = self._where("attempt-close", run_id=run_id, attempt=attempt)
        if len(closes) != 1 or closes[0] != close_rec:
            raise RefereeError(f"{run_id}/{attempt}: the close record is not the stored one")
        stored = sorted(self._where("receipts", run_id=run_id, attempt=attempt), key=lambda r: r["seq"])
        if sorted(receipts, key=lambda r: r.get("seq", 0)) != stored:
            raise BindingError(f"{run_id}/{attempt}: the receipt set differs from the Runner's stored receipts")
        verdicts = self.published_verdicts(run_id, attempt)
        sel, prob = self.ref.select(stored, verdicts, rule, close_rec, self.ref.digest(sealed), self.checker)
        if prob:
            raise BindingError("; ".join(prob))
        errs = list(self.V["lab/selection@2"].iter_errors(sel))
        if errs:
            raise RefereeError("selection failed selection@2 preflight: " + errs[0].message)
        status = self.ledger.append("selections", sel, f"{run_id}/{attempt}/{self.checker}")
        if status == "conflict":
            raise RefereeError(f"{run_id}/{attempt}: a different selection is already published; this one was NOT published")
        return sel, status
