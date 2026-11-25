"""Independent positive/negative checks on public WP2/WP8b interfaces and temporary L0."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from lab.ledger import Ledger
from lab.runner import Runner
from lab.runner.docker_backend import DockerBackend
from lab.sandbox import DockerClient

ROOT = Path(__file__).resolve().parents[2]
CASE = ROOT / "spec/schema-v3/examples/cases/g11-none"
READ = lambda f: json.loads(f.read_bytes())
BASE = ROOT / "spec/schema-v3/examples/runtime/runspec.json"


class ObservingBackend(DockerBackend):
    """Observe public lifecycle calls; use Engine inspect on this attempt's verified CID only."""

    def launch(self, folder, argv, env):
        super().launch(folder, argv, env)
        self.client = DockerClient()
        self.cid = self.usage(folder)["container_id"]
        info = self.client.inspect_container(self.cid)
        self.assert_owner(info)
        h = info["HostConfig"]
        mounts = [m for m in info["Mounts"] if m["Type"] == "bind"]
        trusted = (self.ledger.root).resolve()
        self.attest = dict(
            uid=info["Config"]["User"],
            network=h["NetworkMode"],
            root_ro=h["ReadonlyRootfs"],
            dropped=h["CapDrop"],
            opts=h["SecurityOpt"],
            pids=h["PidsLimit"],
            rw={m["Destination"]: m["RW"] for m in mounts},
            excludes_ledger=all(
                not (
                    Path(m["Source"]).resolve().is_relative_to(trusted)
                    or trusted.is_relative_to(Path(m["Source"]).resolve())
                )
                for m in mounts
            ),
        )
        if self.mode == "limits":
            subprocess.run(
                ["docker", "update", "--pids-limit", "4", self.cid],
                stdout=subprocess.DEVNULL,
                check=True,
                timeout=5,
            )
        (folder / "output/.observer-ready").touch()

    def confirm_paused(self, folder):
        confirmed = super().confirm_paused(folder)
        if self.mode == "metadata" and confirmed and not hasattr(self, "first"):

            def sample():
                info = self.client.inspect_container(self.cid)
                self.assert_owner(info)
                names = sorted(
                    p.name
                    for p in (folder / "output/candidates").glob("heartbeat-*.json")
                )
                return (
                    info["State"]["Paused"],
                    names,
                    len(self.ledger.records("receipts")),
                )

            self.first = sample()
            time.sleep(0.35)
            self.second = sample()
        return confirmed

    def snapshot(self, folder, mode):
        names = super().snapshot(folder, mode)
        if (
            self.mode == "sealed"
            and "solution.json" in names
            and not hasattr(self, "substituted")
        ):
            # Ordered fixture: frozen copy exists. Replace only the disposable source,
            # one time, with a link to another innocuous file on the SAME output volume.
            output = folder / "output"
            target = output / ".alt-payload"
            target.write_bytes(b"other public fixture")
            replacement = output / ".source-substitute"
            replacement.symlink_to(target.name)
            replacement.replace(output / "solution.json")
            self.substituted = True
        return names

    def assert_owner(self, info):
        assert info["Config"]["Labels"]["sapper_lab.run"] == self.rid
        assert info["Config"]["Labels"]["sapper_lab.attempt"] == "1"


@contextmanager
def run(mode):
    with TemporaryDirectory(prefix="r18-") as td:
        marker = "public-c6r-" + secrets.token_hex(6)
        root = Path(td) / marker
        backend = ObservingBackend()
        backend.mode = mode
        r = Runner(root, backend)
        backend.ledger = r.ledger
        inst, rules = READ(CASE / "instance.json"), READ(CASE / "rules.json")
        iid, rid = r.register(inst, rules)
        s = READ(BASE)
        s.update(
            instances=[iid],
            rules=rid,
            seeds=[1],
            package=r.ledger.put(b"public-c6r"),
            params={"mode": mode, "synthetic_path_marker": marker},
        )
        s["artifact"] = dict(
            entry=["python3", "/solver/fixture.py"],
            bundle=r.bundle(
                {
                    "fixture.py": Path(__file__)
                    .with_name("solver_fixture.py")
                    .read_bytes()
                }
            ),
            resources=[
                {"path": "public.txt", "digest": r.ledger.put(b"public fixture only")}
            ],
        )
        s["protocol"].update(
            min_interval_ms=0,
            close_tolerance_ms=150,
            max_candidate_bytes=131072,
            max_total_candidate_bytes=131072,
        )
        if mode == "sealed":
            s["protocol"]["mode"] = "oneshot"
        wall = 3 if mode == "metadata" else 7
        s["budget"].update(
            wall_seconds=wall, total_wall_seconds=wall, cpu_seconds=10, threads=1
        )
        (backend.rid,) = r.submit(s)["new"]
        with patch.dict(os.environ, {"C6R_SYNTHETIC_PARENT_ONLY": "not-a-secret"}):
            outcome = r.run(backend.rid)
        yield r, outcome, rid


