"""R21 sections 1-2 salt disclosure and the derivation gate (docs/discussion/r21-holdout-review.md).

Revised in review-holdout-2 against holdout-fix; all GREEN there: forged / expired / foreign /
wrong-action approvals are refused; an approval that lapses mid-derivation publishes nothing;
pinned generator changes are refused; refusal messages never contain the salt or holdout
instance digests (R21-S4); the CLI prints only a type name; no supported path executes holdout
code outside Docker (R21-M3; the cross-study residual is R21-N2 in test_fix_review.py).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixture import CLAIM, ROOT, STUDY, HoldoutCase, contains_secret, now_ms, small_plan  # noqa: E402

from lab.holdout import derivation as d  # noqa: E402
from lab.holdout import service as svc  # noqa: E402
from lab.holdout.service import Holdout, HoldoutError  # noqa: E402
from lab.ledger import Ledger  # noqa: E402
from lab.runner import Runner  # noqa: E402


def registrations(service, study=STUDY):
    root = service.runner_path(study) / "ledger"
    if not (root / "FORMAT").exists():
        return []
    return Ledger(root).records("registered")


class DerivationGate(HoldoutCase):
    def test_no_approval_no_registration(self):
        self.preregister()
        with self.assertRaises(HoldoutError):
            Holdout(self.l0).derive(STUDY)
        self.assertEqual(registrations(self.service), [])

    def test_foreign_wrong_action_and_reused_approvals(self):
        a = self.preregister()
        b = self.preregister(study="Other")
        # An approval cannot name another study's preregistration.
        with self.assertRaises(HoldoutError):
            self.approve("derive", b["preregistration"], "A-cross")
        # A reveal approval cannot be issued for a preregistration.
        with self.assertRaises(HoldoutError):
            self.approve("reveal", a["preregistration"], "A-reveal")
        # An approval ID already bound to study Other cannot be replayed for this study.
        self.approve("derive", b["preregistration"], "A-shared", study="Other")
        with self.assertRaises(HoldoutError):
            self.approve("derive", a["preregistration"], "A-shared")
        with self.assertRaises(HoldoutError):
            Holdout(self.l0).derive(STUDY)
        # A hand-written record that names this object but another study's scope is ignored.
        ledger = Holdout(self.l0).ledger
        forged = {"id": "A-forged", "subject": "Claude，依 D-006", "decision": "D-006",
                  "object": a["preregistration"], "scope": {"action": "holdout.derive", "study": "Other"},
                  "issued_utc_ms": 0, "expires_utc_ms": 2**53 - 1}
        ledger.append("approvals", forged, "A-forged")
        forged2 = dict(forged, id="A-forged2", scope={"action": "holdout.reveal", "study": STUDY})
        ledger.append("approvals", forged2, "A-forged2")
        forged3 = dict(forged, id="A-forged3", scope={"action": "holdout.derive", "study": STUDY},
                       object="sha256:" + "0" * 64)
        ledger.append("approvals", forged3, "A-forged3")
        with self.assertRaises(HoldoutError):
            Holdout(self.l0).derive(STUDY)
        self.assertEqual(registrations(self.service), [])

    def test_expired_and_future_dated_approvals(self):
        a = self.preregister()
        self.approve("derive", a["preregistration"], "A-short", ttl_ms=1000)
        with patch.object(svc, "now_ms", lambda: now_ms() + 10_000):
            with self.assertRaises(HoldoutError):
                Holdout(self.l0).derive(STUDY)
        with patch.object(svc, "now_ms", lambda: now_ms() - 10_000):
            with self.assertRaises(HoldoutError):
                Holdout(self.l0).derive(STUDY)
        self.assertEqual(registrations(self.service), [])

    def test_approval_lapsing_mid_derivation_publishes_nothing(self):
        a = self.preregister()
        self.approve("derive", a["preregistration"], "A-lapse", ttl_ms=60_000)
        base = now_ms()
        clock = iter([base, base + 3_600_000])
        with patch.object(svc, "now_ms", lambda: next(clock)):
            with self.assertRaises(HoldoutError):
                Holdout(self.l0).derive(STUDY)
        self.assertEqual(Holdout(self.l0).ledger.records("holdout-batches"), [])
        self.approve("derive", a["preregistration"], "A-fresh")
        result = Holdout(self.l0).derive(STUDY)
        manifest, _, _ = d.derive_batch(d.freeze_plan(small_plan()), self.salt())
        self.assertEqual(result["batch"], d.canonical_digest(manifest))

    def test_changes_after_approval_are_refused(self):
        a = self.preregister()
        self.approve("derive", a["preregistration"], "A-change")
        for claim, plan in ((CLAIM + " (amended)", small_plan()), (CLAIM, small_plan(count=2))):
            with self.subTest(claim=claim):
                with self.assertRaises(HoldoutError):
                    self.preregister(plan, claim=claim)
        # A pinned generator source that changes after approval refuses derivation.
        shadow = self.base / "shadow"
        gen = shadow / "packages/scheduling/generator"
        shutil.copytree(d.GEN, gen, ignore=shutil.ignore_patterns("__pycache__", "tests"))
        shadowed = (patch.object(d, "ROOT", shadow), patch.object(d, "GEN", gen),
                    patch.object(d, "HOLD", gen / "v1/holdout"))
        for p in shadowed:
            p.start()
        try:  # control: the unmodified shadow copy pins exactly the same inputs
            self.assertEqual(d.freeze_plan(small_plan()), d.freeze_plan(d.freeze_plan(small_plan())))
            control = d.freeze_plan(small_plan())
        finally:
            for p in shadowed:
                p.stop()
        self.assertEqual(control, d.freeze_plan(small_plan()))
        with (gen / "core.py").open("a") as f:
            f.write("\n# changed after approval\n")
        with patch.object(d, "ROOT", shadow), patch.object(d, "GEN", gen), \
                patch.object(d, "HOLD", gen / "v1/holdout"):
            with self.assertRaises(ValueError):
                Holdout(self.l0).derive(STUDY)
        self.assertEqual(registrations(self.service), [])


class RefusalMessages(HoldoutCase):
    def test_refusals_never_contain_the_salt(self):
        reg, _ = self.derived()
        secret = self.salt()
        messages = []

        def capture(fn, *args):
            try:
                fn(*args)
            except Exception as exc:  # noqa: BLE001 - every refusal type is inspected
                messages.append(f"{type(exc).__name__}: {exc!s} {exc!r} {exc.__cause__!r}")

        h = Holdout(self.l0)
        capture(h.preregister, STUDY, CLAIM + "x", small_plan())
        capture(h.approve, STUDY, "derive", "sha256:" + "0" * 64, "A-bad", now_ms() + 1000)
        capture(h.retire, STUDY, self.base / "x.json")
        capture(h.derive, "Missing")
        # Tamper with the committed salt: the integrity refusal must not echo either value.
        path = h.salt_path(STUDY)
        path.chmod(0o600)
        original = path.read_bytes()
        path.write_bytes(bytes(32))
        capture(h.derive, STUDY)
        path.write_bytes(original)
        with patch.object(d, "_public_signatures", return_value={("exact", "sha256:" + "f" * 64)}):
            capture(lambda: d.derive_batch(d.freeze_plan(small_plan()), secret))
        self.assertGreaterEqual(len(messages), 5)
        self.assertFalse(any(contains_secret(m.encode(), secret) for m in messages))

    def test_cli_refusal_prints_type_only(self):
        reg, _ = self.derived()
        secret = self.salt()
        for argv in (("--l0", self.l0, "approve", STUDY, "--action", "reveal", "--target", reg["preregistration"],
                      "--id", "A-x", "--expires-ms", now_ms() + 60_000),
                     ("--l0", self.l0, "retire", STUDY, "--out", self.base / "r.json"),
                     ("--l0", self.l0, "derive", "Missing")):
            result = self.cli(*argv)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, b"")
            self.assertRegex(result.stderr, rb"^holdout operation refused: [A-Za-z]+\n$")
            self.assertFalse(contains_secret(result.stdout + result.stderr, secret))


class HiddenIdentifiersInExceptions(HoldoutCase):
    """RED R21-S4: the class docstring promises no hidden identifiers; ledger errors carry them."""

    def test_integrity_errors_do_not_name_holdout_instances(self):
        self.derived()
        runner = Runner(self.service.runner_path(STUDY))
        members = [r["instance"] for r in runner.ledger.records("registered")]
        (runner.ledger.objects / members[0][7:]).unlink()
        with self.assertRaises(Exception) as caught:
            Holdout(self.l0).derive(STUDY)
        text = f"{caught.exception!s} {caught.exception!r}"
        self.assertFalse(any(m in text or m[7:] in text for m in members),
                         "holdout instance digest disclosed in an exception message")


SOLVER = b"""\
import json, os, pathlib
found = {}
for parent in [pathlib.Path.cwd(), *pathlib.Path.cwd().parents]:
    for name in ("secrets", "holdout-secrets"):  # post-fix and pre-fix layouts
        if (parent / name).is_dir():
            for f in (parent / name).glob("*/salt"):
                found[f.parent.name] = f.read_bytes().hex()
