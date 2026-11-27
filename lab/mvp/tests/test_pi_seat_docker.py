"""Line P2 Docker suites (gated like test_seat_phase: MVP_SEAT_DOCKER=1, SEAT_LINUX_DEPS).

- PiImage: the pinned image, and the session cap enforced inside a networkless seat container
  (real pi against a local stand-in, no gateway): pi and every descendant are gone at the cap.
- FakePiSeatPhase: run_seat_phase(harness="pi") end to end with real pi behind the real gateway and
  the scripted tool-call fake upstream (ops/seat/pi/fake_policy.py:respond).
- PiCapSeatPhase: the same with a stalling model and a shortened cap: pi is killed, nothing delivered.
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
import uuid

from lab.mvp import seat_phase
from lab.mvp.seat_phase import BGA_FILES, DEFAULT_DEV_CASES, base_files, bundle_digest, run_seat_phase

REPO = Path(__file__).resolve().parents[3]
DOCKER = os.environ.get("MVP_SEAT_DOCKER") == "1"
PI_HARDEN = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only", "--pids-limit", "256",
             "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,mode=1777,size=256m",
             "--tmpfs", "/home/seat:rw,nosuid,nodev,noexec,mode=0700,uid=21001,gid=22001,size=64m"]


def deps():
    return Path(os.environ["SEAT_LINUX_DEPS"]) if os.environ.get("SEAT_LINUX_DEPS") else None


def docker(*args, **kw):
    return subprocess.run(["docker", *args], capture_output=True, timeout=kw.pop("timeout", 300), **kw)


def processes(name):
    code = ("import os\nfor p in os.listdir('/proc'):\n    if p.isdigit() and int(p) not in (1, os.getpid()):\n"
            "        print(open('/proc/'+p+'/comm').read().strip())")
    return docker("exec", name, "python3", "-B", "-c", code).stdout.decode().split()


@unittest.skipUnless(DOCKER, "set MVP_SEAT_DOCKER=1 (and SEAT_LINUX_DEPS) for the Docker pi seat")
class PiImage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from ops.seat.pi.build import PI_IMAGE, ensure_pi_image
        cls.image = ensure_pi_image(PI_IMAGE)

    def run_in(self, *argv):
        return docker("run", "--rm", "--network", "none", *PI_HARDEN, self.image, *argv).stdout.decode()

    def test_image_is_pinned_and_runs_as_the_seat_user(self):
        from ops.seat.pi.build import LABEL, PI_IMAGE, context_digest
        info = json.loads(docker("image", "inspect", PI_IMAGE).stdout)[0]
        self.assertEqual(info["Id"], self.image)
        self.assertEqual(info["Config"]["Labels"][LABEL], context_digest())
        self.assertEqual(info["Config"]["User"], "21001:22001")
        out = self.run_in("sh", "-c", "id -u; pi --version; rg --version >/dev/null && fdfind --version >/dev/null "
                          "&& echo tools; python3 -c 'import sys; print(sys.version_info[0])'; ls /opt/pi-seat")
        self.assertEqual(out.split()[:4], ["21001", "1.5.2", "tools", "3"])
        self.assertEqual(sorted(out.split()[4:]), ["instructions.md", "models.json", "settings.json"])
        env = self.run_in("env")
        for pair in ("PI_OFFLINE=1", "PI_TELEMETRY=0", "PI_SKIP_VERSION_CHECK=1", "HOME=/home/seat"):
            self.assertIn(pair, env)

    def test_cap_kills_pi_and_its_descendants_in_the_container(self):
        name = "pi-cap-" + uuid.uuid4().hex[:10]
        with tempfile.TemporaryDirectory() as tmp:
            token = Path(tmp) / "gateway.token"
            token.write_text("g" * 43 + "\n")
            token.chmod(0o644)
            env = ["-e", "LAB_GATEWAY_URL=http://127.0.0.1:8009/v1", "-e", "LAB_GATEWAY_TOKEN_FILE=/run/gateway.token",
                   "-e", "LAB_SEAT_SOCKET=/run/seat.sock", "-e", "LAB_SEAT_ID=seat-x", "-e", "LAB_SEAT_GENERATION=1",
                   "-e", "LAB_SEAT_TOKEN_FILE=/run/seat.token"]
            mounts = ["--mount", f"type=bind,src={token},dst=/run/gateway.token,readonly",
                      "--mount", f"type=bind,src={REPO / 'ops/seat/pi/fake_sse.py'},dst=/fake/sse.py,readonly",
                      "--mount", f"type=bind,src={REPO / 'lab/daemon/client.py'},dst=/app/lab/daemon/client.py,readonly"]
            self.assertEqual(docker("run", "-d", "--name", name, "--network", "none", *PI_HARDEN, *env, *mounts,
                                    self.image).returncode, 0)
            self.addCleanup(docker, "rm", "-f", name)
            docker("exec", "-d", name, "python3", "-B", "/fake/sse.py", "8009")
            time.sleep(1)
            spec = {"card": {"task_id": "T", "cases": ["c"], "catalog": "sha256:" + "0" * 64,
                             "entry": seat_phase.ENTRY, "params": {}, "cpu_seconds": 1, "wall_seconds": 1},
                    "prompt": "run the tool", "cap_s": 15, "base_run": False}
            started = time.monotonic()
            cp = docker("exec", "-i", name, "seat-pi", input=json.dumps(spec).encode(), timeout=120)
            elapsed = time.monotonic() - started
            records = [json.loads(line) for line in cp.stdout.decode().splitlines() if line.strip()]
            self.assertEqual(cp.returncode, 124, cp.stderr.decode()[-2000:])
            [exit_rec] = [r for r in records if r.get("type") == "seat_harness" and r["event"] == "exit"]
            self.assertEqual(exit_rec["reason"], "cap")
            self.assertLess(elapsed, 15 + 15)
            started_tools = [r for r in records if r.get("type") == "tool_execution_start"]
            self.assertEqual([r["args"]["command"] for r in started_tools], ["sleep 600"])
            self.assertEqual(processes(name), [])  # pi, bash, sleep and the stand-in server are all gone
            self.assertNotIn("g" * 43, cp.stdout.decode())  # pi never prints its credential


@unittest.skipUnless(DOCKER, "set MVP_SEAT_DOCKER=1 (and SEAT_LINUX_DEPS) for the Docker pi seat")
class FakePiSeatPhase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="mvp-pi-seat-")
        parent = Path(cls.tmp.name) / "ci-pi-study"
        parent.mkdir(mode=0o700)
        cls.root = parent / "seat"
        cls.out = run_seat_phase(cls.root, real=False, linux_deps=deps(), dev_cases=None,
                                 token_budget=1_500_000, harness="pi")
        cls.evidence = json.loads((cls.root / seat_phase.EVIDENCE).read_bytes())

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_accepted_artifact_is_the_frozen_bundle_and_differs_from_base(self):
        out = self.out
        self.assertTrue(out["accepted"], json.dumps(self.evidence.get("pi", {}).get("summary", {}).get("final_text")))
        files = out["artifact"]["files"]
        self.assertEqual(sorted(files), sorted(BGA_FILES))
        self.assertEqual(bundle_digest(files), out["freeze"]["artifact"])
        self.assertEqual(out["artifact"]["bundle"], out["freeze"]["artifact"])
        self.assertNotEqual(out["freeze"]["artifact"], out["base_digest"])
        self.assertEqual(out["changed_files"], ["solvers/bga/bga.py"])
        self.assertIn(b"win = min((i1, i2, i3), key=lambda idx: fitness[idx])", files["solvers/bga/bga.py"])
        self.assertEqual(self.evidence["verified"]["frozen"], out["freeze"]["artifact"])
        self.assertEqual(self.evidence["decision"]["state"], "accepted")
        self.assertEqual(sorted(r["case"] for r in out["dev_results"]), sorted(DEFAULT_DEV_CASES))
        self.assertEqual(out["stop"]["status"], "delivered")

    def test_harness_pi_version_and_image_are_recorded(self):
        from ops.seat.pi.build import PI_IMAGE, ensure_pi_image
        image = ensure_pi_image(PI_IMAGE)
        self.assertEqual((self.out["harness"], self.out["pi"]["version"], self.out["pi"]["image"]), ("pi", "1.5.2", image))
        self.assertEqual((self.evidence["harness"], self.evidence["pi"]["version"], self.evidence["pi"]["image"]),
                         ("pi", "1.5.2", image))
        self.assertEqual(self.out["pi"]["cap_s"], 780)
        self.assertEqual(self.evidence["isolation"]["pi"]["pi_version"], "1.5.2")

    def test_scripted_path_ran_through_pi_tools(self):
        tools = [t for t in self.evidence["pi"]["summary"]["tools"] if t.get("start")]
        commands = [t["args"].get("command") for t in tools if t["tool"] == "bash"]
        self.assertEqual([t["tool"] for t in tools], ["grep", "read", "write", "edit", "bash", "bash", "bash", "bash", "bash"])
        self.assertEqual(commands[1:], ["seat run --all", "seat result --wait", "seat freeze", "seat done"])
        ends = [t for t in self.evidence["pi"]["summary"]["tools"] if not t.get("start")]
        self.assertEqual([t["is_error"] for t in ends], [False, False, True, False, False, False, False, False, False])
        harness = {h["event"]: h for h in self.evidence["pi"]["summary"]["harness"]}
        self.assertEqual(harness["base_run"]["ok"], True)
        self.assertEqual(harness["exit"]["reason"], "exit")
        chain = [e["to"] for e in self.out["events"] if e["task_id"] == self.out["task_id"]]
        self.assertEqual(chain, ["issued", "acknowledged", "in_progress", "delivered", "accepted"])

    def test_seat_and_pi_network_isolation(self):
        iso = self.evidence["isolation"]
        for fact in ("external_ip_blocked", "outside_peer_blocked", "forbidden_paths_absent", "no_default_route",
                     "readonly_inputs_and_application", "other_task_denied", "accept_verb_denied"):
            self.assertTrue(iso[fact], fact)
        pi = iso["pi"]
        for fact in ("node_gateway_reachable", "node_external_blocked", "node_dns_blocked", "private_home_tmpfs",
                     "home_outside_workspace", "no_pi_config_in_workspace", "rg_and_fd_present"):
            self.assertTrue(pi[fact], fact)
        self.assertEqual(sorted(dest for dest, _ in iso["mounts"] if not dest.startswith("/inputs/dataset/")),
                         sorted(["/app/lab/daemon/client.py", "/package/releases.lock.json", "/run/gateway.token",
                                 "/run/seat.sock", "/run/seat.token", "/work"]))

    def test_no_token_in_workspace_artifact_or_evidence(self):
        scan = self.evidence["pi"]["token_scan"]
        # The policy printed both credentials through bash: they reached pi's raw stream and were redacted.
        self.assertGreaterEqual(scan["stream"]["gateway"], 1)
        self.assertGreaterEqual(scan["stream"]["seat"], 1)
        self.assertEqual(scan["workspace"]["hits"], {})
        self.assertGreaterEqual(scan["workspace"]["files"], len(BGA_FILES))
        self.assertEqual(scan["artifact"], {})
        self.assertEqual(scan["files"], {"evidence": {"gateway": 0, "seat": 0}, "events": {"gateway": 0, "seat": 0}})
        events = (self.root / seat_phase.PI_EVENTS).read_text()
        self.assertIn("[redacted:gateway-token]", events)
        self.assertIn("[redacted:seat-token]", events)
        self.assertEqual((self.root / seat_phase.PI_EVENTS).stat().st_mode & 0o777, 0o600)

    def test_usage_agrees_with_the_meter_and_rerun_reloads(self):
        rows = self.evidence["meter"]["rows"]
        self.assertTrue(self.evidence["pi"]["usage_agreement"])
        self.assertEqual(self.out["usage"]["turns"], len(rows))
        # Nine tool-calling turns; the gateway refuses the tenth request because the card is delivered,
        # which ends pi without spending anything.
        self.assertEqual(len(rows), 9)
        turns = self.evidence["pi"]["summary"]["turns"]
        self.assertEqual((len(turns), turns[-1]["stop"]), (10, "error"))
        self.assertIn("inactive_seat_or_card", turns[-1]["error"])
        self.assertIsNone(self.out["stop"]["error"])
        self.assertLessEqual(sum(r["total_tokens"] for r in rows), 1_500_000)
        self.assertTrue(all(r["provider_secret_scan"] == "passed" for r in self.evidence["key_audit"].values()))
        self.assertEqual(self.evidence["config"]["budget"]["max_turns"], 40)
        self.assertEqual(self.evidence["config"]["budget"]["tokens"]["limit"], 1_500_000)
        self.assertFalse((self.root / seat_phase.STARTED).exists())
        again = run_seat_phase(self.root, real=False, linux_deps=None, dev_cases=None, harness="pi")
        self.assertEqual(again, self.out)


@unittest.skipUnless(DOCKER, "set MVP_SEAT_DOCKER=1 (and SEAT_LINUX_DEPS) for the Docker pi seat")
class PiCapSeatPhase(unittest.TestCase):
    def test_cap_kills_pi_and_nothing_is_delivered(self):
        with tempfile.TemporaryDirectory(prefix="mvp-pi-cap-") as tmp:
            parent = Path(tmp) / "ci-pi-cap"
            parent.mkdir(mode=0o700)
            root = parent / "seat"
            started = time.monotonic()
            out = run_seat_phase(root, real=False, linux_deps=deps(), dev_cases=[DEFAULT_DEV_CASES[0]],
                                 token_budget=1_500_000, harness="pi", pi_cap_s=30,
                                 pi_fake_policy="ops.seat.pi.fake_policy:stall")
            evidence = json.loads((root / seat_phase.EVIDENCE).read_bytes())
            self.assertFalse(out["accepted"])
            self.assertEqual(out["stop"]["status"], "cap")
            self.assertEqual(evidence["pi"]["cap_s"], 30)
            self.assertEqual(evidence["pi"]["exit_code"], 124)
            self.assertFalse(evidence["pi"]["host_cut"])
            self.assertLess(evidence["pi"]["wall_s"], 30 + 20)
            [exit_rec] = [h for h in evidence["pi"]["summary"]["harness"] if h["event"] == "exit"]
            self.assertEqual(exit_rec["reason"], "cap")
            self.assertEqual([e["to"] for e in out["events"] if e["task_id"] == out["task_id"]][-1], "in_progress")
            self.assertEqual(out["changed_files"], [])
            self.assertLess(time.monotonic() - started, 600)



@unittest.skipUnless(DOCKER, "set MVP_SEAT_DOCKER=1 (and SEAT_LINUX_DEPS) for the Docker pi seat")
class PiContinuationSeatPhase(unittest.TestCase):
    """mvp-real-3: the model answered with text only and pi --print ended undelivered. The launcher must resume
    the same session with the card's status and the seat must still deliver and be accepted (D-018)."""

    def test_text_only_answer_is_resumed_and_the_card_is_delivered(self):
        with tempfile.TemporaryDirectory(prefix="mvp-pi-cont-") as tmp:
            parent = Path(tmp) / "ci-pi-cont"
            parent.mkdir(mode=0o700)
            root = parent / "seat"
            out = run_seat_phase(root, real=False, linux_deps=deps(), dev_cases=None, token_budget=1_500_000,
                                 harness="pi", pi_fake_policy="ops.seat.pi.fake_policy:quit_early")
            evidence = json.loads((root / seat_phase.EVIDENCE).read_bytes())
            harness = evidence["pi"]["summary"]["harness"]
            resumed = [h for h in harness if h["event"] == "continue"]
            self.assertEqual(len(resumed), 1, harness)
            self.assertEqual(resumed[0]["state"], "in_progress")
            [exit_rec] = [h for h in harness if h["event"] == "exit"]
            self.assertEqual(exit_rec["continuations"], 1)
            self.assertTrue(out["accepted"])
            self.assertEqual(out["stop"]["status"], "delivered")
            self.assertEqual(out["changed_files"], ["solvers/bga/bga.py"])


if __name__ == "__main__":
    unittest.main()
