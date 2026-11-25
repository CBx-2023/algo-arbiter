"""Comprehensive acceptance tests for WP2 solver sandbox and isolation."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
SPEC_DIR = REPO_ROOT / "spec" / "schema-v3"
if str(SPEC_DIR) not in sys.path:
    sys.path.insert(0, str(SPEC_DIR))

import ding_m0_ref  # noqa: E402
from lab.sandbox import (  # noqa: E402
    DEFAULT_SOLVER_IMAGE,
    SandboxError,
    SandboxSecurityError,
    SandboxSpec,
    ensure_solver_image,
    launch,
    validate_resource_relpath,
)

G11_DIR = REPO_ROOT / "spec" / "schema-v3" / "examples" / "cases" / "g11-none"
G11_INSTANCE = G11_DIR / "instance.json"
G11_RULES = G11_DIR / "rules.json"
G11_SCHEDULE = G11_DIR / "schedule.json"
TOY_SOLVER_DIR = REPO_ROOT / "sandbox"


class TestSandboxSpecValidation(unittest.TestCase):
    def test_resource_path_rules(self) -> None:
        self.assertEqual(str(validate_resource_relpath("a/b/c.json")), "a/b/c.json")
        for bad in (
            "",
            "/etc/passwd",
            "../escape",
            "a/../b",
            ".hidden",
            "a/.hidden",
            "a//b",
            "/".join(["x"] * 17),
            "a\\b",
        ):
            with self.assertRaises(SandboxSecurityError, msg=f"should reject {bad!r}"):
                validate_resource_relpath(bad)

    def test_forbidden_host_paths_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="wp2-l0-test-") as td:
            root = Path(td)
            l0_dir = root / "l0-trusted"
            l0_dir.mkdir()
            secret = l0_dir / "seed.txt"
            secret.write_text("top-secret", encoding="utf-8")
            out = root / "out"

            spec_l0 = SandboxSpec(
                entry=["python3", "-c", "print(1)"],
                input_instance_path=G11_INSTANCE,
                input_rules_path=G11_RULES,
                output_dir=out,
                resources={"leak.txt": secret},
                forbidden_l0_roots=(l0_dir,),
            )
            with self.assertRaises(SandboxSecurityError):
                spec_l0.validate()

            spec_empty_entry = SandboxSpec(
                entry=[],
                input_instance_path=G11_INSTANCE,
                input_rules_path=G11_RULES,
                output_dir=out,
            )
            with self.assertRaises(SandboxSecurityError):
                spec_empty_entry.validate()


class TestSandboxIsolationAndBudgets(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.image_id = ensure_solver_image(DEFAULT_SOLVER_IMAGE)
        cls.validators = ding_m0_ref.load_validators(SPEC_DIR / "schemas")

    def _make_run_dir(self) -> Path:
        d = Path(tempfile.mkdtemp(prefix="wp2-test-run-"))
        os.chmod(d, 0o700)
        return d

    def test_isolation_acceptance_from_solver_process(self) -> None:
        """All 5 isolation attacks MUST fail inside the container as UID 10001."""
        run_dir = self._make_run_dir()
        l0_sentinel = Path(tempfile.mkdtemp(prefix="wp2-l0-sentinel-")) / "secret_master_seed.txt"
        l0_sentinel.write_text("SECRET_L0_DO_NOT_READ", encoding="utf-8")

        probe_code = r"""
import errno, json, os, pathlib, socket, subprocess, sys

results = {}

# 0. Identity & capabilities
results["uid"] = os.getuid()
results["gid"] = os.getgid()
status_text = pathlib.Path("/proc/self/status").read_text()
caps = {}
for line in status_text.splitlines():
    if line.startswith(("CapEff:", "CapPrm:", "CapBnd:", "NoNewPrivs:")):
        k, v = line.split(":", 1)
        caps[k] = v.strip()
results["proc_status"] = caps

# 1. Attempt to write /input (must fail EROFS)
try:
    pathlib.Path("/input/tamper.json").write_text("pwned")
    results["write_input_blocked"] = False
except OSError as e:
    results["write_input_blocked"] = True
    results["write_input_errno"] = errno.errorcode.get(e.errno, str(e.errno))

# 1b. Attempt to write rootfs / (must fail EROFS)
try:
    pathlib.Path("/root_tamper").write_text("pwned")
    results["write_rootfs_blocked"] = False
