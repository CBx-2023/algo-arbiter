"""Trusted attempt coordinator; solver outputs are untrusted until a referee judges them."""

from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import subprocess
import tempfile
import time

from jsonschema import Draft202012Validator

from lab.ledger import IntegrityError, Ledger
from .backend import Backend, BackendError, LocalProcessBackend
from .intake import SPEC_DIR, frozen, intake


class RunnerError(RuntimeError):
    pass


@lru_cache
def validators():
    return frozen.load_validators(SPEC_DIR / "schemas")


@lru_cache
def manifest_validator():
    schema = json.loads(
        (Path(__file__).parent / "schemas/manifest-v1.schema.json").read_bytes()
    )
    return Draft202012Validator(schema)


def _path(name):
    path = PurePosixPath(name)
    if (
        not name
        or str(path) != name
        or path.is_absolute()
        or not path.parts
        or len(path.parts) > 16
        or any(part.startswith(".") for part in path.parts)
    ):
        raise ValueError(f"invalid artifact relative path {name!r}")
    return path


def _stage(path, data, mode=0o400):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@lru_cache
def _boot_id():
    linux = Path("/proc/sys/kernel/random/boot_id")
    if linux.is_file():
        return linux.read_text().strip()
    if platform.system() == "Darwin":
        return subprocess.check_output(
            ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], text=True
        ).strip()
    raise RunnerError("monotonic recovery requires a host boot identifier")


def _ms():
    return time.time_ns() // 1_000_000


def _now(plan):
    if plan["boot_id"] != _boot_id():
        raise BackendError("host reboot: attempt clock/ownership cannot be recovered")
    return plan["start_ms"] + (time.monotonic_ns() - plan["monotonic_ns"]) // 1_000_000


def _deadline_pair(plan, deadline, proof, received_ns):
    """Translate a matched backend Q/F observation; never clamp or synthesize either end."""
    q = proof.get("pause_requested_monotonic_ns")
    f = proof.get("confirmed_monotonic_ns")
    origin = plan["monotonic_ns"]
    d = origin + (deadline - plan["start_ms"]) * 1_000_000
    if not (type(q) is int and type(f) is int and d <= q <= f <= received_ns):
        raise BackendError("missing or out-of-order backend deadline freeze evidence")
    return (
        plan["start_ms"] + (q - origin) // 1_000_000,
        plan["start_ms"] + (f - origin) // 1_000_000,
    )


