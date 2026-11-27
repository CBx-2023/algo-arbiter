"""MVP study document (lab/mvp-study@1) and the append-only stage ledger of one study.

A study lives in its own private root (0700, outside git and synchronized storage):

    <root>/study.json      the preregistered study document, written once (O_EXCL), digest bound into the holdout claim
    <root>/ledger/         stage records + content-addressed copies of the candidate and baseline files
    <root>/holdout/        holdout authority (secret salt, approvals, private Runner L0)
    <root>/seat/           the seat phase (D3 daemon L0, workspace, gateway meter)
    <root>/release/        the retirement release file (outside the holdout authority, as storage.release_path requires)
    <root>/report/         report.md + report.json
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

from lab.holdout.storage import private_root
from lab.ledger import IntegrityError, Ledger
from packages.scheduling.generator.spec import canonical_digest as digest, canonical_jcs as encode

STUDY_SCHEMA = "lab/mvp-study@1"
CLAIM_PREFIX = "lab/mvp-study@1 "
STAGES = "mvp-stages"
REPO_ROOT = Path(__file__).resolve().parents[2]
BGA_FILES = ("solvers/bga/__init__.py", "solvers/bga/__main__.py", "solvers/bga/model.py",
             "solvers/bga/decoder.py", "solvers/bga/bga.py", "solvers/bga/cli.py")
BGA_ENTRY = ["python3", "-B", "-m", "solvers.bga"]
SEEDS = [1001, 1002, 1003]
MODES = {
    "fake": {"bga_params": {"pop_size": 10, "max_iter": 10, "decoder": "faithful"}, "n": 6,
             "eval_budget": {"cpu_seconds": 60, "wall_seconds": 45, "total_wall_seconds": 60, "mem_mib": 512},
             "eval_concurrency": 4,
             "seat_model": "scripted-fake", "token_budget": {"lite": 200_000, "pi": 1_500_000}},
    "real": {"bga_params": {"pop_size": 40, "max_iter": 100, "decoder": "faithful"}, "n": 10,
             "eval_budget": {"cpu_seconds": 240, "wall_seconds": 180, "total_wall_seconds": 420, "mem_mib": 512},
             "eval_concurrency": 2,      # D-019: halve concurrent Docker churn on the real evaluation
             "seat_model": "deepseek-flash", "token_budget": {"lite": 200_000, "pi": 1_500_000}},
}


class StudyError(ValueError):
    pass


def now_ms():
    return int(time.time() * 1000)


def sha256_hex(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def holdout_plan(n: int) -> dict:
    """Nine holdout members: one draw in each (m, L) stratum at the given n (pilot_plan() for n=6)."""
    from lab.holdout.derivation import PLAN
    return {"schema": PLAN, "rules_id": "ding-m0-per-unit-at-batch-none",
            "strata": [{"n": n, "m": m, "L": loops, "count": 1} for m in (3, 6, 10) for loops in (1, 2, 5)]}


def baseline_files() -> dict[str, bytes]:
    return {rel: (REPO_ROOT / rel).read_bytes() for rel in BGA_FILES}


HARNESSES = ("pi", "lite")      # pi: open-source pi coding agent (D-016); lite: lab-lite-agent


def build_study(study: str, mode: str, rule: dict, *, dev_cases=None, harness: str = "pi") -> dict:
    if mode not in MODES:
        raise StudyError(f"unknown mode {mode!r}")
    if harness not in HARNESSES:
        raise StudyError(f"unknown seat harness {harness!r}")
    cfg = MODES[mode]
    files = baseline_files()
    return {
        "schema": STUDY_SCHEMA,
        "study": study,
        "mode": mode,
        "claim": ("在预登记的 holdout 上，席位在 dev 上修改并冻结的 BGA 求解器，"
                  "在相同入口、参数与预算下，目标值显著优于原版 BGA（按 rule 判定）。"),
        "candidate": {"source": "the seat's frozen freeze_receipt bundle, accepted on its acceptance card",
                      "entry": BGA_ENTRY, "params": cfg["bga_params"],
                      "note": "entry/params/budget are fixed by this study for both arms; the seat can only change code"},
        "baseline": {"files": {rel: sha256_hex(raw) for rel, raw in files.items()},
                     "entry": BGA_ENTRY, "params": cfg["bga_params"]},
        "holdout_plan": holdout_plan(cfg["n"]),
        "seeds": SEEDS,
        "eval_budget": cfg["eval_budget"],
        "eval_concurrency": cfg["eval_concurrency"],
        "rule": rule,
        "seat": {"harness": harness, "model": cfg["seat_model"], "token_budget": cfg["token_budget"][harness],
                 "dev_cases": dev_cases, "may_edit_code": True},
        "no_candidate": "if the seat delivers no accepted artifact, the study ends as no_candidate; holdout is never derived",
    }


class StudyRoot:
    def __init__(self, root: Path):
        self.root = private_root(root)
        self.ledger = Ledger(self.root / "ledger")
        for sub in ("release", "report"):
            d = self.root / sub
            d.mkdir(mode=0o700, exist_ok=True)

    @property
    def holdout(self) -> Path:
        return self.root / "holdout"

    @property
    def seat(self) -> Path:
        return self.root / "seat"

    @property
    def study_path(self) -> Path:
        return self.root / "study.json"

    def write_study(self, doc: dict) -> str:
        """Write the study document exactly once; a rerun must present byte-identical content."""
        raw = encode(doc)
        try:
            fd = os.open(self.study_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            if self.study_path.read_bytes() != raw:
                raise StudyError("study.json already exists with different content; a study is immutable")
        else:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
        self.ledger.put(raw)
        return digest(doc)

    def load_study(self) -> dict:
        doc = json.loads(self.study_path.read_bytes())
        rec = self.stage("preregistered")
        if rec and digest(doc) != rec["study_doc"]:
            raise IntegrityError("study.json changed after preregistration")
        return doc

    # ------------------------------------------------------------------ stages
    def stage(self, name: str):
        hits = [r for r in self.ledger.records(STAGES) if r.get("stage") == name]
        if len(hits) > 1:
            raise IntegrityError(f"duplicate stage record {name}")
        return hits[0] if hits else None

    def record(self, name: str, **fields) -> dict:
        rec = {"stage": name, **fields}
        status = self.ledger.append(STAGES, rec, name)
        if status == "conflict":
            raise IntegrityError(f"stage {name} already recorded with different content")
        return self.stage(name)

    def put_files(self, files: dict[str, bytes]) -> dict[str, str]:
        return {rel: self.ledger.put(raw) for rel, raw in sorted(files.items())}

    def get_files(self, refs: dict[str, str]) -> dict[str, bytes]:
        out = {}
        for rel, ref in refs.items():
            raw = self.ledger.get(ref)
            if sha256_hex(raw) != ref:
                raise IntegrityError(f"stored file {rel} does not match its digest")
            out[rel] = raw
        return out
