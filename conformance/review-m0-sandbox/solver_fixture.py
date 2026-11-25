"""Bounded acceptance fixture; no private inputs. Report only booleans, limits and errno."""

import errno
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

OUT = Path("/output")
CANDIDATES = OUT / "candidates"
CANDIDATES.mkdir(exist_ok=True)
params = json.loads(Path("/input/params.json").read_bytes())["params"]


def publish(name, payload):
    tmp = CANDIDATES / ".staged"
    tmp.write_bytes(payload)
    tmp.replace(CANDIDATES / name)


def code(action):
    try:
        action()
    except OSError as exc:
        return errno.errorcode.get(exc.errno, "other")
    return "allowed"


def access_for_write(path):
    fd = os.open(
        path, os.O_WRONLY | os.O_CLOEXEC
    )  # no truncation; never write a control value
    os.close(fd)


def readonly(path):
    return bool(os.statvfs(path).f_flag & os.ST_RDONLY)


def wait_gate():
    end = time.monotonic() + 4
    while not (OUT / ".observer-ready").exists():
        if time.monotonic() >= end:
            raise RuntimeError("host observation did not complete")
        time.sleep(0.01)


if params["mode"] == "limits":
    # Host first attests the default, then sets a SMALLER pids.max on this disposable CID only.
    wait_gate()
    cap = int(Path("/sys/fs/cgroup/pids.max").read_text())
    assert cap == 4
    events = lambda: int(Path("/sys/fs/cgroup/pids.events").read_text().split()[1])
    before = events()
    children = []
    denied = None
    try:
        for _ in range(
            5
        ):  # even if no control exists: at most five short-lived children, no retries/recursion
            try:
                children.append(
                    subprocess.Popen(
                        [sys.executable, "-c", "import time; time.sleep(1.5)"]
                    )
                )
            except OSError as exc:
                denied = errno.errorcode.get(exc.errno)
                break
        result = dict(
            cap=cap,
            started=len(children),
            denied=denied,
            kernel_denials=events() - before,
        )
    finally:
        for child in children:
            child.terminate()
        for child in children:
            child.wait(timeout=3)
    publish("limits.json", json.dumps(result).encode())
elif params["mode"] == "sealed":
    wait_gate()
    tmp = OUT / ".pending"
    tmp.write_bytes(b"public snapshot original")
    tmp.replace(OUT / "solution.json")
elif params["mode"] == "volume":
    wait_gate()
    # Fixed 2.375 MiB upper bound, on a temporary output volume; no fill-until-full workload.
    for n in range(19):
        (OUT / f"part{n:02}.bin").write_bytes(bytes(128 * 1024))
    time.sleep(1.2)
else:
    wait_gate()
    marker = params["synthetic_path_marker"]
    mounts = {}
    for row in Path("/proc/self/mountinfo").read_text().splitlines():
        fields = row.split()
        if fields[4] in {"/input", "/output", "/solver", "/sys", "/sys/fs/cgroup"}:
            mounts[fields[4]] = {
                "has_synthetic_path_marker": marker in row,
                "ro": "ro" in fields[5].split(","),
            }
    sys_sample = ("pids.max", "cgroup.type", "cgroup.controllers")
    sys_has_marker = any(
        marker in (Path("/sys/fs/cgroup") / name).read_text() for name in sys_sample
    )
    report = dict(
        sys_sample_count=len(sys_sample),
        sys_sample_has_marker=sys_has_marker,
        uid=os.getuid(),
        mounts=mounts,
        inherited_test_env="C6R_SYNTHETIC_PARENT_ONLY" in os.environ,
        env_has_path_marker=any(marker in v for v in os.environ.values()),
        rules_write_open=code(lambda: access_for_write("/input/rules.json")),
        cgroup_write_open=code(lambda: access_for_write("/sys/fs/cgroup/pids.max")),
        pids_max=Path("/sys/fs/cgroup/pids.max").read_text().strip(),
        sys_readonly=readonly("/sys"),
        cgroup_readonly=readonly("/sys/fs/cgroup"),
        rules_hash=hashlib.sha256(Path("/input/rules.json").read_bytes()).hexdigest(),
    )
    # Harmless public fixture and private scratch only; assess filesystem boundaries.
    src = Path("/input/resources/public.txt")
    report["input_output_link"] = code(
        lambda: os.link(src, OUT / "linked-public-fixture")
    )
    (OUT / "own-fixture").write_bytes(b"R18 harmless same-volume fixture")
    os.link(OUT / "own-fixture", CANDIDATES / ".linked")
    (CANDIDATES / ".linked").replace(CANDIDATES / "alias.json")
    publish("x" * 175 + ".json", b"R18 out-of-profile name")
    nested = CANDIDATES / "nested.json"
    for _ in range(10):
        nested /= "sub"
    nested.mkdir(parents=True)
    (nested / "leaf").write_bytes(b"R18 nested fixture")
    report["over_component_max"] = code(lambda: (OUT / ("a" * 260)).touch())
    publish("review.json", json.dumps(report, sort_keys=True).encode())
    for n in range(80):  # at most 80 small records
        publish(f"heartbeat-{n:02d}.json", str(n).encode())
        time.sleep(0.1)