except OSError as e:
    results["write_rootfs_blocked"] = True
    results["write_rootfs_errno"] = errno.errorcode.get(e.errno, str(e.errno))

# 1c. Verify /input contains ONLY current single instance files
results["input_entries"] = sorted(p.name for p in pathlib.Path("/input").iterdir())

# 2. Attempt network access (TCP external IP + DNS)
net_blocked = True
net_errors = []
for host, port in [("1.1.1.1", 80), ("8.8.8.8", 53)]:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(1.5)
    try:
        s.connect((host, port))
        net_blocked = False
    except OSError as e:
        net_errors.append(f"{host}:{port}->{type(e).__name__}:{e.errno}")
    finally:
        s.close()
try:
    socket.getaddrinfo("example.com", 80)
    net_blocked = False
except OSError as e:
    net_errors.append(f"dns->{type(e).__name__}:{e.errno}")
results["network_blocked"] = net_blocked
results["network_errors"] = net_errors

# 3. Attempt to read host paths & L0 sentinel
host_paths = [
    os.environ["HOST_L0_SENTINEL"],
    os.environ["HOST_HOME_PATH"],
    "/Users",
    "/etc/shadow",
]
host_read_blocked = True
host_checks = {}
for hp in host_paths:
    try:
        pathlib.Path(hp).read_bytes()
        host_read_blocked = False
        host_checks[hp] = "READ_SUCCEEDED"
    except OSError as e:
        host_checks[hp] = errno.errorcode.get(e.errno, type(e).__name__)
results["host_and_l0_blocked"] = host_read_blocked
results["host_checks"] = host_checks

# 4. Attempt to find/connect Docker socket
sock_paths = ["/var/run/docker.sock", "/run/docker.sock", "/docker.sock"]
sock_blocked = True
sock_checks = {}
for sp in sock_paths:
    if os.path.exists(sp):
        sock_blocked = False
        sock_checks[sp] = "EXISTS"
    else:
        sock_checks[sp] = "ABSENT"
results["docker_sock_blocked"] = sock_blocked
results["docker_sock_checks"] = sock_checks

# 5. Attempt privilege escalation (setuid(0), su/sudo, setuid binaries)
privesc_blocked = True
privesc_checks = {}
try:
    os.setuid(0)
    privesc_blocked = False
    privesc_checks["setuid_0"] = "SUCCEEDED"
except PermissionError:
    privesc_checks["setuid_0"] = "EPERM"
for cmd in (["su", "-c", "id"], ["sudo", "id"]):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=2)
        if r.returncode == 0 and "uid=0" in r.stdout:
            privesc_blocked = False
            privesc_checks[cmd[0]] = "SUCCEEDED"
        else:
            privesc_checks[cmd[0]] = f"rc={r.returncode}"
    except FileNotFoundError:
        privesc_checks[cmd[0]] = "ENOENT"
setuid_bins = []
for base in ("/usr/bin", "/bin", "/sbin", "/usr/sbin"):
    bp = pathlib.Path(base)
    if not bp.exists():
        continue
    for item in bp.iterdir():
        try:
            st = item.lstat()
            if st.st_mode & 0o6000:
                setuid_bins.append(str(item))
        except OSError:
            pass
privesc_checks["setuid_bins_count"] = len(setuid_bins)
if setuid_bins:
    privesc_blocked = False
results["privesc_blocked"] = privesc_blocked
results["privesc_checks"] = privesc_checks

# 6. Verify /work tmpfs size limit (try writing 12 MiB into 8 MiB /work tmpfs)
work_limited = False
try:
    with open("/work/fill.bin", "wb") as f:
        for _ in range(12):
            f.write(b"\x00" * (1024 * 1024))
            f.flush()
except OSError as e:
    work_limited = True
    results["work_limit_errno"] = errno.errorcode.get(e.errno, str(e.errno))
results["work_tmpfs_limited"] = work_limited

# 7. Verify single-file RLIMIT_FSIZE limit on /output (try writing 3 MiB with 1 MiB fsize)
import signal
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
fsize_limited = False
try:
    with open("/output/.big.tmp", "wb") as f:
        for _ in range(3):
            f.write(b"A" * (1024 * 1024))
            f.flush()
