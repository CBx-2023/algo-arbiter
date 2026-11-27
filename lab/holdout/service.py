"""Durable, owner-only holdout lifecycle. Salt bytes never enter a WP1 object.

Every public method raises only exceptions whose messages are safe to log (R21-S4):
``HoldoutError`` (and ``StudyRejected``) for refusals, ``HoldoutIntegrityError`` for
inconsistent durable state, ``HoldoutOSError`` for storage failures. A foreign exception
(ledger, Runner, generator, validator) is replaced by a fixed message, ``from None``.
"""
import functools
import hashlib
import hmac
import json
from pathlib import Path
import re
import time

from lab.ledger import IntegrityError, Ledger
from lab.runner import Runner
from lab.runner.docker_backend import DockerBackend
from packages.scheduling.generator.spec import canonical_digest as digest, canonical_jcs as encode

from .derivation import DerivationError, EpochsExhausted, derive_batch, freeze_plan
from .storage import (RUNNERS, StorageError, check_layout, export_release, private_root, published, read_salt,
                      release_path, runner_directory, runner_root, salt_path, study_lock)

PREREG = "lab/holdout-preregistration@1"
RELEASE = "lab/retired-holdout@1"
RELEASE_FIELDS = {"schema", "preregistration", "manifest", "salt_hex"}
ID = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}\Z")
SUBJECT = "Claude，依 D-006"
# The only backend allowed to execute code against a holdout batch (R21-M3).
ISOLATED_BACKENDS = ("DockerBackend",)


class HoldoutError(ValueError):
    """Safe lifecycle refusal; messages must not contain salts or hidden identifiers."""


class StudyRejected(HoldoutError):
    """Every preregistered salt epoch was rejected by screening. Permanent for this study."""


class HoldoutIntegrityError(IntegrityError):
    """Inconsistent durable holdout state. Fixed, safe messages only."""


class HoldoutOSError(OSError):
    """A storage operation failed; keeps errno, drops file names."""


