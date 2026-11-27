"""Shared helpers for the R21 holdout adversarial suite (docs/discussion/r21-holdout-review.md).

Every L0 lives in a fresh mkdtemp directory outside the repository. Salts used
here are throwaway test salts; nothing reads ~/.sapper-lab.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lab.holdout import derivation as d  # noqa: E402
from lab.holdout.service import Holdout  # noqa: E402

PY = sys.executable
STUDY = "R21"
CLAIM = "R21 adversarial review fixture"


def now_ms():
    return time.time_ns() // 1_000_000


def small_plan(count=1, strata=2):
    plan = d.pilot_plan()
    plan["strata"] = [dict(s, count=count) for s in plan["strata"][:strata]]
    return plan


def encodings(secret: bytes):
    """Every complete textual form of a salt that a leak would plausibly use."""
    return {secret, secret.hex().encode(), secret.hex().upper().encode(),
            base64.b64encode(secret), base64.b64encode(secret).rstrip(b"="),
            base64.urlsafe_b64encode(secret), base64.urlsafe_b64encode(secret).rstrip(b"="),
            json.dumps(list(secret)).encode(), json.dumps(list(secret), separators=(",", ":")).encode()}


def contains_secret(blob: bytes, secret: bytes) -> bool:
    return any(n in blob for n in encodings(secret))


class HoldoutCase(unittest.TestCase):
    """A fresh private L0 per test, outside the repository."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="r21-holdout-")).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.assertFalse(self.base.is_relative_to(ROOT.resolve()))
        self.l0 = self.base / "l0"
        self.service = Holdout(self.l0)

    def preregister(self, plan=None, study=STUDY, claim=CLAIM):
        return Holdout(self.l0).preregister(study, claim, plan or small_plan())

    def approve(self, action, target, approval_id, study=STUDY, ttl_ms=600_000):
        return Holdout(self.l0).approve(study, action, target, approval_id, now_ms() + ttl_ms)

    def derived(self, plan=None, study=STUDY):
        reg = self.preregister(plan, study)
        self.approve("derive", reg["preregistration"], f"A-{study}-derive", study)
        return reg, Holdout(self.l0).derive(study)

    def salt(self, study=STUDY):
        return self.service.salt_path(study).read_bytes()

    def all_files(self):
        return [p for p in self.base.rglob("*") if p.is_file() and not p.is_symlink()]

    def cli(self, *argv, env=None):
        return subprocess.run([PY, "-B", "-m", "lab.holdout", *map(str, argv)], cwd=ROOT,
                              capture_output=True, timeout=120, env=env)