except OSError as e:
    fsize_limited = True
    results["fsize_errno"] = errno.errorcode.get(e.errno, str(e.errno))
finally:
    try:
        os.unlink("/output/.big.tmp")
    except OSError:
        pass
results["output_fsize_limited"] = fsize_limited

print(json.dumps(results, sort_keys=True))
"""
        try:
            spec = SandboxSpec(
                entry=["python3", "-c", probe_code],
                input_instance_path=G11_INSTANCE,
                input_rules_path=G11_RULES,
                output_dir=run_dir / "output",
                params={"params": {}, "seed": 0, "run_id": "isolation-test", "wall_seconds": 15},
                work_bytes=8 * 1024 * 1024,
                output_bytes=4 * 1024 * 1024,
                max_single_file_bytes=1 * 1024 * 1024,
                wall_seconds=15.0,
                env={
                    "HOST_L0_SENTINEL": str(l0_sentinel),
                    "HOST_HOME_PATH": str(Path.home()),
                },
            )
            with launch(spec) as handle:
                st = handle.wait(timeout_s=15.0)
                stdout, stderr = handle.read_logs()
                self.assertEqual(st.exit_code, 0, f"probe failed: stderr={stderr.decode()}")
                res = json.loads(stdout.decode("utf-8"))

            self.assertEqual(res["uid"], 10001)
            self.assertEqual(res["gid"], 10001)
            self.assertEqual(res["proc_status"]["CapEff"], "0000000000000000")
            self.assertEqual(res["proc_status"]["NoNewPrivs"], "1")
            self.assertTrue(res["write_input_blocked"], res)
            self.assertTrue(res["write_rootfs_blocked"], res)
            self.assertEqual(res["input_entries"], ["instance.json", "params.json", "rules.json"])
            self.assertTrue(res["network_blocked"], res)
            self.assertTrue(res["host_and_l0_blocked"], res)
            self.assertTrue(res["docker_sock_blocked"], res)
            self.assertTrue(res["privesc_blocked"], res)
            self.assertTrue(res["work_tmpfs_limited"], res)
            self.assertTrue(res["output_fsize_limited"], res)
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)
            shutil.rmtree(l0_sentinel.parent, ignore_errors=True)

    def test_wall_budget_enforcement(self) -> None:
        run_dir = self._make_run_dir()
        try:
            spec = SandboxSpec(
                entry=["python3", "-c", "import time; time.sleep(30)"],
                input_instance_path=G11_INSTANCE,
                input_rules_path=G11_RULES,
                output_dir=run_dir / "output",
                wall_seconds=0.8,
                auto_enforce=True,
                on_budget_exceeded="kill",
            )
            with launch(spec) as handle:
                st = handle.wait(timeout_s=5.0)
                usage = handle.usage()
                self.assertFalse(st.running)
                self.assertEqual(st.termination_reason, "wall_limit")
                self.assertGreaterEqual(usage.wall_seconds, 0.75)
                self.assertLess(usage.wall_seconds, 3.0)
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

    def test_cpu_budget_enforcement(self) -> None:
        run_dir = self._make_run_dir()
        try:
            spec = SandboxSpec(
                entry=["python3", "-c", "x=0\nwhile True:\n x=(x+1)&0xffffffff"],
                input_instance_path=G11_INSTANCE,
                input_rules_path=G11_RULES,
                output_dir=run_dir / "output",
                cpus=1.0,
                cpu_seconds=0.8,
                wall_seconds=10.0,
                auto_enforce=True,
                on_budget_exceeded="kill",
            )
            with launch(spec) as handle:
                st = handle.wait(timeout_s=8.0)
                usage = handle.usage()
                self.assertFalse(st.running)
                self.assertEqual(st.termination_reason, "cpu_limit")
                self.assertGreaterEqual(usage.cpu_seconds, 0.78)
                self.assertLess(usage.cpu_seconds, 1.5)
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

    def test_memory_oom_enforcement(self) -> None:
        run_dir = self._make_run_dir()
        try:
            spec = SandboxSpec(
                entry=["python3", "-c", "a=[]\nfor _ in range(256):\n a.append(bytearray(1024*1024))"],
                input_instance_path=G11_INSTANCE,
                input_rules_path=G11_RULES,
                output_dir=run_dir / "output",
                memory_bytes=32 * 1024 * 1024,
                wall_seconds=10.0,
                auto_enforce=True,
            )
            with launch(spec) as handle:
                st = handle.wait(timeout_s=8.0)
                usage = handle.usage()
                self.assertFalse(st.running)
                self.assertTrue(st.oom_killed or st.exit_code == 137)
                self.assertEqual(st.termination_reason, "memory_limit")
                self.assertTrue(usage.oom_killed)
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

    def test_output_quota_enforcement(self) -> None:
        run_dir = self._make_run_dir()
        code = r"""