def _safe(method):
    @functools.wraps(method)
    def wrapper(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except (HoldoutError, HoldoutIntegrityError, HoldoutOSError, StorageError, DerivationError):
            raise
        except OSError as exc:
            raise HoldoutOSError(exc.errno, "holdout storage operation failed") from None
        except ValueError:
            raise HoldoutError("holdout input or pinned source check failed") from None
        except Exception:
            raise HoldoutIntegrityError("holdout integrity check failed") from None
    return wrapper


def sha(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def now_ms():
    return time.time_ns() // 1_000_000


def _intent(preregistration):
    return {k: preregistration[k] for k in ("study", "claim", "plan")}


class _NoExecution:
    """Backend of the service's own Runner handle: registration only, never executes code."""

    def __getattr__(self, name):
        raise HoldoutError("the holdout service never executes code; use Holdout.runner() with DockerBackend")


class Holdout:
    def __init__(self, l0):
        self.root = private_root(l0)
        check_layout(self.root)
        self.ledger = Ledger(self.root / "ledger")

    def salt_path(self, study):
        return salt_path(self.root, study)

    def runner_path(self, study):
        """The study's private Runner L0. Execute solver code there only via ``runner()``."""
        if not isinstance(study, str) or not ID.fullmatch(study):
            raise HoldoutError("invalid study identifier")
        return runner_root(self.root, study)

    @_safe
    def runner(self, study, backend, *, runner_class=Runner):
        """The supported way to execute code against a holdout batch (R21-M3).

        Refuses every backend except an exact ``DockerBackend`` (which mounts only the
        attempt's /input, /solver and /output), and refuses a Runner L0 in which code
        ever ran under another backend.
        """
        if type(backend) is not DockerBackend:
            raise HoldoutError("holdout runs require an isolated DockerBackend")
        if not (isinstance(runner_class, type) and issubclass(runner_class, Runner)):
            raise HoldoutError("runner_class must be a Runner subclass")
        root = self.runner_path(study)
        runner_directory(self.root, study)
        runner = runner_class(root, backend=backend)
        if runner.backend is not backend or type(runner.backend) is not DockerBackend:     # R21-N3
            raise HoldoutError("runner_class replaced the isolated backend")
        self._check_isolation()
        return runner

    def _check_isolation(self):
        """Fail closed if code ever ran outside an isolated backend in ANY Runner L0 of this authority (R21-N2):
        such a process could read every study's salt in the L0, not only its own study's."""
        base = self.root / RUNNERS
        for folder in sorted(base.iterdir()) if base.is_dir() else []:
            if not (folder / "ledger" / "FORMAT").is_file():
                continue
            ledger = Ledger(folder / "ledger")
            used = {r.get("backend") for stream in ("attempt-plans", "manifests") for r in ledger.records(stream)}
            if not used <= set(ISOLATED_BACKENDS):
                raise HoldoutIntegrityError("a holdout Runner executed code without isolation; "
                                            "every salt in this L0 must be treated as disclosed")

    def _registry(self, study):
        runner_directory(self.root, study)
        runner = Runner(self.runner_path(study), backend=_NoExecution())
        self._check_isolation()
        return runner

    def _records(self, stream, study):
        return [r for r in self.ledger.records(stream) if r["study"] == study]

    def _record(self, stream, study, *, required=False):
        matches = self._records(stream, study)
        if len(matches) > 1:
            raise HoldoutIntegrityError("duplicate holdout state")
        if not matches and required:
            raise HoldoutError("required lifecycle stage not reached")
        return matches[0] if matches else None

    def _append(self, stream, record, key=None):
        if self.ledger.append(stream, record, key or record["study"]) == "conflict":
            raise HoldoutError("immutable study record conflicts")

    def _salt(self, preregistration):
        secret = read_salt(self.root, preregistration["study"], binding=digest(_intent(preregistration)))
        if not hmac.compare_digest(sha(secret), preregistration["commitment"]):
            raise HoldoutIntegrityError("salt differs from published commitment")
        return secret

    @_safe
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
                secret = read_salt(self.root, study, create=True, binding=digest(intent))
                prereg = {"schema": PREREG, **intent, "commitment": sha(secret)}
                self._append("holdout-preregistrations", prereg)
            else:
                self._salt(prereg)
            return {"study": study, "preregistration": digest(prereg), "commitment": prereg["commitment"]}

    @_safe
    def show(self, study, stage):
        """The exact public object an approval names (R21-S7). Never contains the salt."""
        streams = {"preregistration": "holdout-preregistrations", "closure": "holdout-closures"}
        if stage not in streams:
            raise HoldoutError("stage must be preregistration or closure")
        obj = self._record(streams[stage], study, required=True)
        action = "derive" if stage == "preregistration" else "reveal"
        approvals = [a for a in self.ledger.records("approvals")
                     if a.get("object") == digest(obj) and a.get("scope") == {"action": "holdout." + action, "study": study}]
        return {"study": study, "stage": stage, "approve_action": action, "digest": digest(obj),
                "object": obj, "approvals": approvals}

    @_safe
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
            record = {"id": approval_id, "subject": SUBJECT, "decision": "D-006",
                      "object": target, "scope": {"action": "holdout." + action, "study": study},
                      "expires_utc_ms": expires_ms}
            existing = next((r for r in self.ledger.records("approvals") if r["id"] == approval_id), None)
            if existing:
                if any(existing.get(k) != v for k, v in record.items()):
                    raise HoldoutError("approval identifier already bound")
                record = existing
            else:
                record["issued_utc_ms"] = now_ms()
                if expires_ms <= record["issued_utc_ms"]:
                    raise HoldoutError("approval is already expired")
                if self.ledger.append("approvals", record, approval_id) != "new":
                    raise HoldoutError("approval identifier conflict")
            return {"study": study, "approval": digest(record)}

    def _approval(self, action, study, target):
        at = now_ms()
        for a in reversed(self.ledger.records("approvals")):
            if (a.get("decision") == "D-006" and a.get("subject") == SUBJECT
                    and a.get("object") == target and a.get("scope") == {"action": "holdout." + action, "study": study}
                    and a["issued_utc_ms"] <= at < a["expires_utc_ms"]):
                return a
        raise HoldoutError("separate valid approval for this object and action is required")

    def _manifest(self, stage):
        manifest = json.loads(self.ledger.get(stage["batch"]))
        if digest(manifest) != stage["batch"] or len(manifest["entries"]) != stage["count"]:
            raise HoldoutIntegrityError("invalid staged holdout manifest")
        return manifest

    def _record_rejections(self, study, target, approval, rejections):
        """One record per rejected salt epoch, before anything of a later epoch is stored."""
        recorded = {r["salt_epoch"]: r for r in self._records("holdout-rejections", study)}
        for r in rejections:
            record = {"study": study, "preregistration": target, "salt_epoch": r["salt_epoch"],
                      "reason": r["reason"], "kinds": r["kinds"], "approval": digest(approval)}
            old = recorded.pop(r["salt_epoch"], None)
            if old is None:
                self._append("holdout-rejections", record, f"{study}#{r['salt_epoch']}")
            elif {k: v for k, v in old.items() if k != "approval"} != {k: v for k, v in record.items() if k != "approval"}:
                raise HoldoutIntegrityError("recorded salt epoch rejection differs from replay")
        if recorded:
            raise HoldoutIntegrityError("recorded salt epoch rejection differs from replay")

    @_safe
    def derive(self, study):
        """Derive (or re-verify) the study's batch.

        Returns {"study", "status": "derived", "count", "batch", "salt_epoch", "rejected_epochs"}.
        Raises StudyRejected once every preregistered salt epoch has been rejected.
        """
        with study_lock(self.root, study):
            prereg = self._record("holdout-preregistrations", study, required=True)
            target = digest(prereg)
            if self._record("holdout-study-rejections", study):
                raise StudyRejected("holdout study permanently rejected: every preregistered salt epoch collided")
            completed = self._record("holdout-batches", study)
            if not completed:
                approval = self._approval("derive", study, target)
            secret = self._salt(prereg)
            runner = self._registry(study)
            stage = self._record("holdout-staged", study)
            if stage is None:
                if completed:
                    raise HoldoutIntegrityError("ready batch has no staged manifest")
                try:
                    manifest, objects, rules = derive_batch(prereg["plan"], secret)
                except EpochsExhausted as exc:
                    self._record_rejections(study, target, approval, exc.rejections)
                    self._append("holdout-study-rejections",
                                 {"study": study, "preregistration": target, "status": "salt_epochs_exhausted",
                                  "max_salt_epochs": prereg["plan"]["max_salt_epochs"],
                                  "approval": digest(approval)})
                    raise StudyRejected("holdout study permanently rejected: every preregistered salt epoch collided") from None
                self._record_rejections(study, target, approval, manifest["rejected_epochs"])
                if runner.ledger.put(encode(rules)) != manifest["rules"]:
                    raise HoldoutIntegrityError("staged rules digest mismatch")
                for expected, raw in objects.items():
                    if runner.ledger.put(raw) != expected:
                        raise HoldoutIntegrityError("staged instance digest mismatch")
                stage = {"study": study, "preregistration": target, "approval": digest(approval),
                         "batch": self.ledger.put(encode(manifest)), "count": len(objects),
                         "salt_epoch": manifest["salt_epoch"]}
                self._append("holdout-staged", stage)

            manifest = self._manifest(stage)
            if (stage["preregistration"] != target or manifest["plan"] != digest(prereg["plan"])
                    or manifest["commitment"] != prereg["commitment"]
                    or manifest["salt_epoch"] != stage["salt_epoch"]
                    or sorted(r["salt_epoch"] for r in self._records("holdout-rejections", study))
                    != [r["salt_epoch"] for r in manifest["rejected_epochs"]]):
                raise HoldoutIntegrityError("staged batch not bound to preregistration")
            rules = json.loads(runner.ledger.get(manifest["rules"]))
            expected = {entry["instance"] for entry in manifest["entries"]}
            if len(expected) != stage["count"]:
                raise HoldoutIntegrityError("duplicate holdout member")
            for entry in manifest["entries"]:
                member = entry["instance"]
                raw = runner.ledger.get(member)
                if not completed and runner.register(json.loads(raw), rules) != (member, manifest["rules"]):
                    raise HoldoutIntegrityError("Runner registration digest mismatch")
            registrations = runner.ledger.records("registered")
            if (len(registrations) != len(expected) or
                    {(r["instance"], r["rules"]) for r in registrations} != {(i, manifest["rules"]) for i in expected}):
                raise HoldoutIntegrityError("Runner does not contain exactly the frozen batch")
            if completed is None:
                # Check the gate again before making the completed batch available.
                approval = self._approval("derive", study, target)
                completed = {**stage, "approval": digest(approval), "staged": digest(stage)}
                self._append("holdout-batches", completed)
            elif completed["staged"] != digest(stage) or completed["batch"] != stage["batch"]:
                raise HoldoutIntegrityError("published and staged batches differ")
            return {"study": study, "status": "derived", "count": stage["count"], "batch": stage["batch"],
                    "salt_epoch": manifest["salt_epoch"], "rejected_epochs": len(manifest["rejected_epochs"])}

    @_safe
    def close(self, study):
        with study_lock(self.root, study):
            batch = self._record("holdout-batches", study, required=True)
            record = {"study": study, "preregistration": batch["preregistration"],
                      "batch": batch["batch"], "status": "study_closed"}
            self._append("holdout-closures", record)
            return {"study": study, "close": digest(record)}

    @_safe
    def retire(self, study, out):
        """Publish the release. Every export to a new destination needs a live reveal approval (R21-S2)."""
        with study_lock(self.root, study):
            close = self._record("holdout-closures", study, required=True)
            prior = self._record("holdout-retirements", study)
            prereg = self._record("holdout-preregistrations", study, required=True)
            batch = self._record("holdout-batches", study, required=True)
            if close["preregistration"] != digest(prereg) or close["batch"] != batch["batch"]:
                raise HoldoutIntegrityError("closed batch differs from registration")
            document = {"schema": RELEASE, "preregistration": prereg, "manifest": self._manifest(batch),
                        "salt_hex": self._salt(prereg).hex()}
            data = encode(document)
            if prior is not None and (prior["close"] != digest(close) or prior["release_digest"] != sha(data)):
                raise HoldoutIntegrityError("retirement receipt differs from release")
            done = {"study": study, "status": "retired", "count": batch["count"], "release_digest": sha(data)}
            if prior is not None and published(self.root, Path(out), data):
                return done  # identical bytes already at this destination: nothing new is disclosed
            approval = self._approval("reveal", study, digest(close))
            if prior is None:
                # Record only the digest. Neither the release bytes nor the salt
                # are passed to the WP1 object store, even after retiring the study.
                self._append("holdout-retirements", {"study": study, "close": digest(close),
                             "approval": digest(approval), "release_digest": sha(data)})
            destination = str(release_path(self.root, Path(out)))
            export = {"study": study, "approval": digest(approval), "release_digest": sha(data),
                      "destination": destination}
            self._append("holdout-exports", export, f"{study}|{digest(approval)}|{destination}")
            export_release(self.root, Path(out), data)
            return done


def verify_release(path, expected_prereg):
    """Public verifier: only the released bytes, prior public anchor and versioned source.

    The bytes must be the canonical encoding of exactly {schema, preregistration, manifest,
    salt_hex} (R21-S3). The committed salt is replayed through every salt epoch: each
    rejected epoch must be rejected again for the same reason, and the accepted epoch must
    reproduce the manifest.
    """
    raw = Path(path).read_bytes()
    try:
        return _verify(raw, expected_prereg)
    except (KeyError, TypeError, AttributeError, IndexError):
        raise HoldoutError("malformed release") from None


def _verify(raw, expected_prereg):
    def unique(pairs):
        keys = [k for k, _ in pairs]
        if len(set(keys)) != len(keys):
            raise HoldoutError("release has duplicate keys")
        return dict(pairs)

    try:
        doc = json.loads(raw, object_pairs_hook=unique)
        canonical = isinstance(doc, dict) and encode(doc) == raw
    except HoldoutError:
        raise
    except (ValueError, TypeError, RecursionError):
        raise HoldoutError("release is not canonical JSON") from None
    if not canonical:
        raise HoldoutError("release is not canonical JSON")
    if set(doc) != RELEASE_FIELDS or doc.get("schema") != RELEASE:
        raise HoldoutError("unexpected release format")
    prereg = doc["preregistration"]
    if (not isinstance(prereg, dict) or prereg.get("schema") != PREREG
            or not isinstance(expected_prereg, str) or not hmac.compare_digest(digest(prereg), expected_prereg)):
        raise HoldoutError("release differs from the original public preregistration")
    if not isinstance(doc["salt_hex"], str) or not re.fullmatch(r"[a-f0-9]{64}", doc["salt_hex"]):
        raise HoldoutError("invalid commitment opening")
    secret = bytes.fromhex(doc["salt_hex"])
    if not hmac.compare_digest(sha(secret), prereg["commitment"]):
        raise HoldoutError("commitment does not open")
    try:
        manifest, objects, _ = derive_batch(prereg["plan"], secret)
    except EpochsExhausted:
        raise HoldoutError("every salt epoch is rejected on replay; a released batch cannot exist") from None
    if encode(manifest) != encode(doc["manifest"]):                                     # R21-N1: not Python ==
        raise HoldoutError("recomputed batch differs from the release")
    return {"study": prereg["study"], "count": len(objects), "batch": digest(manifest),
            "salt_epoch": manifest["salt_epoch"], "rejected_epochs": len(manifest["rejected_epochs"]),
            "release_sha256": sha(raw)}