params = json.loads((pathlib.Path(os.environ["LAB_INPUT"]) / "params.json").read_text())["params"]
pathlib.Path(params["exfil"]).write_text(json.dumps(found))
"""


def local_exfil_run(runner, exfil):
    (reg,) = runner.ledger.records("registered")[:1]
    spec = json.loads((ROOT / "spec/schema-v3/examples/runtime/runspec.json").read_bytes())
    spec.update(instances=[reg["instance"]], rules=reg["rules"], seeds=[1],
                params={"exfil": str(exfil)}, idempotency_key="r21-exfil",
                package=runner.ledger.put(b'{"name":"r21-exfil"}'))
    spec["artifact"] = {"bundle": runner.bundle({"solver.py": SOLVER}),
                        "entry": [sys.executable, "solver.py"], "resources": []}
    spec["protocol"].update(min_interval_ms=0, close_tolerance_ms=1500)
    spec["budget"].update(wall_seconds=10, total_wall_seconds=10, cpu_seconds=10)
    result = runner.submit(spec)
    assert not result["errors"], result
    (run_id,) = result["new"]
    runner.run(run_id)
    return set(json.loads(exfil.read_text()).values()) if exfil.exists() else set()


class PrivateRunnerBackend(HoldoutCase):
    """R21-M3 (revised in review-holdout-2, the first version's probe looked only for the pre-fix
    directory name): no supported path executes holdout code outside Docker."""

    def test_candidate_in_private_runner_cannot_read_salts(self):
        from lab.runner.backend import LocalProcessBackend
        from lab.runner.docker_backend import DockerBackend
        self.derived()
        h = Holdout(self.l0)
        # The service's own handle (formerly service.py:133) cannot execute anything.
        handle = h._registry(STUDY)
        with self.assertRaises(HoldoutError):
            local_exfil_run(handle, self.base / "exfil.json")
        self.assertFalse((self.base / "exfil.json").exists())
        # The factory accepts only the real DockerBackend.
        for backend in (LocalProcessBackend(), None):
            with self.assertRaises(HoldoutError):
                h.runner(STUDY, backend)
        self.assertIs(type(h.runner(STUDY, DockerBackend()).backend), DockerBackend)
        # Salts and Runner state are disjoint subtrees.
        runner_root = h.runner_path(STUDY).resolve()
        for study in (STUDY,):
            self.assertFalse(h.salt_path(study).resolve().is_relative_to(runner_root))


if __name__ == "__main__":
    unittest.main()
