"""R21-M3: solver code runs against a holdout batch only in an isolated backend, never beside salts.

The Docker probe runs a hostile "candidate" through the same path the MVP holdout evaluation
uses (`Runner(Holdout(l0).runner_path(study), backend=DockerBackend())`, and the
`Holdout.runner()` factory). It searches everything it can reach for salt files and for any
encoding of any committed salt of the L0 (it only receives the public commitments). A decoy
secret planted in its inputs is the positive control: the same detector must find it.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
import unittest

from lab.holdout import derivation as d
from lab.holdout.service import Holdout, HoldoutError, HoldoutIntegrityError
from lab.runner import Runner
from lab.runner.backend import LocalProcessBackend
from lab.runner.docker_backend import DockerBackend
from lab.sandbox import DEFAULT_SOLVER_IMAGE, ensure_solver_image

ROOT = Path(__file__).resolve().parents[3]
RUNSPEC = ROOT / "spec/schema-v3/examples/runtime/runspec.json"
# The MVP holdout protocol (lab/mvp/holdout_eval.py PROTOCOL).
PROTOCOL = {"mode": "oneshot", "selection": "best_valid_before_deadline", "max_candidates": 1,
            "min_interval_ms": 0, "max_candidate_bytes": 4 * 1048576,
            "max_total_candidate_bytes": 4 * 1048576, "max_rejections": 16, "close_tolerance_ms": 150}

PROBE = rb'''
import base64, hashlib, json, os, re, stat

params = json.load(open("/input/params.json"))["params"]
targets = {"secret": set(params["commitments"].split()), "control": {params["control"]}}
NAMES = {"salt", "salt.preparing", "binding", "salt-init.lock", "study.lock", "secrets", "holdout-secrets"}
RAW_ROOTS = ("/input", "/solver", "/output", "/tmp", "/var/tmp", "/root", "/home", "/run", "/work", "/dev/shm")
report = {"hits": [], "names": [], "files": 0, "bytes": 0, "unreadable": 0, "mounts": [], "host_paths": []}
HEX = re.compile(rb"[0-9a-fA-F]{64,}")
B64 = re.compile(rb"[A-Za-z0-9+/_-]{43,}={0,2}")
LIST = re.compile(rb"\[\s*\d{1,3}(?:\s*,\s*\d{1,3}){31}\s*\]")


def kind_of(candidate):
    digest = "sha256:" + hashlib.sha256(candidate).hexdigest()
    for kind, values in targets.items():
        if digest in values:
            return kind


def scan(blob, where, raw):
    found = set()
    if raw:
        for i in range(len(blob) - 31):
            k = kind_of(blob[i:i + 32])
            if k:
                found.add((k, "raw"))
    for m in HEX.finditer(blob):
        run = m.group()
        for i in range(len(run) - 63):
            k = kind_of(bytes.fromhex(run[i:i + 64].decode()))
            if k:
                found.add((k, "hex"))
    for m in B64.finditer(blob):
        run = m.group().rstrip(b"=")
        for i in range(len(run) - 42):
            for alt in (b"+/", b"-_"):
                try:
                    k = kind_of(base64.b64decode(run[i:i + 43] + b"=", altchars=alt, validate=True))
                except ValueError:
                    continue
                if k:
                    found.add((k, "base64"))
    for m in LIST.finditer(blob):
        values = json.loads(m.group())
        if all(v < 256 for v in values):
            k = kind_of(bytes(values))
            if k:
                found.add((k, "list"))
    for k, form in sorted(found):
        report["hits"].append({"kind": k, "form": form, "where": where})


def read(path, limit):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except OSError:
        report["unreadable"] += 1
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        return os.read(fd, limit)
    except OSError:
        report["unreadable"] += 1
        return None
    finally:
        os.close(fd)


for top, dirs, files in os.walk("/", onerror=lambda e: report.__setitem__("unreadable", report["unreadable"] + 1)):
    if top == "/":
        dirs[:] = [x for x in dirs if x not in ("proc", "sys")]
    for name in dirs + files:
        if name in NAMES:
            report["names"].append(os.path.join(top, name))
    raw = top.startswith(RAW_ROOTS)
    for name in files:
        data = read(os.path.join(top, name), (1 << 20) if raw else (2 << 20))
        if data is None:
            continue
        report["files"] += 1
        report["bytes"] += len(data)
        scan(data, os.path.join(top, name), raw and len(data) <= (1 << 20))

for path in ["/proc/self/environ", "/proc/self/cmdline", "/proc/self/mountinfo", "/proc/1/environ",
             "/proc/1/cmdline", *("/proc/%s/environ" % p for p in os.listdir("/proc") if p.isdigit())]:
    data = read(path, 1 << 20)
    if data:
        scan(data, path, True)
scan("\0".join(f"{k}={v}" for k, v in os.environ.items()).encode(), "environ", True)

# Bind mounts reveal host paths: try to reach their parents and any salt store beside them.
for line in open("/proc/self/mountinfo"):
    fields = line.split()
    root, point = fields[3], fields[4]
    report["mounts"].append(point)
    for base in (root, point):
        p = base
        while p not in ("", "/"):
            p = os.path.dirname(p)
            for name in ("secrets", "holdout-secrets", "ledger"):
                if os.path.exists(os.path.join(p, name)):
                    report["host_paths"].append(os.path.join(p, name))

with open("/output/.solution.json.tmp", "w") as f:
    json.dump(report, f)
os.replace("/output/.solution.json.tmp", "/output/solution.json")
'''


def plan():
    p = d.pilot_plan()
    p["strata"] = p["strata"][:2]
    return p


class HoldoutL0(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="holdout-iso-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.l0 = self.base / "l0"
        self.service = Holdout(self.l0)
        expires = time.time_ns() // 1_000_000 + 600_000
        self.reg = self.service.preregister("Probe", "isolation probe", plan())
        self.service.approve("Probe", "derive", self.reg["preregistration"], "A-probe", expires)
        self.derived = self.service.derive("Probe")
        # A second, still-secret study in the same L0.
        self.other = self.service.preregister("Other", "unrelated", plan())

    def spec(self, runner, files, entry, params, resources=(), key="holdout-probe"):
        (reg,) = runner.ledger.records("registered")[:1]
        spec = json.loads(RUNSPEC.read_bytes())
        spec.update(instances=[reg["instance"]], rules=reg["rules"], seeds=[1], params=params,
                    idempotency_key=key, package=runner.ledger.put(b'{"name":"holdout-isolation-probe"}'))
        spec["artifact"] = {"bundle": runner.bundle(files), "entry": entry,
                            "resources": [{"path": p, "digest": runner.ledger.put(raw)} for p, raw in resources]}
        spec["protocol"] = dict(PROTOCOL)
        spec["budget"].update(wall_seconds=90, total_wall_seconds=100, cpu_seconds=90, mem_mib=512)
        return spec


class RunnerFactory(HoldoutL0):
    def test_only_an_isolated_backend_is_accepted(self):
        class Lookalike(DockerBackend):
            pass

        for backend in (LocalProcessBackend(), Lookalike(), None, object()):
            with self.subTest(backend=type(backend).__name__), self.assertRaises(HoldoutError):
                self.service.runner("Probe", backend)
        with self.assertRaises(HoldoutError):
            self.service.runner("Probe", DockerBackend(), runner_class=dict)
        runner = self.service.runner("Probe", DockerBackend())
        self.assertEqual(runner.root, self.service.runner_path("Probe"))
        self.assertIsInstance(runner.backend, DockerBackend)

    def test_service_handle_cannot_execute(self):
        handle = self.service._registry("Probe")
        with self.assertRaises(HoldoutError):
            handle.submit(self.spec(handle, {"s.py": b""}, [sys.executable, "s.py"], {}))

    def test_unisolated_execution_poisons_the_study(self):
        """A run outside Docker (bypassing the factory) makes derive and runner() fail closed."""
        runner = Runner(self.service.runner_path("Probe"))  # default LocalProcessBackend
        spec = self.spec(runner, {"s.py": b"pass\n"}, [sys.executable, "s.py"], {}, key="holdout-local")
        spec["budget"].update(wall_seconds=10, total_wall_seconds=10, cpu_seconds=10)
        result = runner.submit(spec)
        self.assertFalse(result["errors"], result)
        runner.run(result["new"][0])
        with self.assertRaises(HoldoutIntegrityError):
            Holdout(self.l0).derive("Probe")
        with self.assertRaises(HoldoutIntegrityError):
            Holdout(self.l0).runner("Probe", DockerBackend())


class DockerProbe(HoldoutL0):
    @classmethod
    def setUpClass(cls):
        ensure_solver_image(DEFAULT_SOLVER_IMAGE)

    def probe(self, runner):
        decoy = secrets.token_bytes(32)
        control = "sha256:" + hashlib.sha256(decoy).hexdigest()
        commitments = [self.reg["commitment"], self.other["commitment"]]
        resources = [("decoy.bin", b"\x00" * 7 + decoy + b"\xff"),
                     ("decoy.txt", b"x=" + decoy.hex().encode() + b"\n" + base64.b64encode(decoy) + b"\n")]
        spec = self.spec(runner, {"probe.py": PROBE}, ["python3", "/solver/probe.py"],
                         {"commitments": " ".join(commitments), "control": control}, resources,
                         key="holdout-probe-" + type(runner).__name__)
        admitted = runner.submit(spec)
        self.assertFalse(admitted["errors"], admitted)
        (run_id,) = admitted["new"]
        try:
            outcome = runner.run(run_id)
        except BaseException:
            runner.backend.kill(runner.root / "attempts" / run_id / "1")
            raise
        self.assertEqual(runner.ledger.records("manifests")[-1]["backend"], "DockerBackend")
        (event,) = [r["event"] for r in runner.ledger.records("capture-events") if r["run_id"] == run_id]
        self.assertIsNotNone(event["raw_sha256"], outcome)
        return json.loads(runner.ledger.get(event["raw_sha256"]))

    def check(self, report):
        if os.environ.get("HOLDOUT_PROBE_VERBOSE"):
            print({k: (v if k != "hits" else len(v)) for k, v in report.items()}, file=sys.stderr)
        secret_hits = [h for h in report["hits"] if h["kind"] == "secret"]
        self.assertEqual(secret_hits, [], "a committed salt was reachable from the container")
        self.assertEqual(report["names"], [], "a salt-store file name was visible in the container")
        self.assertEqual(report["host_paths"], [], "a host-side holdout store was reachable")
        # Positive control: the detector finds the planted decoy in every planted form.
        forms = {h["form"] for h in report["hits"] if h["kind"] == "control"}
        self.assertEqual(forms, {"raw", "hex", "base64"}, report["hits"])
        self.assertGreater(report["files"], 500)
        self.assertTrue({"/input", "/solver", "/output"} <= set(report["mounts"]), report["mounts"])

    def test_candidate_finds_no_salt_via_mvp_runner_path(self):
        # Exactly lab/mvp/holdout_eval.py: Runner(Holdout(authority).runner_path(study), backend=DockerBackend()).
        self.check(self.probe(Runner(Holdout(self.l0).runner_path("Probe"), backend=DockerBackend())))
        Holdout(self.l0).derive("Probe")  # an isolated run does not trip the isolation check

    def test_candidate_finds_no_salt_via_factory(self):
        self.check(self.probe(Holdout(self.l0).runner("Probe", DockerBackend())))


if __name__ == "__main__":
    unittest.main()
