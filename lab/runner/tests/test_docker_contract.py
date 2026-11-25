import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from lab.runner import Runner
from lab.runner.docker_backend import DockerBackend
from lab.runner.docker_contract import solver_env, stage_bundle, validate_entry
from lab.runner.intake import SPEC_DIR


class DockerContractTests(unittest.TestCase):
    def test_bundle_staging_is_traversable_and_deletable_without_owner_repair(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested = root / "work/pkg/sub"
            nested.mkdir(parents=True)
            (nested / "solve.py").write_bytes(b"pass")
            stage_bundle(root / "work", root / "solver-bundle")
            for d in ["solver-bundle", "solver-bundle/pkg", "solver-bundle/pkg/sub"]:
                self.assertEqual((root / d).stat().st_mode & 0o777, 0o755)
            self.assertEqual(
                (root / "solver-bundle/pkg/sub/solve.py").stat().st_mode & 0o777, 0o555
            )
            shutil.rmtree(root / "solver-bundle")

    def test_isolated_bundle_module_rejected_without_parsing_solver_arguments(self):
        for argv in (
            ["python3", "-I", "-m", "bga.solve"],
            ["/usr/local/bin/python3", "-BIm", "bga.solve"],
            ["python3.12", "-W", "ignore", "-P", "-mbga.solve"],
        ):
            with (
                self.subTest(argv=argv),
                self.assertRaisesRegex(ValueError, "/work import path"),
            ):
                validate_entry(argv)
        for argv in (
            ["python3", "-B", "-m", "bga.solve", "-I"],
            ["python3", "-I", "/solver/no_imports.py"],
            ["python3", "-c", "print(1)", "-I", "-m"],
            ["other", "-I", "-m"],
        ):
            validate_entry(argv)

    def test_host_env_mapping_rejects_unknown_and_conflicting_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            m = {"deadline_ms": 12345, "budget": {"threads": 2, "cpu_seconds": 8}}
            env = {
                "PATH": os.defpath,
                "LAB_INPUT": str(root.resolve() / "input"),
                "LAB_CPU_SECONDS": "8",
                "LAB_DEADLINE_MS": "12345",
                "LAB_DEADLINE_MONOTONIC_NS": "456",
            }
            got = solver_env(root, m, env)
            self.assertEqual(got["LAB_INPUT"], "/input")
            self.assertEqual(got["PATH"], "/usr/local/bin:/usr/bin:/bin")
            self.assertEqual(got["LAB_DEADLINE_MS"], "12345")
            self.assertEqual(got["LAB_CPU_SECONDS"], "8")
            self.assertNotIn("LAB_DEADLINE_MONOTONIC_NS", got)
            for key, value in (
                ("USER_TOKEN", "do-not-echo-value"),
                ("LAB_CPU_SECONDS", "999"),
                ("LAB_WORK", "/invalid"),
                ("PATH", "/invalid"),
            ):
                with self.subTest(key=key), self.assertRaises(ValueError) as cm:
                    solver_env(root, m, {**env, key: value})
                self.assertIn(key, str(cm.exception))
                self.assertNotIn(value, str(cm.exception))


class DockerBundleRunTests(unittest.TestCase):
    def test_nested_module_runs_with_sealed_env_then_l0_deletes(self):
        with tempfile.TemporaryDirectory() as outer:
            l0 = Path(outer) / "private"
            try:
                runner = Runner(l0, DockerBackend())

                def load(rel):
                    return json.loads((SPEC_DIR / "examples" / rel).read_bytes())

                iid, rid = runner.register(
                    load("cases/g11-none/instance.json"),
                    load("cases/g11-none/rules.json"),
                )
                code = b"""from pathlib import Path
import json,os
names = ['LAB_INPUT','LAB_OUTPUT','LAB_WORK','LAB_DEADLINE_MS','LAB_CPU_SECONDS','OMP_NUM_THREADS','OPENBLAS_NUM_THREADS']
data={k:os.environ[k] for k in names}
data['private_clock_visible']='LAB_DEADLINE_MONOTONIC_NS' in os.environ
data['bundle_ro']=any(line.split()[4]=='/solver' and 'ro' in line.split()[5].split(',') for line in Path('/proc/self/mountinfo').read_text().splitlines())
Path('/output/contract.json').write_text(json.dumps(data))
"""
                spec = load("runtime/runspec.json")
                spec.update(
                    instances=[iid],
                    rules=rid,
                    seeds=[1],
                    package=runner.ledger.put(b"contract-test"),
                )
                spec["artifact"] = {
                    "bundle": runner.bundle(
                        {
                            "pkg/__init__.py": b"",
                            "pkg/sub/__init__.py": b"",
                            "pkg/sub/solve.py": code,
                        }
                    ),
                    "entry": ["python3", "-I", "-m", "pkg.sub.solve"],
                    "resources": [],
                }
                spec["budget"].update(
                    wall_seconds=6, total_wall_seconds=12, cpu_seconds=5
                )
                self.assertEqual(runner.submit(spec)["errors"][0][0], "P.docker_entry")
                self.assertEqual(runner.ledger.records("jobs"), [])
                self.assertEqual(runner.ledger.records("runs"), [])
                spec["artifact"]["entry"] = ["python3", "-B", "-m", "pkg.sub.solve"]
                (run,) = runner.submit(spec)["new"]
                outcome = runner.run(run)
                self.assertEqual(outcome["state"], "completed", outcome)
                (m,) = runner.ledger.records("manifests")
                result = json.loads(
                    (l0 / "attempts" / run / "1/output/contract.json").read_bytes()
                )
                self.assertEqual(
                    result,
                    dict(
                        LAB_INPUT="/input",
                        LAB_OUTPUT="/output",
                        LAB_WORK="/work",
                        LAB_DEADLINE_MS=str(m["deadline_ms"]),
                        LAB_CPU_SECONDS="5",
                        OMP_NUM_THREADS="1",
                        OPENBLAS_NUM_THREADS="1",
                        private_clock_visible=False,
                        bundle_ro=True,
                    ),
                )
                shutil.rmtree(l0)
                self.assertFalse(l0.exists())
            finally:
                # Clean the disposable fixture even when the pre-fix permission regression throws.
                if l0.exists():
                    for directory, _, _ in os.walk(l0):
                        Path(directory).chmod(0o700)
