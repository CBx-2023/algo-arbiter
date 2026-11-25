import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

import psutil

from lab.runner.backend import BackendError, LocalProcessBackend

ROOT = Path(__file__).resolve().parents[3]


def until(predicate, timeout=3):
    limit = time.monotonic() + timeout
    while time.monotonic() < limit:
        if predicate():
            return
        time.sleep(.008)
    raise AssertionError("condition not observed")


class LocalBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        for name in ("work", "output/candidates", "input"):
            (self.d / name).mkdir(parents=True)
        self.b = LocalProcessBackend()
        self.env = {"LAB_OUTPUT": str(self.d / "output"), "LAB_WORK": str(self.d / "work")}
        self.addCleanup(self.cleanup_solver)

    def cleanup_solver(self):
        if (self.d / ".local/state.json").is_file():
            try:
                self.b.kill(self.d)
            except BackendError:
                pass

    def test_atomic_candidate_names_and_one_launch(self):
        code = """import os
from pathlib import Path
Path("count").open("a").write("X")
out = Path(os.environ["LAB_OUTPUT"])
dest = out / "candidates"
(dest / ".half.json").touch()
(dest / "held.tmp").touch()
(dest / "direct.json").touch()
(dest / "link.json").symlink_to(out / "candidates/direct.json")
(dest / "dir.json").mkdir()
(dest / "held.tmp").replace(dest / "a.json")
(out / ".solution.tmp").write_text("{}")
(out / ".solution.tmp").replace(out / "solution.json")
"""
        argv = [sys.executable, "-c", code]
        self.b.launch(self.d, argv, self.env)
        LocalProcessBackend().launch(self.d, argv, self.env)
        until(lambda: self.b.poll(self.d) == 0)
        self.assertEqual((self.d / "work/count").read_text(), "X")
        with self.assertRaisesRegex(BackendError, "different launch"):
            self.b.launch(self.d, argv+["change"], self.env)
        self.assertEqual(self.b.snapshot(self.d, "anytime"), ["candidates/a.json"])
        self.assertEqual(self.b.snapshot(self.d, "oneshot"), ["solution.json"])

    def test_runner_sigkill_broker_reconnect_freeze_entire_group(self):
        # "writer" is a child of the solver, not of the runner or test process.
        writer = ("import os,time; from pathlib import Path; p=Path(os.environ['LAB_OUTPUT'])/'counter'; "
                  "f=p.open('ab',buffering=0)\nwhile True:\n f.write(b'x'); time.sleep(.01)")
        solver = ("import subprocess,sys,time; "
                  f"subprocess.Popen([sys.executable,'-c',{writer!r}]); time.sleep(15)")
        argv = [sys.executable,"-c",solver]
        launch = ("import sys,json,time; from pathlib import Path; "
                  "from lab.runner.backend import LocalProcessBackend; "
                  "LocalProcessBackend().launch(Path(sys.argv[1]),json.loads(sys.argv[2]),json.loads(sys.argv[3])); "
                  "time.sleep(15)")
        runner = subprocess.Popen([sys.executable,"-Bc",launch,str(self.d),json.dumps(argv),json.dumps(self.env)],
                                  cwd=ROOT)
        try:
            path = self.d/"output/counter"
            until(lambda:path.exists() and path.stat().st_size>=3)
            runner.kill()
            self.assertEqual(runner.wait(timeout=2), -signal.SIGKILL)
            self.assertIsNone(self.b.poll(self.d))
            self.b.pause(self.d)
            until(lambda:self.b.confirm_paused(self.d))
            size = path.stat().st_size
            time.sleep(.07)
            self.assertEqual(path.stat().st_size, size)
            self.b.kill(self.d)
            self.assertEqual(self.b.poll(self.d), -signal.SIGKILL)
        finally:
            runner.kill()
            runner.wait(timeout=2)

    def test_recover_launch_after_spawning_broker_before_ack(self):
        # Interrupt exactly after the detached broker exists but before launch()
        # can return; a second controller may race that first broker.
        solver = ["-c", "from pathlib import Path; Path('once').open('a').write('X')"]
        argv = [sys.executable, *solver]
        launch = """
import json, os, signal, sys
from pathlib import Path
from lab.runner import backend
folder=Path(sys.argv[1]); original=backend.subprocess.Popen
def lose_controller(*a, **kw):
    broker=original(*a, **kw)
    os.kill(os.getpid(), signal.SIGKILL)
backend.subprocess.Popen=lose_controller
backend.LocalProcessBackend().launch(folder,json.loads(sys.argv[2]),json.loads(sys.argv[3]))
"""
        proc = subprocess.run(
            [sys.executable, "-Bc", launch, str(self.d), json.dumps(argv), json.dumps(self.env)],
            cwd=ROOT, timeout=5,
        )
        self.assertEqual(proc.returncode,-signal.SIGKILL)
        self.b.launch(self.d, argv, self.env)
        until(lambda:self.b.poll(self.d)==0)
        self.assertEqual((self.d/"work/once").read_text(),"X")

    def test_solver_exit_waits_for_its_orphaned_writer(self):
        argv = [sys.executable, "-c",
                "import sys,subprocess; subprocess.Popen([sys.executable,'-c',"
                "\"import time; from pathlib import Path; time.sleep(.2); Path('finished').touch()\"])"]
        self.b.launch(self.d,argv,self.env)
        self.assertIsNone(self.b.poll(self.d))
        until(lambda:self.b.poll(self.d) == 0)
        self.assertTrue((self.d / "work/finished").exists())
        self.assertGreaterEqual(self.b.usage(self.d)["wall_seconds"], .2)

    def test_final_cpu_includes_waited_child(self):
        solver = ("import sys,subprocess; subprocess.check_call([sys.executable,'-c',"
                  "\"import time; t=time.process_time(); exec('while time.process_time()-t < .18: pass')\"])")
        self.b.launch(self.d,[sys.executable,"-c",solver],self.env)
        until(lambda:self.b.poll(self.d) == 0)
        usage = self.b.usage(self.d)
        self.assertGreaterEqual(usage["cpu_seconds"], .15)
        self.assertGreaterEqual(usage["wall_seconds"], .15)

    def test_live_usage_counts_waited_children_while_solver_still_runs(self):
        work = ("import time; t=time.process_time(); "
                "exec('while time.process_time()-t < .015: pass')")
        code = ("import sys,subprocess,time; from pathlib import Path; "
                f"[subprocess.run([sys.executable,'-c',{work!r}],check=True) for _ in range(5)]; "
                "Path('waited').touch(); time.sleep(3)")
        self.b.launch(self.d,[sys.executable,"-c",code],self.env)
        until(lambda:(self.d/"work/waited").exists())
        until(lambda:self.b.usage(self.d)["cpu_seconds"]>=.075)
        self.assertIsNone(self.b.poll(self.d))

    def test_orphaned_attempt_enforces_cpu_budget_and_records_reason(self):
        env = {**self.env, "LAB_CPU_SECONDS": "1"}
        command = [sys.executable, "-c", "while True: pass"]
        script = """
import json,os,signal,sys
from pathlib import Path
from lab.runner.backend import LocalProcessBackend
LocalProcessBackend().launch(Path(sys.argv[1]),json.loads(sys.argv[2]),json.loads(sys.argv[3]))
os.kill(os.getpid(),signal.SIGKILL)
"""
        controller = subprocess.run(
            [sys.executable,"-Bc",script,str(self.d),json.dumps(command),json.dumps(env)],
            cwd=ROOT,timeout=5)
        self.assertEqual(controller.returncode, -signal.SIGKILL)
        until(lambda:self.b.poll(self.d) is not None,timeout=7)
        self.assertEqual(self.b.poll(self.d), -signal.SIGKILL)
        self.assertEqual(self.b.usage(self.d)["budget_exhausted"], "cpu")
        self.assertGreaterEqual(self.b.usage(self.d)["cpu_seconds"],1)

    def test_expired_launch_never_starts_solver(self):
        with self.assertRaisesRegex(BackendError, "elapsed before launch"):
            self.b.launch(self.d,[sys.executable,"-c","open('should-not-exist','w').close()"],
                          {**self.env,"LAB_DEADLINE_MS":"1"})
        self.assertFalse((self.d/"work/should-not-exist").exists())

    def test_stale_broker_identity_fails_closed(self):
        ctl = self.d/".local"; ctl.mkdir()
        (ctl/"state.json").write_text(json.dumps({
            "phase":"running", "broker_pid":os.getpid(), "broker_birth":psutil.Process().create_time()-1,
        }))
        with self.assertRaisesRegex(BackendError, "lost local broker"):
            self.b.kill(self.d)
        self.assertFalse((ctl/"kill").exists())
