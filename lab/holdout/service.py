"""Durable, owner-only holdout lifecycle. Salt bytes never enter a WP1 object."""
import hashlib
import hmac
import json
from pathlib import Path
import re
import time

from lab.ledger import IntegrityError, Ledger
from lab.runner import Runner
from packages.scheduling.generator.spec import canonical_digest as digest, canonical_jcs as encode

from .derivation import CollisionError, derive_batch, freeze_plan
from .storage import export_release, private_root, read_salt, salt_path, study_lock

PREREG = "lab/holdout-preregistration@1"
RELEASE = "lab/retired-holdout@1"
ID = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}\Z")


class HoldoutError(ValueError):
    """Safe lifecycle refusal; messages must not contain salts or hidden identifiers."""


def sha(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def now_ms():
    return time.time_ns() // 1_000_000


class Holdout:
    def __init__(self, l0):
        self.root = private_root(l0)
        self.ledger = Ledger(self.root / "ledger")

    def salt_path(self, study):
        return salt_path(self.root, study)

    def runner_path(self, study):
        if not isinstance(study, str) or not ID.fullmatch(study):
            raise HoldoutError("invalid study identifier")
        return self.root / "holdout-runners" / hashlib.sha256(study.encode()).hexdigest()

    def _record(self, stream, study, *, required=False):
        matches = [r for r in self.ledger.records(stream) if r["study"] == study]
        if len(matches) > 1:
            raise IntegrityError("duplicate holdout state")
        if not matches and required:
            raise HoldoutError("required lifecycle stage not reached")
        return matches[0] if matches else None

    def _append(self, stream, record):
        if self.ledger.append(stream, record, record["study"]) == "conflict":
            raise HoldoutError("immutable study record conflicts")

    def _salt(self, preregistration):
        secret = read_salt(self.root, preregistration["study"])
        if not hmac.compare_digest(sha(secret), preregistration["commitment"]):
            raise IntegrityError("salt differs from published commitment")
        return secret

    def preregister(self, study, claim, plan):
        if not isinstance(claim, str) or not claim.strip():
            raise HoldoutError("a claim is required")
        with study_lock(self.root, study):
            # Persist the public parameters first: a crash before publishing the
            # commitment cannot make this identifier available for a different plan.
            intent = {"study": study, "claim": claim, "plan": freeze_plan(plan)}
            self._append("holdout-intents", intent)
            prereg = self._record("holdout-preregistrations", study)
            if prereg is None:
                secret = read_salt(self.root, study, create=True)
                prereg = {"schema": PREREG, **intent, "commitment": sha(secret)}
                self._append("holdout-preregistrations", prereg)
            else:
                self._salt(prereg)
            return {"study": study, "preregistration": digest(prereg), "commitment": prereg["commitment"]}

    def approve(self, study, action, target, approval_id, expires_ms):
        """The trusted local operator records Claude's decision under D-006."""
        if action not in ("derive", "reveal") or not isinstance(approval_id, str) or not ID.fullmatch(approval_id):
            raise HoldoutError("invalid approval action or identifier")
        if type(expires_ms) is not int or not 0 < expires_ms <= 2**53 - 1:
            raise HoldoutError("invalid approval expiry")
        with study_lock(self.root, study):
            stage = "holdout-preregistrations" if action == "derive" else "holdout-closures"
            obj = self._record(stage, study, required=True)
            if digest(obj) != target:
                raise HoldoutError("approval does not name the current immutable object")
            record = {"id": approval_id, "subject":"Claude，依 D-006", "decision":"D-006",
                      "object": target, "scope":{"action":"holdout."+action, "study":study},
                      "expires_utc_ms":expires_ms}
            existing = next((r for r in self.ledger.records("approvals") if r["id"] == approval_id), None)
            if existing:
                if any(existing.get(k) != v for k,v in record.items()):
                    raise HoldoutError("approval identifier already bound")
                record = existing
            else:
                record["issued_utc_ms"] = now_ms()
                if expires_ms <= record["issued_utc_ms"]:
                    raise HoldoutError("approval is already expired")
                if self.ledger.append("approvals", record, approval_id) != "new":
                    raise HoldoutError("approval identifier conflict")
            return {"study":study, "approval":digest(record)}

    def _approval(self, action, study, target):
        at = now_ms()
        for a in reversed(self.ledger.records("approvals")):
            if (a.get("decision") == "D-006" and a.get("subject") == "Claude，依 D-006"
                    and a.get("object") == target and a.get("scope") == {"action":"holdout."+action, "study":study}
                    and a["issued_utc_ms"] <= at < a["expires_utc_ms"]):
                return a
        raise HoldoutError("separate valid approval for this object and action is required")

    def _manifest(self, stage):
        manifest = json.loads(self.ledger.get(stage["batch"]))
        if digest(manifest) != stage["batch"] or len(manifest["entries"]) != stage["count"]:
            raise IntegrityError("invalid staged holdout manifest")
        return manifest

    def derive(self, study):
        with study_lock(self.root, study):
            prereg = self._record("holdout-preregistrations", study, required=True)
            if self._record("holdout-rejections", study):
                raise HoldoutError("this preregistration was rejected; redraw is forbidden")
            completed = self._record("holdout-batches", study)
            target = digest(prereg)
            if not completed:
                approval = self._approval("derive", study, target)
            secret = self._salt(prereg)
            runner = Runner(self.runner_path(study))
            stage = self._record("holdout-staged", study)
            if stage is None:
                if completed:
                    raise IntegrityError("ready batch has no staged manifest")
                try:
                    manifest, objects, rules = derive_batch(prereg["plan"], secret)
                except CollisionError:
                    self._append("holdout-rejections", {"study":study, "preregistration":target,
                                 "approval":digest(approval), "reason":"screen_collision"})
                    raise HoldoutError("holdout collision: batch rejected without redraw") from None
                if runner.ledger.put(encode(rules)) != manifest["rules"]:
                    raise IntegrityError("staged rules digest mismatch")
                for expected, raw in objects.items():
                    if runner.ledger.put(raw) != expected:
                        raise IntegrityError("staged instance digest mismatch")
                stage = {"study":study,"preregistration":target,"approval":digest(approval),
                         "batch":self.ledger.put(encode(manifest)), "count":len(objects)}
                self._append("holdout-staged", stage)

            manifest = self._manifest(stage)
            if (stage["preregistration"] != target or manifest["plan"] != digest(prereg["plan"])
                    or manifest["commitment"] != prereg["commitment"]):
                raise IntegrityError("staged batch not bound to preregistration")
            rules = json.loads(runner.ledger.get(manifest["rules"]))
            expected = {entry["instance"] for entry in manifest["entries"]}
            if len(expected) != stage["count"]:
                raise IntegrityError("duplicate holdout member")
            for entry in manifest["entries"]:
                member = entry["instance"]
                raw = runner.ledger.get(member)
                if not completed and runner.register(json.loads(raw), rules) != (member, manifest["rules"]):
                    raise IntegrityError("Runner registration digest mismatch")
            registrations = runner.ledger.records("registered")
            if (len(registrations) != len(expected) or
                    {(r["instance"],r["rules"]) for r in registrations} != {(i,manifest["rules"]) for i in expected}):
                raise IntegrityError("Runner does not contain exactly the frozen batch")
            if completed is None:
                # Check the gate again before making the completed batch available.
                approval = self._approval("derive", study, target)
                completed = {**stage, "approval":digest(approval), "staged":digest(stage)}
                self._append("holdout-batches", completed)
            elif completed["staged"] != digest(stage) or completed["batch"] != stage["batch"]:
                raise IntegrityError("published and staged batches differ")
            return {"study":study,"status":"derived","count":stage["count"],"batch":stage["batch"]}

    def close(self, study):
        with study_lock(self.root, study):
            batch = self._record("holdout-batches", study, required=True)
            record = {"study":study, "preregistration":batch["preregistration"],
                      "batch":batch["batch"], "status":"study_closed"}
            self._append("holdout-closures", record)
            return {"study":study, "close":digest(record)}

    def retire(self, study, out):
        with study_lock(self.root, study):
            close = self._record("holdout-closures", study, required=True)
            prior = self._record("holdout-retirements", study)
            if prior is None:
                approval = self._approval("reveal",study,digest(close))
            prereg = self._record("holdout-preregistrations",study,required=True)
            batch = self._record("holdout-batches",study,required=True)
            if close["preregistration"] != digest(prereg) or close["batch"] != batch["batch"]:
                raise IntegrityError("closed batch differs from registration")
            document = {"schema":RELEASE, "preregistration":prereg, "manifest":self._manifest(batch),
                        "salt_hex":self._salt(prereg).hex()}
            data = encode(document)
            if prior is None:
                # Record only the digest. Neither the release bytes nor the salt
                # are passed to the WP1 object store, even after retiring the study.
                self._append("holdout-retirements", {"study":study,"close":digest(close),
                             "approval":digest(approval), "release_digest":sha(data)})
            elif prior["close"] != digest(close) or prior["release_digest"] != sha(data):
                raise IntegrityError("retirement receipt differs from release")
            export_release(self.root, Path(out), data)
            return {"study":study,"status":"retired","count":batch["count"]}


def verify_release(path, expected_prereg):
    """Public verifier: only the released bytes, prior public anchor and versioned source."""
    doc = json.loads(Path(path).read_bytes())
    if doc.get("schema") != RELEASE:
        raise HoldoutError("unexpected release format")
    prereg = doc["preregistration"]
    if prereg["schema"] != PREREG or not hmac.compare_digest(digest(prereg), expected_prereg):
        raise HoldoutError("release differs from the original public preregistration")
    if not isinstance(doc["salt_hex"], str) or not re.fullmatch(r"[a-f0-9]{64}", doc["salt_hex"]):
        raise HoldoutError("invalid commitment opening")
    secret = bytes.fromhex(doc["salt_hex"])
    if not hmac.compare_digest(sha(secret), prereg["commitment"]):
        raise HoldoutError("commitment does not open")
    manifest, objects, _ = derive_batch(prereg["plan"], secret)
    if manifest != doc["manifest"]:
        raise HoldoutError("recomputed batch differs from the release")
    return {"study":prereg["study"],"count":len(objects),"batch":digest(manifest)}