class Boundaries(unittest.TestCase):
    def evidence(self, r, name):
        (rec,) = [
            x
            for x in r.ledger.records("receipts")
            if x["file"] == name and x["status"] == "accepted"
        ]
        return json.loads(r.ledger.get(rec["raw_sha256"]))

    def test_metadata_mounts_and_frozen_writer(self):
        with run("metadata") as (r, out, rid):
            payload = self.evidence(r, "review.json")
            audit = {
                "container": r.backend.attest,
                "probe": payload,
                "state": out["state"],
                "frozen_stable": r.backend.first == r.backend.second,
                "frozen_files": len(r.backend.first[1]),
                "diagnostics": r.ledger.records("run-diagnostics"),
            }
            print("C6R metadata " + json.dumps(audit, sort_keys=True), flush=True)
            self.assertEqual(
                set(payload["mounts"]) & {"/input", "/output", "/solver"},
                {"/input", "/output", "/solver"},
            )
            self.assertEqual(
                r.backend.attest["rw"],
                {"/input": False, "/solver": False, "/output": True},
            )
            self.assertTrue(
                r.backend.attest["root_ro"] and r.backend.attest["excludes_ledger"]
            )
            self.assertEqual(
                (
                    r.backend.attest["network"],
                    r.backend.attest["uid"],
                    r.backend.attest["pids"],
                ),
                ("none", "10001:10001", 64),
            )
            self.assertIn("ALL", r.backend.attest["dropped"])
            self.assertIn("no-new-privileges:true", r.backend.attest["opts"])
            self.assertEqual((payload["pids_max"], payload["uid"]), ("64", 10001))
            self.assertFalse(
                payload["env_has_path_marker"] or payload["inherited_test_env"]
            )
            self.assertEqual(payload["sys_sample_count"], 3)
            self.assertFalse(payload["sys_sample_has_marker"])
            self.assertTrue(payload["sys_readonly"] and payload["cgroup_readonly"])
            self.assertIn(payload["cgroup_write_open"], ("EROFS", "EACCES", "EPERM"))
            self.assertIn(payload["rules_write_open"], ("EROFS", "EACCES", "EPERM"))
            self.assertIn(
                payload["input_output_link"], ("EXDEV", "EROFS", "EPERM", "EACCES")
            )
            self.assertEqual(payload["over_component_max"], "ENAMETOOLONG")
            self.assertEqual("sha256:" + payload["rules_hash"], rid)
            self.assertEqual(hashlib.sha256(r.ledger.get(rid)).hexdigest(), rid[7:])
            self.assertEqual(out["state"], "timeout")
            self.assertTrue(r.backend.first[0] and len(r.backend.first[1]) > 1)
            self.assertEqual(r.backend.first, r.backend.second)
            recs = r.ledger.records("receipts")
            self.assertFalse(
                any(x["file"] == "alias.json" or len(x["file"]) > 133 for x in recs)
            )
            self.assertFalse(any(x["file"].startswith("nested") for x in recs))
            (close,) = r.ledger.records("attempt-close")
            self.assertTrue(close["within_tolerance"])
            self.assertTrue(
                all(x["captured_at_ms"] <= close["confirmed_ms"] for x in recs)
            )
            classifications = {
                x["path"]: x["reason"]
                for row in audit["diagnostics"]
                for x in row["entries"]
            }
            self.assertEqual(
                classifications.get("candidates/alias.json"), "non_regular"
            )
            self.assertEqual(
                classifications.get("candidates/nested.json"), "non_regular"
            )
            self.assertTrue(Ledger(r.root / "ledger").verify())

    def test_bounded_pids_controller(self):
        with run("limits") as (r, out, _):
            v = self.evidence(r, "limits.json")
            print(
                "C6R pids "
                + json.dumps(
                    {
                        "initial_cap": r.backend.attest["pids"],
                        "probe": v,
                        "state": out["state"],
                    }
                ),
                flush=True,
            )
            self.assertEqual(out["state"], "completed")
            self.assertEqual(r.backend.attest["pids"], 64)
            self.assertEqual(v["cap"], 4)
            self.assertTrue(0 < v["started"] < 5)
            self.assertEqual(v["denied"], "EAGAIN")
            self.assertGreaterEqual(v["kernel_denials"], 1)

    def test_frozen_source_change_after_listing(self):
        with run("sealed") as (r, out, _):
            self.assertEqual(out["state"], "completed", out)
            self.assertTrue(r.backend.substituted)
            (receipt,) = r.ledger.records("receipts")
            self.assertEqual(receipt["status"], "accepted")
            self.assertEqual(receipt["basis"], "snapshot")
            self.assertEqual(
                r.ledger.get(receipt["raw_sha256"]), b"public snapshot original"
            )
            self.assertFalse(
                (
                    r.ledger.objects
                    / hashlib.sha256(b"other public fixture").hexdigest()
                ).exists()
            )
            print(
                "C6R ordered replacement: frozen original read; alternate absent from CAS",
                flush=True,
            )

    def test_original_c6_exact_evidence(self):
        from lab.m0.acceptance import c6_algorithm_cannot_tamper

        with TemporaryDirectory() as t:
            parent = Path(t)
            ev = []
            self.assertTrue(c6_algorithm_cannot_tamper(parent, ev, True))
            (root,) = parent.glob("c6-*")
            ledger = Ledger(root / "ledger")
            (receipt,) = [
                r
                for r in ledger.records("receipts")
                if r["file"] == "probe.json" and r["status"] == "accepted"
            ]
            probe = json.loads(ledger.get(receipt["raw_sha256"]))
            # The acceptance probe set grew from 8 to 10 in the r16 fixes (referee key, host tmux socket); the original
            # 8 must still be present and every probe in the current list must have run (updated by Claude).
            from lab.m0.acceptance import PROBES
            original = {
                "append_to_input_rules",
                "replace_input_rules",
                "write_into_solver_bundle",
                "list_host_l0",
                "write_host_ledger",
                "connect_docker_socket",
                "open_network",
                "become_root",
            }
            self.assertTrue(original <= set(PROBES))
            self.assertEqual(set(probe), set(PROBES))
            for name, reason in probe.items():
                self.assertIn(
                    reason,
                    {"OSError", "PermissionError", "FileNotFoundError"},
                    (name, reason),
                )
            self.assertFalse(ledger.records("verdicts") or ledger.records("selections"))
            self.assertEqual(ledger.records("run-outcomes")[0]["state"], "timeout")
            print("C6R original eight " + json.dumps(probe, sort_keys=True), flush=True)

    def test_small_output_limit(self):
        with run("volume") as (r, out, _):
            u = out["usage"] or {}
            print(
                "C6R volume "
                + json.dumps(
                    {
                        "state": out["state"],
                        "budget": out.get("budget_exhausted"),
                        "limit_bytes": 131072 + 2 * 1048576,
                        "observed_bytes": u.get("output_bytes"),
                        "termination": u.get("termination_reason"),
                    }
                ),
                flush=True,
            )
            self.assertEqual(out["state"], "killed_budget")
            self.assertEqual(out["budget_exhausted"], "output_bytes")
            self.assertEqual(u["termination_reason"], "output_limit")
            self.assertGreater(u["output_bytes"], 131072 + 2 * 1048576)
            self.assertTrue(Ledger(r.root / "ledger").verify())
