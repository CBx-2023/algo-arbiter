"""Data-only rules for a bundle mounted read-only at /solver and copied into /work."""

import os
from pathlib import Path
import re
import shutil
import stat


_PYTHON = re.compile(r"python(?:[0-9]+(?:\.[0-9]+)*)?")
_CONTAINER_PATH = "/usr/local/bin:/usr/bin:/bin"


def validate_entry(argv):
    """Docker bundle module entries rely on the default /work import path."""
    if not argv or not isinstance(argv[0], str) or not argv[0]:
        raise ValueError("Docker bundle entry needs an executable argv")
    if _PYTHON.fullmatch(Path(argv[0]).name) is None:
        return
    isolated_path = False
    args = iter(argv[1:])
    for arg in args:
        if arg in ("--", "-") or not arg.startswith("-"):
            return  # script or stdin; subsequent options belong to it
        if arg == "--check-hash-based-pycs":
            next(args, None)
            continue
        if arg.startswith("--"):
            continue
        for pos, flag in enumerate(arg[1:], 2):
            if flag in ("W", "X"):
                # -W/-X consume either the rest of this token or the next token.
                if pos == len(arg):
                    next(args, None)
                break
            if flag in ("I", "P"):
                isolated_path = True
            elif flag == "c":
                return
            elif flag == "m":
                if isolated_path:
                    raise ValueError(
                        "Docker bundle module entry: -I/-P disables the /work import path; "
                        "use python3 -B -m PACKAGE.MODULE, or python3 -I /solver/SCRIPT.py "
                        "for a self-contained file"
                    )
                return


def stage_bundle(source, target):
    """Keep the ordinary host owner able to remove staging; Docker enforces read-only."""
    source, target = Path(source), Path(target)
    target.mkdir(mode=0o755)
    for directory, dirs, files in os.walk(source):
        directory = Path(directory)
        dest = target / directory.relative_to(source)
        if dest != target:
            dest.mkdir(mode=0o755)
        dest.chmod(0o755)  # independent of host umask; the parent L0 stays private
        if any((directory / name).is_symlink() for name in dirs):
            raise ValueError("Docker staging requires a regular bundle directory")
        for name in files:
            item = directory / name
            if not stat.S_ISREG(item.lstat().st_mode):
                raise ValueError("Docker staging requires regular bundle files")
            copied = dest / name
            shutil.copyfile(item, copied)
            copied.chmod(0o555)


def solver_env(folder, manifest, env):
    """Resolve an explicitly permitted launch environment against the sealed manifest.

    Host paths are translated to container paths. The monotonic clock input is a
    broker control field, not a transferable clock value in the solver namespace.
    Direct Backend callers may omit fields; sealed values supply their defaults.
    """
    folder = Path(folder).resolve()
    budget = manifest["budget"]
    expected = {
        "PATH": os.defpath,
        "LAB_INPUT": str(folder / "input"),
        "LAB_OUTPUT": str(folder / "output"),
        "LAB_WORK": str(folder / "work"),
        "LAB_DEADLINE_MS": str(manifest["deadline_ms"]),
        "LAB_CPU_SECONDS": str(budget["cpu_seconds"]),
        "OMP_NUM_THREADS": str(budget["threads"]),
        "OPENBLAS_NUM_THREADS": str(budget["threads"]),
    }
    for key, value in env.items():
        if key == "LAB_DEADLINE_MONOTONIC_NS":
            if (
                not isinstance(value, str)
                or re.fullmatch(r"[1-9][0-9]*", value) is None
            ):
                raise ValueError("invalid LAB_DEADLINE_MONOTONIC_NS for Docker broker")
        elif key not in expected:
            raise ValueError(f"unsupported Docker launch environment key: {key}")
        elif value != expected[key]:
            raise ValueError(f"Docker launch environment disagrees with attempt: {key}")
    return {
        **expected,
        "PATH": _CONTAINER_PATH,
        "LAB_INPUT": "/input",
        "LAB_OUTPUT": "/output",
        "LAB_WORK": "/work",
    }
