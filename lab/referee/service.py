"""Trusted referee service (WP9).

Wraps the FROZEN reference judge (spec/schema-v3/ding_m0_ref.py, the single source of judging semantics) with
what production needs: candidate bytes come only from the ledger's content store, the judge runs with the
effective byte limit, every verdict is schema-checked before it is signed, signing keys live in L0 (0600),
verdict + note-outbox are published atomically and idempotently, and selection binds receipts to verdicts first.
"""
import hashlib, hmac, importlib.util, json, os, secrets
from pathlib import Path

from lab.ledger import Ledger

SPEC = Path(__file__).resolve().parents[2] / "spec" / "schema-v3"


class RefereeError(RuntimeError):
    pass


class BindingError(RefereeError):
    pass


def _load_reference(spec_dir: Path):
    spec = importlib.util.spec_from_file_location("ding_m0_ref_frozen", spec_dir / "ding_m0_ref.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_or_create_key(l0_root: Path):
    """Signing key in <L0>/keys/referee.key (32 random bytes, 0600). Returns (key_id, key)."""
    kdir = Path(l0_root) / "keys"
    kdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    kfile, idfile = kdir / "referee.key", kdir / "referee.key_id"
    if not kfile.exists():
        fd = os.open(kfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(secrets.token_bytes(32)); f.flush(); os.fsync(f.fileno())
        idfile.write_text("referee-" + secrets.token_hex(6) + "\n")
    if kfile.stat().st_mode & 0o077:
        raise RefereeError(f"{kfile} must not be readable by group/other")
    return idfile.read_text().strip(), kfile.read_bytes()


class Referee:
    def __init__(self, l0_root, spec_dir: Path = SPEC, signer: str = "referee-m0"):
        self.l0 = Path(l0_root)
        self.ledger = Ledger(self.l0 / "ledger")
        self.ref = _load_reference(spec_dir)
        self.V = self.ref.load_validators(spec_dir / "schemas")
        self.checker = "sha256:" + hashlib.sha256((spec_dir / "ding_m0_ref.py").read_bytes()).hexdigest()
        self.key_id, self._key = load_or_create_key(self.l0)
        self.signer = signer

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

    # ------------------------------------------------------------------ judging
    def judge_receipt(self, instance, rules, receipt, manifest, max_candidate_bytes=None):
        """manifest: dict with at least run_id, attempt, instance, rules (digests). Returns a signed verdict@3."""
        if receipt.get("status") != "accepted":
            raise RefereeError(f"receipt seq {receipt.get('seq')} is {receipt.get('status')}, only accepted receipts are judged")
        for k in ("run_id", "attempt"):
            if receipt[k] != manifest[k]:
                raise RefereeError(f"receipt {k} {receipt[k]!r} does not match manifest {manifest[k]!r}")
        if self.ref.digest(instance) != manifest["instance"] or self.ref.digest(rules) != manifest["rules"]:
            raise RefereeError("instance/rules do not match the sealed manifest")
        raw = self.ledger.get(receipt["raw_sha256"])          # integrity-checked bytes from the content store
        if len(raw) != receipt["bytes"]:
            raise RefereeError("stored candidate size differs from the receipt")
        out = self.ref.judge(instance, rules, raw, self.V, max_candidate_bytes)
        canonical = None
        if out["status"] not in ("resource_limit",):
            try:
                s = self.ref.strict_loads(raw)
                if not list(self.V["fsp-bpm-lb-t/schedule@3"].iter_errors(s)):
                    canonical = self.ref.digest(self.ref.canonical_schedule(s))
            except self.ref.Reject:
                canonical = None
        v = {"schema": "lab/verdict@3", "run_id": receipt["run_id"], "attempt": receipt["attempt"], "candidate_seq": receipt["seq"],
             "manifest": self.ref.digest(manifest), "instance": manifest["instance"], "rules": manifest["rules"], "checker": self.checker,
             "schedule_raw": receipt["raw_sha256"], "schedule_canonical": canonical, "status": out["status"], "objective": out["objective"],
             "claimed_objective": out["claimed_objective"], "objective_matches_claim": out["objective_matches_claim"],
             "violations": out["violations"]}
        self._sign(v)
        errs = list(self.V["lab/verdict@3"].iter_errors(v))      # publication preflight: never sign-and-ship an invalid record
        if errs:
            raise RefereeError("verdict failed verdict@3 preflight: " + errs[0].message)
        return v

    def verdict_key(self, v):
        return f"{v['run_id']}/{v['attempt']}/{v['candidate_seq']}/{v['checker']}"

    def publish_verdict(self, v):
        """Atomically publish the verdict and its note-outbox entry. Returns the ledger statuses."""
        if not self.verify_signature(v):
            raise RefereeError("refusing to publish a verdict this referee did not sign")
        key = self.verdict_key(v)
        note = {"kind": "verdict", "run_id": v["run_id"], "attempt": v["attempt"], "candidate_seq": v["candidate_seq"],
                "verdict": self.ref.digest(v), "status": v["status"], "objective": v["objective"]}
        return self.ledger.append_batch([("verdicts", v, key), ("note-outbox", note, "note/" + key)])

    def published_verdicts(self, run_id, attempt):
        return {v["candidate_seq"]: v for v in self.ledger.records("verdicts")
                if v["run_id"] == run_id and v["attempt"] == attempt and v["checker"] == self.checker}

    # ------------------------------------------------------------------ selection
    def select_and_publish(self, receipts, close_rec, manifest, rule):
        verdicts = self.published_verdicts(close_rec["run_id"], close_rec["attempt"])
        sel, prob = self.ref.select(receipts, verdicts, rule, close_rec, self.ref.digest(manifest), self.checker)
        if prob:
            raise BindingError("; ".join(prob))
        errs = list(self.V["lab/selection@2"].iter_errors(sel))
        if errs:
            raise RefereeError("selection failed selection@2 preflight: " + errs[0].message)
        return sel, self.ledger.append("selections", sel, f"{close_rec['run_id']}/{close_rec['attempt']}/{self.checker}")