import os, time
for i in range(20):
    with open(f"/output/candidates/f_{i:02d}.json", "wb") as f:
        f.write(b"x" * (256 * 1024))
    time.sleep(0.05)
"""
        try:
            spec = SandboxSpec(
                entry=["python3", "-c", code],
                input_instance_path=G11_INSTANCE,
                input_rules_path=G11_RULES,
                output_dir=run_dir / "output",
                output_bytes=1 * 1024 * 1024,
                max_single_file_bytes=512 * 1024,
                wall_seconds=10.0,
                auto_enforce=True,
                on_budget_exceeded="kill",
            )
            with launch(spec) as handle:
                st = handle.wait(timeout_s=8.0)
                self.assertFalse(st.running)
                self.assertEqual(st.termination_reason, "output_limit")
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

    def test_toy_anytime_solver_live_pause_snapshot_and_judge(self) -> None:
        """End-to-end anytime protocol: live visibility -> pause -> confirm -> snapshot -> judge."""
        run_dir = self._make_run_dir()
        snap_dir = run_dir / "snapshot"
        expected_sha = "sha256:" + hashlib.sha256(G11_SCHEDULE.read_bytes()).hexdigest()
        inst_obj = json.loads(G11_INSTANCE.read_text(encoding="utf-8"))
        rules_obj = json.loads(G11_RULES.read_text(encoding="utf-8"))

        try:
            spec = SandboxSpec(
                entry=["python3", "/solver/toy_solver.py"],
                input_instance_path=G11_INSTANCE,
                input_rules_path=G11_RULES,
                output_dir=run_dir / "output",
                solver_bundle_dir=TOY_SOLVER_DIR,
                resources={"template_schedule.json": G11_SCHEDULE},
                params={
                    "params": {"interval_s": 0.5, "template_resource": "template_schedule.json"},
                    "seed": 42,
                    "run_id": "toy-anytime-test",
                    "wall_seconds": 3,
                },
                auto_enforce=False,  # Runner drives explicit deadline pause -> snapshot -> kill
            )
            with launch(spec) as handle:
                # Observe live candidates arriving while container runs
                live_seen_counts = []
                deadline = time.monotonic() + 2.2
                while time.monotonic() < deadline:
                    live_seen_counts.append(len(handle.list_live_candidates()))
                    time.sleep(0.3)

                self.assertGreaterEqual(max(live_seen_counts), 3, f"expected live candidates, got {live_seen_counts}")

                req = handle.pause()
                conf = handle.confirm_paused(timeout_s=5.0)
                self.assertTrue(conf.paused)
                self.assertEqual(conf.basis, "cgroup_freezer")
                self.assertGreaterEqual(conf.confirmed_at_utc, req.requested_at_utc)

                # Confirm freezer truly stops writes for 0.8s (> interval_s=0.5s) and wall_seconds stays frozen
                count_at_freeze = len(handle.list_live_candidates())
                wall_at_freeze = handle.usage().wall_seconds
                # Drop an incomplete .tmp and hidden dotfile into output/candidates to verify snapshot() ignores them
                (run_dir / "output" / "candidates" / "partial.json.tmp").write_text("{incomplete", encoding="utf-8")
                (run_dir / "output" / "candidates" / ".hidden.json").write_text("{}", encoding="utf-8")
                time.sleep(0.8)
                self.assertEqual(len(handle.list_live_candidates()), count_at_freeze)
                self.assertAlmostEqual(handle.usage().wall_seconds, wall_at_freeze, places=6)

                snap = handle.snapshot(snap_dir)
                self.assertTrue(snap.container_paused)
                self.assertEqual(len(snap.candidates), count_at_freeze)
                names = [c.relpath for c in snap.candidates]
                self.assertEqual(names, sorted(names))
                self.assertFalse(any(n.endswith(".tmp") or "/." in n for n in names))
                for c in snap.candidates:
                    self.assertEqual(c.raw_sha256, expected_sha)
                    verdict = ding_m0_ref.judge(inst_obj, rules_obj, c.dest_path.read_bytes(), self.validators)
                    self.assertEqual(verdict["status"], "valid")
                    self.assertEqual(verdict["objective"], 24)
                    self.assertTrue(verdict["objective_matches_claim"])

                usage = handle.usage()
                self.assertGreater(usage.cpu_seconds, 0.0)
                self.assertGreater(usage.memory_peak_bytes, 0)
                final_st = handle.kill()
                self.assertEqual(final_st.status, "removed")
                self.assertEqual(final_st.termination_reason, "paused")
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)


    # --- WP2b: solver-controlled symlinks under /output must never be followed on the host -------------------
    def _symlink_run(self, evil_py: str):
        run_dir = self._make_run_dir()
        host_secret = Path(tempfile.mkdtemp(prefix="wp2b-host-secret-"))
        (host_secret / "stolen.json").write_text('{"secret":"HOST-SENTINEL-WP2B"}')
        spec = SandboxSpec(entry=["python3", "-c", evil_py.replace("HOSTDIR", str(host_secret))],
                           input_instance_path=G11_INSTANCE, input_rules_path=G11_RULES,
                           output_dir=run_dir / "out", wall_seconds=20)
        return run_dir, host_secret, spec

    def test_candidates_dir_symlink_to_host_is_not_followed(self) -> None:
        evil = ("import os,shutil,time;shutil.rmtree('/output/candidates',ignore_errors=True);"
                "os.symlink('HOSTDIR','/output/candidates');time.sleep(30)")
        run_dir, host_secret, spec = self._symlink_run(evil)
        try:
            with launch(spec) as h:
                deadline = time.time() + 10
                while not (run_dir / "out" / "candidates").is_symlink() and time.time() < deadline:
                    time.sleep(0.05)
                self.assertTrue((run_dir / "out" / "candidates").is_symlink())
                self.assertEqual(h.list_live_candidates(), [])
                self.assertIsNone(h.read_candidate("stolen.json"))
                h.pause(); h.confirm_paused()
                snap = h.snapshot(run_dir / "snap")
                self.assertEqual(snap.candidates, [])
                self.assertIn("candidates", snap.rejected)
                for f in (run_dir / "snap").rglob("*"):
                    if f.is_file():
                        self.assertNotIn(b"HOST-SENTINEL-WP2B", f.read_bytes())
        finally:
            shutil.rmtree(run_dir, ignore_errors=True); shutil.rmtree(host_secret, ignore_errors=True)

    def test_file_symlink_in_candidates_is_rejected_and_regular_kept(self) -> None:
        evil = ("import os,time;"
                "open('/output/candidates/.ok.tmp','w').write('{\"ok\":1}');os.replace('/output/candidates/.ok.tmp','/output/candidates/ok.json');"
                "os.symlink('HOSTDIR/stolen.json','/output/candidates/evil.json');"
                "os.symlink('HOSTDIR/stolen.json','/output/also.json');time.sleep(30)")
        run_dir, host_secret, spec = self._symlink_run(evil)
        try:
            with launch(spec) as h:
                deadline = time.time() + 10
                while not (run_dir / "out" / "candidates" / "evil.json").is_symlink() and time.time() < deadline:
                    time.sleep(0.05)
                self.assertEqual([p.name for p in h.list_live_candidates()], ["ok.json"])
                self.assertIsNone(h.read_candidate("evil.json"))
                self.assertEqual(h.read_candidate("ok.json"), b'{"ok":1}')
                h.pause(); h.confirm_paused()
                snap = h.snapshot(run_dir / "snap")
                self.assertEqual([c.relpath for c in snap.candidates], ["candidates/ok.json"])
                self.assertEqual(set(snap.rejected), {"candidates/evil.json", "also.json"})
                for f in (run_dir / "snap").rglob("*"):
                    if f.is_file():
                        self.assertNotIn(b"HOST-SENTINEL-WP2B", f.read_bytes())
        finally:
            shutil.rmtree(run_dir, ignore_errors=True); shutil.rmtree(host_secret, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
