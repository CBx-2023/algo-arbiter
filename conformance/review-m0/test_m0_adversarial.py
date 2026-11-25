"""M0-IA independent adversarial assertions (see docs/discussion/r16-agy-m0.md).

Convention (matching conformance/review-wp9/):
  - Only public CLI (`python -m lab.cli`) and public `lab.*` APIs are exercised.
  - A GREEN test confirms a property holds beyond what `lab/m0/acceptance.py` checks.
  - A RED test is a minimal reproducible counterexample / unfixed finding.
  - WP2 (`lab/sandbox`) container isolation is explicitly recused (deferred to Codex).
"""
from __future__ import annotations

import copy
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lab.ledger import IntegrityError, Ledger  # noqa: E402
from lab.m0.acceptance import SOLVER, _odd_pair, _runspec  # noqa: E402
from lab.notes import ProjectionError, load_sapper, publish_notes  # noqa: E402
from lab.notes.adapter import graph_identity, note_data, note_description  # noqa: E402
from lab.referee import Referee, RefereeError  # noqa: E402
from lab.runner import Runner, RunnerError  # noqa: E402
from lab.runner.docker_backend import DockerBackend  # noqa: E402

PY = sys.executable
PKG = ROOT / "packages" / "scheduling"


def _cli(*args, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        [PY, "-B", "-m", "lab.cli", *map(str, args)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _rmtree_safe(path: Path) -> None:
    if not path.exists():
        return
    try:
        shutil.rmtree(path)
    except PermissionError:
        for dirpath, _, filenames in os.walk(path):
            try:
                os.chmod(dirpath, 0o700)
            except OSError:
                pass
            for fn in filenames:
                try:
                    os.chmod(os.path.join(dirpath, fn), 0o600)
                except OSError:
                    pass
        shutil.rmtree(path, ignore_errors=False)


def _make_l0(parent: Path, name: str = "l0") -> Path:
    d = parent / name
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def _odd_pair_optimal_bytes() -> bytes:
    cat = json.loads((PKG / "releases/tiny-v1.1/catalog.json").read_text("utf-8"))
    entry = next(x for x in cat["entries"] if x["name"] == "odd-pair")
    ref_path = (
        PKG
        / "refs"
        / entry["instance"]["sha256"][7:]
        / entry["rules"]["sha256"][7:]
        / "tiny-v1.1"
        / "reference.json"
    )
    ref = json.loads(ref_path.read_text("utf-8"))
    return (PKG / ref["optimal"]["schedule"]["path"]).read_bytes()


def _concurrent_submit_worker(l0_str: str, spec: dict, barrier, queue) -> None:
    sys.path.insert(0, str(ROOT))
    from lab.runner import Runner as WorkerRunner

    barrier.wait(10)
    try:
        res = WorkerRunner(Path(l0_str)).submit(spec)
        queue.put(("ok", res))
    except Exception as exc:
        queue.put(("err", f"{type(exc).__name__}: {exc}"))


def _concurrent_judge_worker(l0_str: str, run_id: str, barrier, queue) -> None:
    barrier.wait(10)
    proc = _cli("judge", run_id, "--l0", l0_str)
    queue.put((proc.returncode, proc.stdout, proc.stderr))


def _concurrent_project_worker(l0_str: str, graph_str: str, barrier, queue) -> None:
    sys.path.insert(0, str(ROOT))
    from lab.ledger import Ledger as WorkerLedger
    from lab.notes import load_sapper as worker_sapper, publish_notes as worker_publish

    sap = worker_sapper()
    barrier.wait(10)
    try:
        res = worker_publish(WorkerLedger(Path(l0_str) / "ledger"), Path(l0_str), Path(graph_str), sap)
        queue.put(("ok", res))
    except Exception as exc:
        queue.put(("err", f"{type(exc).__name__}: {exc}"))


class _TempDirTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.td = Path(tempfile.mkdtemp(prefix="m0-ia-test-"))
        os.chmod(self.td, 0o700)
        self.addCleanup(_rmtree_safe, self.td)


class TestC3RefereeRecomputation(_TempDirTestCase):
    """C3 adversarial checks: forged claimed_objective, multi-valid selection, R.bytes & CAS integrity."""

    def test_referee_recomputes_forged_low_claim_and_selects_true_optimum(self) -> None:
        l0 = _make_l0(self.td)
        inst, rules, good, bad, _ = _odd_pair()
        forged_obj = json.loads(good)
        forged_obj["claimed_objective"] = 1  # forged impossibly low claim; true objective is 10
        forged_bytes = json.dumps(forged_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
        opt_bytes = _odd_pair_optimal_bytes()  # proven optimal objective = 9

        runner = Runner(l0)
        files = {
            "solve.py": SOLVER,
            "bad.json": bad,
            "forged.json": forged_bytes,
            "opt.json": opt_bytes,
            "plan.json": json.dumps(
                {"files": ["bad.json", "forged.json", "opt.json"], "gap": 0.05, "tail": 0.1}
            ).encode("utf-8"),
        }
        rid = runner.submit(_runspec(runner, inst, rules, files, False, 3, "m0-ia:c3:recompute"))["new"][0]
        outcome = runner.run(rid)
        self.assertEqual(outcome["state"], "completed")

        proc = _cli("judge", rid, "--l0", l0)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)

        ref = Referee(l0)
        verdicts = {v["candidate_seq"]: v for v in ref.ledger.records("verdicts") if v["run_id"] == rid}
        self.assertEqual(verdicts[1]["status"], "infeasible")
        self.assertEqual(verdicts[2]["status"], "valid")
        self.assertEqual(verdicts[2]["claimed_objective"], 1)
        self.assertEqual(verdicts[2]["objective"], 10)
        self.assertFalse(verdicts[2]["objective_matches_claim"])
        self.assertEqual(verdicts[3]["status"], "valid")
        self.assertEqual(verdicts[3]["objective"], 9)
        self.assertTrue(verdicts[3]["objective_matches_claim"])
        self.assertTrue(all(ref.verify_signature(v) for v in verdicts.values()))
        # True optimum (seq 3, obj 9) must beat earlier valid (seq 2, forged claim 1 / true 10).
        self.assertEqual(out["selection"]["outcome"], "selected")
        self.assertEqual(out["selection"]["selected_seq"], 3)

    def test_oversize_candidate_rejected_without_poisoning_valid_and_cas_tamper_detected(self) -> None:
        l0 = _make_l0(self.td)
        inst, rules, good, _, objective = _odd_pair()
        # Larger than byte_bound(odd-pair) (~74 KiB), smaller than protocol max_candidate_bytes (4 MiB).
        oversize = b" " * 90000 + good
        runner = Runner(l0)
        files = {
            "solve.py": SOLVER,
            "oversize.json": oversize,
            "good.json": good,
            "plan.json": json.dumps({"files": ["oversize.json", "good.json"], "gap": 0.05, "tail": 0.1}).encode("utf-8"),
        }
        rid = runner.submit(_runspec(runner, inst, rules, files, False, 3, "m0-ia:c3:oversize"))["new"][0]
        runner.run(rid)

        proc = _cli("judge", rid, "--l0", l0)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["verdicts"]["1"]["status"], "resource_limit")
        self.assertEqual(out["verdicts"]["2"]["status"], "valid")
        self.assertEqual(out["verdicts"]["2"]["objective"], objective)
        self.assertEqual(out["selection"]["selected_seq"], 2)

        # Corrupt a stored verdict object in CAS -> ledger verify must fail closed.
        ledger = Ledger(l0 / "ledger")
        first_entry = json.loads(
            (l0 / "ledger" / "streams" / "verdicts.jsonl").read_text("utf-8").splitlines()[0]
        )
        obj_file = l0 / "ledger" / "objects" / first_entry["object"][7:]
        obj_file.write_bytes(obj_file.read_bytes() + b" ")
        with self.assertRaises(IntegrityError):
            ledger.verify()
        p_verify = _cli("ledger", "verify", "--l0", l0)
        self.assertNotEqual(p_verify.returncode, 0)


class TestC4RecoveryAndSinglePublication(_TempDirTestCase):
    """C4 adversarial checks: Docker SIGKILL recovery, concurrent judge, retry deadline, mixed-backend recovery."""

    def test_docker_sigkill_recover_preserves_deadline_and_single_verdict(self) -> None:
        l0 = _make_l0(self.td)
        inst, rules, good, bad, _ = _odd_pair()
        runner = Runner(l0, backend=DockerBackend())
        files = {
            "solve.py": SOLVER,
            "good.json": good,
            "bad.json": bad,
            "plan.json": json.dumps({"files": ["good.json", "bad.json", "good.json"], "gap": 0.3}).encode("utf-8"),
        }
        rid = runner.submit(_runspec(runner, inst, rules, files, True, 3, "m0-ia:c4:docker-recover"))["new"][0]
        child = subprocess.Popen(
            [PY, "-B", "-m", "lab.cli", "run", "start", rid, "--l0", str(l0), "--backend", "docker"],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        t0 = time.monotonic()
        while time.monotonic() - t0 < 10 and not runner.ledger.records("manifests"):
            time.sleep(0.05)
        self.assertTrue(runner.ledger.records("manifests"), "manifest not sealed before SIGKILL")
        time.sleep(0.6)
        child.send_signal(signal.SIGKILL)
        child.wait(timeout=10)

        sealed_deadline = runner.ledger.records("manifests")[0]["deadline_ms"]
        time.sleep(0.5)
        p_rec = _cli("run", "recover", "--l0", l0, "--backend", "docker")
        self.assertEqual(p_rec.returncode, 0, p_rec.stderr)

        closes = runner.ledger.records("attempt-close")
        recs = runner.ledger.records("receipts")
        self.assertEqual(len(closes), 1)
        self.assertEqual(closes[0]["deadline_ms"], sealed_deadline)
        self.assertTrue(closes[0]["within_tolerance"], closes[0])
        acc = [r for r in recs if r["status"] == "accepted"]
        self.assertGreater(len(acc), 0, "must have non-zero accepted receipts (avoid vacuous truth)")
        self.assertEqual(len([r["capture_id"] for r in recs]), len({r["capture_id"] for r in recs}))

        p_j1 = _cli("judge", rid, "--l0", l0)
        p_j2 = _cli("judge", rid, "--l0", l0)
        self.assertEqual(p_j1.returncode, 0, p_j1.stderr)
        self.assertEqual(p_j2.returncode, 0, p_j2.stderr)
        j1, j2 = json.loads(p_j1.stdout), json.loads(p_j2.stdout)
        self.assertTrue(all(v["ledger"] == ["new", "new"] for v in j1["verdicts"].values()))
        self.assertTrue(all(v["ledger"] == ["existing", "existing"] for v in j2["verdicts"].values()))
        self.assertEqual(j1["selection"]["outcome"], "selected")
        self.assertEqual(j2["selection"]["ledger"], "existing")
        self.assertEqual(len(Referee(l0).ledger.records("verdicts")), len(acc))

    def test_mid_judging_interruption_and_concurrent_cli_judge_publish_once(self) -> None:
        l0 = _make_l0(self.td)
        inst, rules, good, bad, _ = _odd_pair()
        runner = Runner(l0)
        files = {
            "solve.py": SOLVER,
            "good.json": good,
            "bad.json": bad,
            "plan.json": json.dumps({"files": ["good.json", "bad.json"], "gap": 0.05, "tail": 0.1}).encode("utf-8"),
        }
        rid = runner.submit(_runspec(runner, inst, rules, files, False, 3, "m0-ia:c4:mid-judge"))["new"][0]
        runner.run(rid)
        acc = [r for r in runner.ledger.records("receipts") if r["status"] == "accepted"]
        self.assertEqual(len(acc), 2)

        # Publish only the first verdict, simulate restart, then race two concurrent `lab judge` processes.
        ref = Referee(l0)
        self.assertEqual(ref.publish_verdict(ref.judge_capture(rid, 1, acc[0]["capture_id"])), ["new", "new"])

        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(2)
        q = ctx.Queue()
        ps = [ctx.Process(target=_concurrent_judge_worker, args=(str(l0), rid, barrier, q)) for _ in range(2)]
        for p in ps:
            p.start()
        for p in ps:
            p.join(30)
            self.assertEqual(p.exitcode, 0)
        outs = [q.get(timeout=5) for _ in ps]
        for rc, _, err in outs:
            self.assertEqual(rc, 0, err)
        parsed = [json.loads(out) for _, out, _ in outs]
        # seq 1 must be existing in both; seq 2 must be new in exactly one and existing in the other.
        self.assertEqual([d["verdicts"]["1"]["ledger"] for d in parsed], [["existing", "existing"], ["existing", "existing"]])
        seq2_states = sorted(d["verdicts"]["2"]["ledger"] for d in parsed)
        self.assertEqual(seq2_states, [["existing", "existing"], ["new", "new"]])
        self.assertEqual(len(Referee(l0).ledger.records("verdicts")), 2)
        self.assertEqual(len(Referee(l0).ledger.records("selections")), 1)
        self.assertTrue(Ledger(l0 / "ledger").verify())

    def test_retry_attempt2_and_reentry_obey_d007_and_cannot_extend_deadline(self) -> None:
        """D-007: attempt 1 re-entry is idempotent; timeout/completed refuse attempt 2 without writing ledger state;
        an infra_failure retry within original budget cannot extend the sealed deadline."""
        # Case A: timeout -> attempt 1 re-entry returns original outcome; attempt 2 is refused (no plan/manifest/launch).
        l0_t = _make_l0(self.td, "l0-timeout")
        inst, rules, good, _, _ = _odd_pair()
        runner_t = Runner(l0_t)
        files_t = {
            "solve.py": SOLVER,
            "good.json": good,
            "plan.json": json.dumps({"files": ["good.json"], "gap": 0.05, "tail": 10.0}).encode("utf-8"),
        }
        spec_t = _runspec(runner_t, inst, rules, files_t, False, 2, "m0-ia:c4:d007-timeout")
        spec_t["budget"]["total_wall_seconds"] = 10
        rid_t = runner_t.submit(spec_t)["new"][0]
        o1 = runner_t.run(rid_t, attempt=1)
        self.assertEqual(o1["state"], "timeout")

        o1_again = runner_t.run(rid_t, attempt=1)
        self.assertEqual(o1_again, o1)
        self.assertEqual(len(runner_t.ledger.records("manifests")), 1)

        with self.assertRaises(RunnerError):
            runner_t.run(rid_t, attempt=2)
        self.assertEqual([x for x in runner_t.ledger.records("attempt-plans") if x["attempt"] == 2], [])
        self.assertEqual([x for x in runner_t.ledger.records("manifests") if x["attempt"] == 2], [])
        self.assertEqual([x for x in runner_t.ledger.records("launch-intents") if x["attempt"] == 2], [])

        # Case B: completed (well before deadline) -> attempt 2 is also refused (no second selection for same run_id).
        l0_c = _make_l0(self.td, "l0-completed")
        runner_c = Runner(l0_c)
        files_c = {
            "solve.py": SOLVER,
            "good.json": good,
            "plan.json": json.dumps({"files": ["good.json"], "gap": 0.02, "tail": 0.05}).encode("utf-8"),
        }
        spec_c = _runspec(runner_c, inst, rules, files_c, False, 5, "m0-ia:c4:d007-completed")
        spec_c["budget"]["total_wall_seconds"] = 15
        rid_c = runner_c.submit(spec_c)["new"][0]
        oc1 = runner_c.run(rid_c, attempt=1)
        self.assertEqual(oc1["state"], "completed")
        with self.assertRaises(RunnerError):
            runner_c.run(rid_c, attempt=2)
        self.assertEqual([x for x in runner_c.ledger.records("attempt-plans") if x["attempt"] == 2], [])
        self.assertEqual([x for x in runner_c.ledger.records("manifests") if x["attempt"] == 2], [])

        # Case C: infra_failure before absolute deadline -> attempt 2 allowed but deadline never extends past attempt 1.
        l0_i = _make_l0(self.td, "l0-infra")
        runner_i = Runner(l0_i)
        spec_i = _runspec(runner_i, inst, rules, {"solve.py": SOLVER}, False, 5, "m0-ia:c4:d007-infra")
        spec_i["artifact"]["entry"] = ["/nonexistent-m0-ia-binary"]
        spec_i["budget"]["total_wall_seconds"] = 15
        rid_i = runner_i.submit(spec_i)["new"][0]
        oi1 = runner_i.run(rid_i, attempt=1)
        self.assertEqual(oi1["state"], "infra_failure")
        d1 = runner_i.ledger.records("manifests")[0]["deadline_ms"]
        oi2 = runner_i.run(rid_i, attempt=2)
        self.assertEqual(oi2["state"], "infra_failure")
        m2 = next(m for m in runner_i.ledger.records("manifests") if m["attempt"] == 2)
        self.assertLessEqual(m2["deadline_ms"], d1)

    def test_mixed_local_and_docker_interrupted_runs_must_both_recover(self) -> None:
        """Regression (r16 F3): Runner.recover() recovers its own backend and reports foreign attempts read-only."""
        l0 = _make_l0(self.td)
        inst, rules, good, _, _ = _odd_pair()
        files = {
            "solve.py": SOLVER,
            "good.json": good,
            "plan.json": json.dumps({"files": ["good.json"], "gap": 0.1}).encode("utf-8"),
        }
        r_dk = Runner(l0, backend=DockerBackend())
        rid_dk = r_dk.submit(_runspec(r_dk, inst, rules, files, True, 3, "m0-ia:c4:mix-dk"))["new"][0]
        r_lo = Runner(l0)
        rid_lo = r_lo.submit(_runspec(r_lo, inst, rules, files, False, 3, "m0-ia:c4:mix-lo"))["new"][0]

        c_dk = subprocess.Popen(
            [PY, "-B", "-m", "lab.cli", "run", "start", rid_dk, "--l0", str(l0), "--backend", "docker"],
            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        t0 = time.monotonic()
        while time.monotonic() - t0 < 10 and not r_dk.ledger.records("manifests"):
            time.sleep(0.05)
        c_lo = subprocess.Popen(
            [PY, "-B", "-m", "lab.cli", "run", "start", rid_lo, "--l0", str(l0), "--backend", "local"],
            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        while time.monotonic() - t0 < 10 and len(r_dk.ledger.records("manifests")) < 2:
            time.sleep(0.05)
        time.sleep(0.3)
        c_dk.send_signal(signal.SIGKILL)
        c_lo.send_signal(signal.SIGKILL)
        c_dk.wait(timeout=10)
        c_lo.wait(timeout=10)

        try:
            p_lo = _cli("run", "recover", "--l0", l0, "--backend", "local")
            self.assertEqual(p_lo.returncode, 0, f"local recover aborted on docker plan: {p_lo.stderr}")
            lo_rows = json.loads(p_lo.stdout)
            self.assertTrue(
                any(x.get("run_id") == rid_dk and x.get("state") == "pending_other_backend" for x in lo_rows),
                lo_rows,
            )
            p_dk = _cli("run", "recover", "--l0", l0, "--backend", "docker")
            self.assertEqual(p_dk.returncode, 0, f"docker recover aborted on local plan: {p_dk.stderr}")
            closes = {c["run_id"] for c in r_lo.ledger.records("attempt-close")}
            self.assertEqual(closes, {rid_dk, rid_lo})
        finally:
            try:
                DockerBackend().kill(l0 / "attempts" / rid_dk / "1")
            except Exception:
                pass


class TestC4RefereeSignerLocking(_TempDirTestCase):
    """Regression (r16 F4): pinned Referee signer refuses divergent signers and preserves attempt selectability."""

    def test_mismatched_referee_signer_cannot_poison_attempt_selection(self) -> None:
        l0 = _make_l0(self.td)
        inst, rules, good, bad, _ = _odd_pair()
        runner = Runner(l0)
        files = {
            "solve.py": SOLVER,
            "good.json": good,
            "bad.json": bad,
            "plan.json": json.dumps({"files": ["good.json", "bad.json"], "gap": 0.05, "tail": 0.1}).encode("utf-8"),
        }
        rid = runner.submit(_runspec(runner, inst, rules, files, False, 3, "m0-ia:c4:signer"))["new"][0]
        runner.run(rid)
        acc = [r for r in runner.ledger.records("receipts") if r["status"] == "accepted"]
        self.assertEqual(len(acc), 2)

        ref_main = Referee(l0)
        self.assertEqual(ref_main.publish_verdict(ref_main.judge_capture(rid, 1, acc[0]["capture_id"])), ["new", "new"])

        # A second Referee instance using a different signer name against the same L0 must be refused
        # (just like mismatched key_id is refused), and must never poison the attempt so `lab judge` fails.
        with self.assertRaises(
            RefereeError,
            msg="Referee accepted divergent signer name over existing L0 history and published a conflicting verdict",
        ):
            ref_alt = Referee(l0, signer="referee-alt")
            v2_alt = ref_alt.judge_capture(rid, 1, acc[1]["capture_id"])
            ref_alt.publish_verdict(v2_alt)
        # Even after the rejected alternate-signer attempt, `lab judge` with the default signer must still succeed.
        p_judge = _cli("judge", rid, "--l0", l0)
        self.assertEqual(p_judge.returncode, 0, p_judge.stderr)


class TestC5IdempotencyCLI(_TempDirTestCase):
    """C5 adversarial checks via public `bin/lab run submit` CLI and concurrent submitters."""

    def test_cli_submit_reuses_reordered_json_and_rejects_every_field_mutation(self) -> None:
        l0 = _make_l0(self.td)
        inst, rules, good, _, _ = _odd_pair()
        runner = Runner(l0)
        files = {"solve.py": SOLVER, "good.json": good, "plan.json": b'{"files":["good.json"],"gap":0.05}'}
        spec = _runspec(runner, inst, rules, files, False, 2, "m0-ia:c5:cli-key")

        p_spec = self.td / "spec.json"
        p_spec.write_text(json.dumps(spec), encoding="utf-8")
        r1 = _cli("run", "submit", p_spec, "--l0", l0)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        d1 = json.loads(r1.stdout)
        self.assertEqual(len(d1["new"]), 1)

        # Semantically identical JSON with reversed key order + pretty whitespace must reuse.
        reordered = {k: spec[k] for k in reversed(list(spec.keys()))}
        p_same = self.td / "spec-reordered.json"
        p_same.write_text(json.dumps(reordered, indent=4), encoding="utf-8")
        r2 = _cli("run", "submit", p_same, "--l0", l0)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        d2 = json.loads(r2.stdout)
        self.assertEqual(d2["new"], [])
        self.assertEqual(d2["reused"], d1["new"])

        # Mutating params, budget, protocol, or seeds under the same idempotency_key must exit 1 with conflict.
        mutations = {
            "params": lambda s: s["params"].update({"alpha": 1}),
            "budget": lambda s: s["budget"].update({"wall_seconds": 5}),
            "protocol": lambda s: s["protocol"].update({"close_tolerance_ms": 200}),
            "seeds": lambda s: s.update({"seeds": [2]}),
        }
        for label, mutate in mutations.items():
            with self.subTest(mutation=label):
                mut = copy.deepcopy(spec)
                mutate(mut)
                mp = self.td / f"mut-{label}.json"
                mp.write_text(json.dumps(mut), encoding="utf-8")
                rm = _cli("run", "submit", mp, "--l0", l0)
                self.assertNotEqual(rm.returncode, 0, rm.stdout)
                dm = json.loads(rm.stdout)
                self.assertEqual(dm["new"], [])
                self.assertTrue(any(e[0] == "P.idempotency_conflict" for e in dm["errors"]), dm)

        self.assertEqual(len(runner.ledger.records("jobs")), 1)
        self.assertEqual(len(runner.ledger.records("runs")), 1)

    def test_concurrent_conflicting_submits_admit_exactly_one_spec(self) -> None:
        l0 = _make_l0(self.td)
        inst, rules, good, _, _ = _odd_pair()
        runner = Runner(l0)
        files = {"solve.py": SOLVER, "good.json": good, "plan.json": b'{"files":["good.json"],"gap":0.05}'}
        spec_a = _runspec(runner, inst, rules, files, False, 2, "m0-ia:c5:race-key", params={"v": 1})
        spec_b = _runspec(runner, inst, rules, files, False, 2, "m0-ia:c5:race-key", params={"v": 2})

        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(2)
        q = ctx.Queue()
        ps = [
            ctx.Process(target=_concurrent_submit_worker, args=(str(l0), spec_a, barrier, q)),
            ctx.Process(target=_concurrent_submit_worker, args=(str(l0), spec_b, barrier, q)),
        ]
        for p in ps:
            p.start()
        for p in ps:
            p.join(20)
            self.assertEqual(p.exitcode, 0)
        outs = [q.get(timeout=5) for _ in ps]
        self.assertTrue(all(tag == "ok" for tag, _ in outs), outs)
        results = [res for _, res in outs]
        winners = [r for r in results if not r["errors"]]
        conflicts = [r for r in results if any(e[0] == "P.idempotency_conflict" for e in r["errors"])]
        self.assertEqual(len(winners), 1, results)
        self.assertEqual(len(conflicts), 1, results)
        self.assertEqual(len(runner.ledger.records("jobs")), 1)
        self.assertEqual(len(runner.ledger.records("runs")), 1)


class TestC7NotesProjection(_TempDirTestCase):
    """C7 adversarial checks: CLI identity-only check + score leak/spoofing, concurrency duplicates, same-sec collision."""

    def _prepare_judged_l0(self) -> tuple[Path, str]:
        l0 = _make_l0(self.td)
        inst, rules, good, bad, _ = _odd_pair()
        runner = Runner(l0)
        files = {
            "solve.py": SOLVER,
            "good.json": good,
            "bad.json": bad,
            "plan.json": json.dumps({"files": ["good.json", "bad.json"], "gap": 0.05, "tail": 0.1}).encode("utf-8"),
        }
        rid = runner.submit(_runspec(runner, inst, rules, files, False, 3, "m0-ia:c7:base"))["new"][0]
        runner.run(rid)
        p = _cli("judge", rid, "--l0", l0)
        self.assertEqual(p.returncode, 0, p.stderr)
        return l0, rid

    def test_cli_notes_publish_is_identity_only_and_idempotent(self) -> None:
        l0, _ = self._prepare_judged_l0()
        sap = load_sapper()
        graph = self.td / "graph-cli"
        sap.Store(graph).init("m0-ia", "cli projection")

        p1 = _cli("notes", "publish", "--l0", l0, "--graph", graph)
        p2 = _cli("notes", "publish", "--l0", l0, "--graph", graph)
        self.assertEqual(p1.returncode, 0, p1.stderr)
        self.assertEqual(p2.returncode, 0, p2.stderr)
        self.assertEqual(json.loads(p1.stdout), {"already_present": 0, "written": 2})
        self.assertEqual(json.loads(p2.stdout), {"already_present": 2, "written": 0})

        notes = [f for f in sap.Store(graph).list_facts() if f.get("kind") == "note"]
        self.assertEqual(len(notes), 2)
        allowed = {"lab.note_key", "lab.run_id", "lab.attempt", "lab.seq", "lab.verdict"}
        for f in notes:
            self.assertEqual(set((f.get("data") or {}).keys()), allowed)
            self.assertEqual(f.get("creator"), "lab-referee")
            self.assertIsNone(f.get("title"))
            self.assertIsNone(f.get("doc"))
            self.assertNotIn("objective", f.get("description", "").lower())

    def test_publish_notes_rejects_score_leak_in_title_doc_or_spoofed_creator(self) -> None:
        """Regression (r16 F1): adapter._clean rejects spoofed creator and non-null title/doc/source_intent."""
        l0, _ = self._prepare_judged_l0()
        sap = load_sapper()
        graph = self.td / "graph-spoof"
        store = sap.Store(graph)
        store.init("m0-ia", "score leak probe")

        ledger = Ledger(l0 / "ledger")
        n0 = ledger.records("note-outbox")[0]
        # Untrusted peer pre-inserts a note with identical 5-key `data` & `description`,
        # but leaks the verdict status/objective in `title` and `doc` and spoofs `creator`.
        store.add_fact(
            description=note_description(n0),
            creator="untrusted-algo",
            title="LEAKED status=valid objective=10",
            doc="objective=10",
            kind="note",
            data=note_data(n0),
        )
        with self.assertRaises(
            ProjectionError,
            msg="publish_notes blessed a note with spoofed creator and leaked score in title/doc",
        ):
            publish_notes(ledger, l0, graph, sap)

    def test_concurrent_projection_from_two_l0_handles_must_not_duplicate_notes(self) -> None:
        """Regression (r16 F2): target-graph locking prevents concurrent L0 copies from duplicating notes."""
        l0a, _ = self._prepare_judged_l0()
        l0b = self.td / "l0b"
        shutil.copytree(l0a, l0b)
        os.chmod(l0b, 0o700)

        sap = load_sapper()
        graph = self.td / "graph-dup"
        sap.Store(graph).init("m0-ia", "concurrent two-l0 probe")

        ctx = multiprocessing.get_context("spawn")
        barrier = ctx.Barrier(2)
        q = ctx.Queue()
        ps = [
            ctx.Process(target=_concurrent_project_worker, args=(str(l0a), str(graph), barrier, q)),
            ctx.Process(target=_concurrent_project_worker, args=(str(l0b), str(graph), barrier, q)),
        ]
        for p in ps:
            p.start()
        for p in ps:
            p.join(20)
            self.assertEqual(p.exitcode, 0)
        outs = [q.get(timeout=5) for _ in ps]
        notes = [f for f in sap.Store(graph).list_facts() if f.get("kind") == "note"]
        keys = [f["data"]["lab.note_key"] for f in notes]
        self.assertEqual(len(notes), len(set(keys)), f"duplicate notes created: {outs}, count={len(notes)}")
        self.assertEqual(len(notes), 2)

    def test_rebuilt_graph_within_same_second_must_update_note_published_audit_ids(self) -> None:
        """Regression (r16 F7): sub-second facts_dir graph_identity separates same-second rebuilt graphs."""
        l0, _ = self._prepare_judged_l0()
        ledger = Ledger(l0 / "ledger")
        sap = load_sapper()
        graph = self.td / "graph-samesec"

        # Wait until just after a wall-clock second boundary so both inits land in the same second.
        time.sleep(max(0.0, 1.02 - (time.time() % 1.0)))
        sap.Store(graph).init("m0-ia", "same-sec")
        gid1 = graph_identity(sap.Store(graph))
        publish_notes(ledger, l0, graph, sap)

        shutil.rmtree(graph)
        sap.Store(graph).init("m0-ia", "same-sec")
        sap.Store(graph).add_fact(description="unrelated shift", creator="scout", kind="host")
        gid2 = graph_identity(sap.Store(graph))
        publish_notes(ledger, l0, graph, sap)

        actual_fids = sorted(f["id"] for f in sap.Store(graph).list_facts() if f.get("kind") == "note")
        logged_fids = sorted(
            x["fact"] for x in ledger.records("note-published") if x["graph"] == gid2
        )
        self.assertNotEqual(gid1, gid2, "recreated graph at same path collided on graph_identity within 1 second")
        self.assertEqual(logged_fids, actual_fids)


class TestCLIGateAndOperationalSafety(_TempDirTestCase):
    """Regressions (r16 F5/F6) in `bin/lab` CLI and `lab m0 accept` gate semantics."""

    def test_cli_ledger_verify_on_missing_directory_must_fail_and_not_create_ledger(self) -> None:
        """Regression (r16 F5): read-only L0 CLI commands refuse missing ledgers without mutating disk."""
        ghost = self.td / "nonexistent-l0"
        graph = self.td / "dummy-graph"
        for argv in (
            ("ledger", "verify", "--l0", ghost),
            ("run", "start", "r-" + "0" * 32, "--l0", ghost, "--backend", "local"),
            ("run", "recover", "--l0", ghost, "--backend", "local"),
            ("judge", "r-" + "0" * 32, "--l0", ghost),
            ("notes", "publish", "--l0", ghost, "--graph", graph),
        ):
            with self.subTest(argv=argv[:2]):
                proc = _cli(*argv)
                self.assertNotEqual(proc.returncode, 0, f"{argv} exited 0 on nonexistent L0: {proc.stdout}")
                self.assertFalse(
                    (ghost / "ledger" / "FORMAT").exists(),
                    f"read-only command {argv[:2]} mutated disk by creating a new ledger",
                )
        # Also confirm `lab run start` / `lab run recover` require explicit --backend (no silent local default).
        p_no_backend = _cli("run", "start", "r-" + "0" * 32, "--l0", ghost)
        self.assertEqual(p_no_backend.returncode, 2, p_no_backend.stderr)

    def test_m0_accept_no_docker_skipping_c6_must_not_report_passed_true(self) -> None:
        """Regression (r16 F6): `lab m0 accept --no-docker` skips Docker checks & C6 and must never report passed=True."""
        out_dir = self.td / "m0-nodocker"
        proc = _cli("m0", "accept", "--no-docker", "--out", out_dir)
        data = json.loads(proc.stdout)
        self.assertEqual(data["summary"]["C6"], "SKIP")
        self.assertFalse(
            data["passed"],
            "m0 accept reported passed=True even though mandatory condition C6 was SKIPPED",
        )
        self.assertNotEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
