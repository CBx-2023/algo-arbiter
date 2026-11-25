import copy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[3]
PACKAGE = REPO / "packages" / "scheduling"


def read(path):
    return json.loads(path.read_bytes())


def save(path, obj):
    path.write_text(json.dumps(obj, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


class DatasetReleaseTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.pkg = Path(workspace.name) / "scheduling"
        shutil.copytree(PACKAGE, self.pkg)
        self.release = self.pkg / "releases" / "tiny-v1"
        self.lock = self.pkg / "releases.lock.json"
        self.catalog = self.release / "catalog.json"
        self.refs_lock = self.release / "refs.lock.json"

    def run_cli(self, directory=None):
        return subprocess.run(
            [sys.executable, "-B", "-m", "lab.dataset", "verify", directory or self.release,
             "--lock", self.lock], cwd=REPO, capture_output=True, text=True, timeout=20)

    def fails_on(self, marker):
        cmd = self.run_cli()
        self.assertNotEqual(cmd.returncode, 0, cmd.stdout)
        self.assertIn(marker, cmd.stderr)
        self.assertNotIn("Traceback", cmd.stderr)

    def repin_release(self, name, path, content):
        # Simulate a publisher accidentally authenticating internally inconsistent content.
        digest = save(path, content)
        lock = read(self.lock)
        lock["releases"]["tiny-v1"][name]["sha256"] = digest
        save(self.lock, lock)

    def test_valid_release_replays_all_twelve_witnesses(self):
        cmd = self.run_cli()
        self.assertEqual(cmd.returncode, 0, cmd.stderr)
        self.assertIn("6 instances, 6 valid and 6 invalid", cmd.stdout)

    def test_changed_matrix(self):
        path = self.pkg / read(self.catalog)["entries"][0]["instance"]["path"]
        obj = read(path)
        obj["transport"]["matrix"][0][1] += 1
        save(path, obj)
        self.fails_on(path.name)

    def test_wrong_rules_in_references_even_when_repinned(self):
        refs = read(self.refs_lock)
        refs_item = refs["references"][0]["reference"]
        path = self.pkg / refs_item["path"]
        obj = read(path)
        another_rules = next(r["rules"] for r in refs["references"] if r["rules"] != obj["rules"])
        obj["rules"] = another_rules
        refs_item["sha256"] = save(path, obj)
        self.repin_release("refs", self.refs_lock, refs)
        self.fails_on(refs_item["path"] + ": reference belongs to another instance or rules")

    def test_retagged_release_even_when_repinned(self):
        catalog = read(self.catalog)
        catalog["release"] = "tiny-v2"
        self.repin_release("catalog", self.catalog, catalog)
        self.fails_on("release 'tiny-v2' does not match 'tiny-v1'")

    def test_missing_schedule(self):
        descriptor = read(self.catalog)["entries"][-1]["fixtures"][0]["schedule"]
        (self.pkg / descriptor["path"]).unlink()
        self.fails_on(descriptor["path"])

    def test_replaced_expectation_even_when_repinned(self):
        catalog = read(self.catalog)
        witness, other = catalog["entries"][0]["fixtures"]
        wrong = read(self.pkg / other["expect"]["path"])
        target = self.pkg / witness["expect"]["path"]
        witness["expect"]["sha256"] = save(target, wrong)
        self.repin_release("catalog", self.catalog, catalog)
        self.fails_on("odd-pair/valid: status differs from frozen verdict")

    def test_feasible_bound_is_checked_against_the_actual_solution(self):
        refs = read(self.refs_lock)
        item = refs["references"][0]["reference"]
        path = self.pkg / item["path"]
        obj = copy.deepcopy(read(path))
        obj["feasible_upper"]["objective"] -= 1
        item["sha256"] = save(path, obj)
        self.repin_release("refs", self.refs_lock, refs)
        self.fails_on("upper bound does not match feasible witness")