class Runner:
    """Local L0 orchestration. Only trusted code may call submit/run or select a backend."""

    def __init__(self, l0_root, backend: Backend | None = None):
        self.root = Path(l0_root).resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        root_stat = self.root.stat()
        if root_stat.st_uid != os.getuid() or root_stat.st_mode & 0o077:
            raise RunnerError("use a private L0 directory (current owner, mode 0700)")
        self.ledger = Ledger(self.root / "ledger")
        self.backend = LocalProcessBackend() if backend is None else backend
        self.locks = self.root / "runner-locks"
        self.locks.mkdir(mode=0o700, exist_ok=True)

    def _at(self, stage):
        """Private crash-injection seam."""

    @contextmanager
    def _lock(self, name, blocking=True):
        with (self.locks / name).open("a+b") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except BlockingIOError:
                yield False
                return
            yield True

    def _publish(self, rows):
        if "conflict" in self.ledger.append_batch(rows):
            raise IntegrityError(
                "different bytes at an existing Runner publication key"
            )

    def register(self, instance, rules):
        errors = frozen.register(instance, rules, validators())
        if errors:
            raise RunnerError(f"registration rejected: {errors}")
        i, r = (self.ledger.put(frozen.jcs(obj)) for obj in (instance, rules))
        self._publish([("registered", {"instance": i, "rules": r}, f"{i}/{r}")])
        return i, r

    def bundle(self, files):
        """Seal a local development code bundle. Keys are relative paths, values are raw bytes."""
        items = {}
        for name, raw in files.items():
            _path(name)
            items[name] = self.ledger.put(raw)
        return self.ledger.put(
            frozen.jcs({"schema": "lab/runner-bundle@1", "files": items})
        )

    def submit(self, runspec):
        frozen.strict_loads(frozen.jcs(runspec))
        validators()["lab/runspec@4"].validate(runspec)
        validate_entry = getattr(self.backend, "validate_entry", None)
        if validate_entry is not None:
            try:
                validate_entry(runspec["artifact"]["entry"])
            except ValueError as exc:
                return {
                    "errors": [("P.docker_entry", str(exc))],
                    "new": [],
                    "reused": [],
                }
        with self._lock("admission"):
            registered = {
                row["instance"]
                for row in self.ledger.records("registered")
                if row["rules"] == runspec["rules"]
            }
            inputs = {
                i: frozen.strict_loads(self.ledger.get(i))
                for i in runspec["instances"]
                if i in registered
            }
            jobs = self.ledger.records("jobs")
            runs = self.ledger.records("runs")
            index = {
                "keys": {j["idempotency_key"]: j["spec_digest"] for j in jobs},
                "runs": {r["run_id"]: r["derivation"] for r in runs},
            }
            outcome = frozen.admit(index, runspec, inputs)
            if outcome["errors"]:
                return outcome
            key = runspec["idempotency_key"]
            spec_digest = index["keys"][key]
            spec_data = {k: v for k, v in runspec.items() if k != "idempotency_key"}
            if self.ledger.put(frozen.jcs(spec_data)) != spec_digest:
                raise IntegrityError("spec digest mismatch")
            new = set(outcome["new"])
            rows = [("jobs", {"idempotency_key": key, "spec_digest": spec_digest}, key)]
            for i in runspec["instances"]:
                for seed in runspec["seeds"]:
                    rid = frozen.child_run_id(runspec, i, seed)
                    if rid in new:
                        rows.append(
                            (
                                "runs",
                                dict(
                                    run_id=rid,
                                    derivation=index["runs"][rid],
                                    spec_digest=spec_digest,
                                    instance=i,
                                    seed=seed,
                                ),
                                rid,
                            )
                        )
            self._publish(rows)
            return outcome

    def _for_attempt(self, stream, rid, attempt):
        return [
            row
            for row in self.ledger.records(stream)
            if (row["run_id"], row["attempt"]) == (rid, attempt)
        ]

    def _one(self, stream, rid, attempt):
        return next(iter(self._for_attempt(stream, rid, attempt)), None)

    def _prepare(self, folder, run, spec):
        # The trusted submitter must supply a retrievable immutable problem package as
        # well as canonical instance/rules. Verify exact input bytes before launch.
        self.ledger.get(spec["package"])
        resources = spec["artifact"]["resources"]
        names = [_path(x["path"]) for x in resources]
        if len(set(names)) != len(names):
            raise RunnerError("duplicate resource mount")
        bundle = frozen.strict_loads(self.ledger.get(spec["artifact"]["bundle"]))
        if bundle.get("schema") != "lab/runner-bundle@1" or not isinstance(
            bundle.get("files"), dict
        ):
            raise RunnerError("unsupported code bundle")
        for subdir in ("work", "input/resources", "output/candidates"):
            (folder / subdir).mkdir(mode=0o700, parents=True, exist_ok=True)
        for name, digest in bundle["files"].items():
            _stage(folder / "work" / _path(name), self.ledger.get(digest), 0o500)
        for name, item in zip(names, resources):
            _stage(folder / "input/resources" / name, self.ledger.get(item["digest"]))
        for name, digest in (("instance", run["instance"]), ("rules", spec["rules"])):
            _stage(folder / "input" / (name + ".json"), self.ledger.get(digest))
        _stage(
            folder / "input/params.json",
            frozen.jcs(
                dict(
                    params=spec["params"],
                    seed=run["seed"],
                    run_id=run["run_id"],
                    wall_seconds=spec["budget"]["wall_seconds"],
                )
            ),
        )

    def run(self, run_id, attempt=1):
        """Execute or resume this attempt. Re-entry after completion returns the original outcome."""
        self._check_id(run_id, attempt)
        with self._lock(run_id):
            return self._drive(run_id, attempt)

    @staticmethod
    def _check_id(rid, attempt):
        if (
            not re.fullmatch(r"r-[0-9a-f]{32}", rid)
            or type(attempt) != int
            or attempt < 1
        ):
            raise ValueError("invalid child run or attempt")

    @staticmethod
    def _owner(plan, manifest):
        """The plan identifies the owner before seal; older plans may only have a manifest."""
        planned = plan.get("backend") if plan else None
        sealed = manifest.get("backend") if manifest else None
        if planned and sealed and planned != sealed:
            return None
        return planned or sealed

    def recover(self):
        """Return recovered outcomes plus read-only notices for unfinished foreign attempts."""
        plans = self.ledger.records("attempt-plans")
        done = {
            (x["run_id"], x["attempt"]) for x in self.ledger.records("runner-finished")
        }
        manifests = {
            (x["run_id"], x["attempt"]): x for x in self.ledger.records("manifests")
        }
        outcomes = []
        for plan in plans:
            rid, n = plan["run_id"], plan["attempt"]
            self._check_id(rid, n)
            if (rid, n) in done:
                continue
            owner = self._owner(plan, manifests.get((rid, n)))
            if owner != type(self.backend).__name__:
                # Do not try even cleanup on a lease that belongs to another backend.
                outcomes.append(
                    {
                        "run_id": rid,
                        "attempt": n,
                        "backend": owner,
                        "state": "pending_other_backend"
                        if owner
                        else "pending_unknown_backend",
                    }
                )
                continue
            with self._lock(rid, blocking=False) as acquired:
                if acquired and not self._one("runner-finished", rid, n):
                    outcomes.append(self._drive(rid, n))
        return outcomes

    def _new_attempt_plan(self, rid, n, budget):
        """D-007: resume an existing attempt; only explicitly retry an infrastructure failure.

        Called under the child's run lock, before creating files, a backend lease, or
        any ledger entry. A refused attempt has no identity in the ledger.
        """
        previous = {
            row["attempt"]: row
            for row in self.ledger.records("attempt-plans")
            if row["run_id"] == rid
        }
        if (
            sorted(previous) != list(range(1, len(previous) + 1))
            or n != len(previous) + 1
        ):
            raise RunnerError("attempts must be sequential")
        if n == 1:
            start, origin = _ms(), time.monotonic_ns()
            boot = _boot_id()
            total_deadline = start + budget["total_wall_seconds"] * 1000
        else:
            if not self._one("runner-finished", rid, n - 1):
                raise RunnerError("previous attempt cleanup is not complete")
            outcomes = {
                row["attempt"]: row["state"]
                for row in self.ledger.records("run-outcomes")
                if row["run_id"] == rid
            }
            for attempt in sorted(previous):
                if outcomes.get(attempt) != "infra_failure":
                    raise RunnerError(
                        f"new attempt requires infra_failure; attempt {attempt}: "
                        f"{outcomes.get(attempt, 'no authoritative outcome')}"
                    )
            first = previous[1]
            total_deadline = first["total_deadline_ms"]
            sealed = [
                row["deadline_ms"]
                for row in self.ledger.records("manifests")
                if row["run_id"] == rid
            ]
            # Stay on the original boot's UTC/monotonic mapping even if UTC has stepped.
            start = _now(first)
            if start >= min([total_deadline, *sealed]):
                raise RunnerError("original absolute attempt budget has expired")
            origin = first["monotonic_ns"] + (start - first["start_ms"]) * 1_000_000
            boot = first["boot_id"]
        return dict(
            run_id=rid,
            attempt=n,
            start_ms=start,
            monotonic_ns=origin,
            boot_id=boot,
            backend=type(self.backend).__name__,
            total_deadline_ms=total_deadline,
        )

    def _drive(self, rid, n):
        key = f"{rid}/{n}"
        ident = {"run_id": rid, "attempt": n}
        folder = self.root / "attempts" / rid / str(n)
        done = self._one("run-outcomes", rid, n)
        if done and self._one("runner-finished", rid, n):
            return done
        plan = self._one("attempt-plans", rid, n)
        manifest = self._one("manifests", rid, n)
        if (plan or manifest) and self._owner(plan, manifest) != type(
            self.backend
        ).__name__:
            raise RunnerError("recovery requires the original, identifiable backend")
        if done:
            self._cleanup(folder, ident, key)
            return done
        run = next((x for x in self.ledger.records("runs") if x["run_id"] == rid), None)
        if not run:
            raise RunnerError("child run was never admitted")
        spec = frozen.strict_loads(self.ledger.get(run["spec_digest"]))
        budget = spec["budget"]
        if plan is None:
            plan = self._new_attempt_plan(rid, n, budget)
            self._publish([("attempt-plans", plan, key)])
        try:
            newly_sealed = manifest is None
            if newly_sealed:
                manifest = self._seal_manifest(folder, key, ident, run, spec, plan)
            if manifest["backend"] != type(self.backend).__name__:
                raise RunnerError("recovery requires the original backend")
            # Read-only adapter input outside all solver mounts; the ledger is authoritative.
            _stage(folder / "manifest.json", frozen.jcs(manifest))
            deadline = manifest["deadline_ms"]
            env = dict(
                PATH=os.defpath,
                LAB_DEADLINE_MS=str(deadline),
                LAB_CPU_SECONDS=str(budget["cpu_seconds"]),
                LAB_INPUT=str(folder / "input"),
                LAB_OUTPUT=str(folder / "output"),
                LAB_WORK=str(folder / "work"),
                OMP_NUM_THREADS=str(manifest["threads"]),
                OPENBLAS_NUM_THREADS=str(manifest["threads"]),
            )
            if hasattr(self.backend, "freeze_deadline"):
                env["LAB_DEADLINE_MONOTONIC_NS"] = str(
                    plan["monotonic_ns"] + (deadline - plan["start_ms"]) * 1_000_000
                )
            before_close = newly_sealed or not self._one("close-requests", rid, n)
            if before_close and _now(plan) >= deadline:
                activated = getattr(self.backend, "activated", None)
                if activated is not None and not activated(folder):
                    raise BackendError("attempt expired before solver activation")
            elif before_close:
                self._publish([("launch-intents", ident, key)])
                self.backend.launch(folder, manifest["artifact"]["entry"], env)
                self._at("launch_durable")
            return self._monitor(folder, ident, key, plan, manifest)
        except (BackendError, OSError) as exc:
            # No fabricated F/deadline_snapshot if the backend cannot establish ownership/freeze.
            outcome = dict(**ident, state="infra_failure", detail=str(exc), usage=None)
            self._publish([("run-outcomes", outcome, key)])
            self._cleanup(folder, ident, key)
            return outcome

    def _seal_manifest(self, folder, key, ident, run, spec, plan):
        """Spend total wall on staging, then seal the one solver deadline before release."""
        rid, n = ident["run_id"], ident["attempt"]
        backend = type(self.backend).__name__
        if plan.get("backend", backend) != backend:
            raise RunnerError("recovery requires the original backend")
        budget = spec["budget"]
        cap = plan["total_deadline_ms"]
        if n > 1:
            previous = [
                m["deadline_ms"]
                for m in self.ledger.records("manifests")
                if m["run_id"] == rid and m["attempt"] < n
            ]
            cap = min(cap, *previous) if previous else cap
        context = dict(
            **ident,
            instance=run["instance"],
            rules=spec["rules"],
            package=spec["package"],
            artifact=spec["artifact"],
            params=spec["params"],
            seed=run["seed"],
            budget=budget,
            protocol=spec["protocol"],
            spec_digest=run["spec_digest"],
            threads=budget["threads"],
        )
        prepare = getattr(self.backend, "prepare", None)
        accounted_load = 0
        if prepare is not None:
            # A process may die while the trusted gate waits. Do not restage mounted
            # inputs or reset charged load on reconnect, and do not create two leases.
            ready = self._one("attempt-inputs-ready", rid, n)
            if ready is None:
                self._prepare(folder, run, spec)
                ready = dict(**ident, ready_ms=_now(plan))
                self._publish([("attempt-inputs-ready", ready, key)])
            if "load" in budget["counted_phases"]:
                accounted_load = ready["ready_ms"] - plan["start_ms"]
            if _now(plan) >= cap:
                raise BackendError(
                    "total or prior attempt deadline elapsed before provisioning"
                )
            self._publish([("launch-intents", ident, key)])
            cap_ns = plan["monotonic_ns"] + (cap - plan["start_ms"]) * 1_000_000
            prepare(folder, context, cap_ns)
        else:
            self._prepare(folder, run, spec)
        hardware = {
            "system": platform.system(),
            "machine": platform.machine(),
            "cpu_count": os.cpu_count() or 1,
        }
        checker = (
            "sha256:"
            + hashlib.sha256((SPEC_DIR / "ding_m0_ref.py").read_bytes()).hexdigest()
        )
        self._at("before_manifest_seal")
        sealed = _now(plan)
        if prepare is None and "load" in budget["counted_phases"]:
            accounted_load = sealed - plan["start_ms"]
        deadline = min(cap, sealed + budget["wall_seconds"] * 1000 - accounted_load)
        if deadline <= sealed:
            raise BackendError("no wall budget remains to start solver")
        manifest = dict(
            schema="lab/manifest-draft@1",
            **context,
            hardware=hardware,
            backend=backend,
            sealed_ms=sealed,
            deadline_ms=deadline,
            checker=checker,
        )
        manifest_validator().validate(manifest)
        self.ledger.put(frozen.jcs(manifest))
        self._publish([("manifests", manifest, key)])
        return manifest

    def _cleanup(self, folder, ident, key):
        # No blind signaling: the backend must verify it owns this attempt's process group.
        if self._one("launch-intents", ident["run_id"], ident["attempt"]):
            try:
                self.backend.kill(folder)
            except (BackendError, OSError):
                # Keep this attempt visible until a trusted owner reconciles the lease.
                return
        self._publish([("runner-finished", ident, key)])

    def _monitor(self, folder, ident, key, plan, m):
        rid, n = ident["run_id"], ident["attempt"]
        deadline = m["deadline_ms"]
        freeze_trace = {
            "deadline_ns": plan["monotonic_ns"]
            + (deadline - plan["start_ms"]) * 1_000_000
        }
        proto = m["protocol"]
        stream = self._for_attempt("capture-events", rid, n)
        events = [x["event"] for x in stream]
        seen = {x["file"] for x in events}
        request = self._one("close-requests", rid, n)

        prefix_close = dict(
            kind="deadline",
            deadline_ms=deadline,
            requested_ms=deadline,
            confirmed_ms=deadline,
            snapshot_id="prefix",
        )
        # A crash may fall between the durable event and its public receipt. Repair the
        # entire live prefix FIRST, before a duplicate or later seq becomes visible.
        prior_live = [e for e in events if e["basis"] == "live_capture"]
        if prior_live:
            prefix, _, problems = intake(rid, n, prior_live, proto, prefix_close)
            if problems:
                raise IntegrityError(str(problems))
            self._publish(
                [("receipts", v, key + "/" + v["capture_id"]) for v in prefix]
            )

        diagnosed = set()

        def observe(basis, query_time):
            mode = proto["mode"]
            if basis == "live_capture" and mode == "oneshot":
                return
            # backend.snapshot returns only published final names relative to output.
            names = self.backend.snapshot(folder, mode)
            # Publication provenance can lag a live rename notification. Classify
            # final-name regular files only after the backend has drained frozen events.
            if basis == "snapshot":
                details = {
                    d["path"]: d["reason"]
                    for d in self.backend.snapshot_diagnostics(folder)
                }
                for path in self.backend.snapshot_rejections(folder):
                    details.setdefault(path, "unreadable")
                rejected = sorted(details)
                if rejected:
                    diagnostic = dict(
                        **ident,
                        kind="snapshot_rejected",
                        basis=basis,
                        paths=rejected,
                        entries=[
                            {"path": path, "reason": details[path]} for path in rejected
                        ],
                    )
                    fingerprint = frozen.digest(diagnostic)
                    if fingerprint not in diagnosed:
                        self._publish(
                            [("run-diagnostics", diagnostic, key + "/" + fingerprint)]
                        )
                        diagnosed.add(fingerprint)
            for rel in sorted(names, key=lambda x: x.encode()):
                name = PurePosixPath(rel).name
                expected = (
                    "solution.json" if mode == "oneshot" else f"candidates/{name}"
                )
                if (
                    rel != expected
                    or not name.endswith(".json")
                    or name.startswith(".")
                    or name in seen
                ):
                    continue
                data, size, nread, complete = self.backend.read_candidate(
                    folder, rel, proto["max_candidate_bytes"]
                )
                raw = self.ledger.put(data) if data is not None else None
                t = _now(plan) if basis == "live_capture" else query_time
                if basis == "live_capture" and t >= deadline:
                    break
                ev = dict(
                    capture_id=f"c{len(events) + 1:012d}",
                    basis=basis,
                    file=name,
                    captured_at_ms=t,
                    complete=complete,
                    bytes=size,
                    bytes_read=nread,
                    raw_sha256=raw,
                )
                events.append(ev)
                seen.add(name)
                self._publish(
                    [
                        (
                            "capture-events",
                            {**ident, "event": ev},
                            key + "/" + ev["capture_id"],
                        )
                    ]
                )
                self._at("capture_durable")
                if basis == "live_capture":
                    # Every live event has a stable prefix; capture IDs order equal-clock captures.
                    receipts, _, problems = intake(rid, n, events, proto, prefix_close)
                    if problems:
                        raise IntegrityError(str(problems))
                    if receipts and receipts[-1]["capture_id"] == ev["capture_id"]:
                        self._publish(
                            [("receipts", receipts[-1], key + "/" + ev["capture_id"])]
                        )
                    self._at("live_durable")

        while not request:
            rc = self.backend.poll(folder)
            use = self.backend.usage(folder)
            now = _now(plan)
            cause = use.get("budget_exhausted")
            if use.get("oom_killed") or cause == "memory":
                reason, exhausted = "oom", "mem_mib"
            elif cause == "output":
                reason, exhausted = "killed_budget", "output_bytes"
            elif cause == "cpu" or use["cpu_seconds"] >= m["budget"]["cpu_seconds"]:
                reason, exhausted = "killed_budget", "cpu_seconds"
            elif now >= deadline:
                reason, exhausted = "timeout", "wall_seconds"
            elif use["wall_seconds"] >= m["budget"]["wall_seconds"]:
                reason, exhausted = "killed_budget", "wall_seconds"
            elif rc is not None:
                reason, exhausted = ("completed" if rc == 0 else "crashed"), None
            else:
                observe("live_capture", now)
                time.sleep(min(0.015, max(0, (deadline - _now(plan)) / 1000)))
                continue
            freeze_trace["detected_ns"] = time.monotonic_ns()
            kind = "deadline" if now >= deadline else "exit"
            # A live capture and exit observation can share a millisecond; establish strict order.
            if events and kind == "exit" and now <= events[-1]["captured_at_ms"]:
                time.sleep(0.001)
                continue
            # If the backend kept the original deadline while the driver was dead,
            # recover the trusted request/confirmation pair. Never invent an earlier Q.
            confirmed_ms = None
            freeze_deadline = getattr(self.backend, "freeze_deadline", None)
            if kind == "deadline" and reason == "timeout" and freeze_deadline:
                # The detached guard may already have frozen the process while the
                # controller was polling, publishing or offline. Join that operation;
                # a stale usage snapshot is never combined with a later wall-clock Q.
                freeze_trace["pause_rpc_start_ns"] = time.monotonic_ns()
                proof = freeze_deadline(folder)
                received_ns = time.monotonic_ns()
                freeze_trace["pause_rpc_end_ns"] = received_ns
                freeze_trace["confirmation_observed_ns"] = received_ns
                now, confirmed_ms = _deadline_pair(plan, deadline, proof, received_ns)
            else:
                ns = use.get("pause_requested_monotonic_ns")
                if kind == "deadline" and ns is not None:
                    original_q = (
                        plan["start_ms"] + (ns - plan["monotonic_ns"]) // 1_000_000
                    )
                    if deadline <= original_q <= now:
                        now = original_q
            request = dict(
                **ident,
                kind=kind,
                reason=reason,
                budget_exhausted=exhausted,
                deadline_ms=deadline,
                requested_ms=now,
                snapshot_id=f"snap-{rid}-{n}",
            )
            rows = [("close-requests", request, key)]
            if confirmed_ms is not None:
                rows.append(
                    (
                        "freeze-confirmations",
                        dict(**ident, confirmed_ms=confirmed_ms),
                        key,
                    )
                )
            self._publish(rows)
        frozen_record = self._one("freeze-confirmations", rid, n)
        if frozen_record is None:
            if request["reason"] in ("killed_budget", "oom"):
                self.backend.kill(folder)
            elif request["kind"] == "deadline":
                freeze_trace["pause_rpc_start_ns"] = time.monotonic_ns()
                self.backend.pause(folder)
                freeze_trace["pause_rpc_end_ns"] = time.monotonic_ns()
            until = time.monotonic() + max(
                0.5, proto["close_tolerance_ms"] / 1000 + 0.2
            )
            while not self.backend.confirm_paused(folder):
                if time.monotonic() >= until:
                    raise BackendError("could not confirm process group stopped")
                time.sleep(0.002)
            freeze_trace["confirmation_observed_ns"] = time.monotonic_ns()
            observed = _now(plan)
            ns = self.backend.usage(folder).get("confirmed_monotonic_ns")
            if ns is not None:
                backend_f = plan["start_ms"] + (ns - plan["monotonic_ns"]) // 1_000_000
                # A group's earlier voluntary exit can precede Q. In that case this
                # fresh host observation is its confirmation; do not backdate it.
                if request["requested_ms"] <= backend_f <= observed:
                    observed = backend_f
            frozen_record = dict(**ident, confirmed_ms=observed)
            self._publish([("freeze-confirmations", frozen_record, key)])
        self._at("freeze_durable")
        confirmed = frozen_record["confirmed_ms"]
        if not self.backend.confirm_paused(folder):
            raise BackendError("frozen output is no longer stable")
        if request["reason"] not in ("killed_budget", "oom"):
            observe("snapshot", confirmed)
        trigger = {
            k: request[k]
            for k in ("kind", "requested_ms", "deadline_ms", "snapshot_id")
        }
        trigger["confirmed_ms"] = confirmed
        receipts, close, problems = intake(rid, n, events, proto, trigger)
        if problems:
            raise IntegrityError(str(problems))
        state = request["reason"] if close["within_tolerance"] else "infra_failure"
        outcome = dict(
            **ident,
            state=state,
            runner_freeze_trace=freeze_trace,
            reason=request["reason"],
            budget_exhausted=request["budget_exhausted"],
            usage=self.backend.usage(folder),
        )
        if not close["within_tolerance"]:
            outcome["detail"] = {
                "code": "close_outside_tolerance",
                "close_kind": close["kind"],
                "deadline_ms": close["deadline_ms"],
                "requested_ms": close["requested_ms"],
                "confirmed_ms": close["confirmed_ms"],
                "f_minus_d_ms": close["confirmed_ms"] - close["deadline_ms"],
                "tolerance_ms": close["tolerance_ms"],
            }
        rows = [("receipts", v, key + "/" + v["capture_id"]) for v in receipts]
        self._publish(
            rows + [("attempt-close", close, key), ("run-outcomes", outcome, key)]
        )
        self._cleanup(folder, ident, key)
        return outcome
