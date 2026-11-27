"""Docker images and seat-container site-packages for algo-arbiter (README "Docker 与镜像").

Two images are built from this repository and nothing else is pulled at run time:
  sapper-lab-solver:v1   sandbox/Dockerfile         solver sandbox; also gateway, daemon control, fake upstream
  sapper-lab-pi-seat:v1  ops/seat/pi/Dockerfile     pi coding agent seat (node 22 + pi 1.5.2 + `seat`)
Seat containers additionally mount Linux site-packages (jsonschema, psutil) built for the Docker VM's CPU.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SOLVER_IMAGE = "sapper-lab-solver:v1"
SOLVER_DOCKERFILE = REPO / "sandbox" / "Dockerfile"
PI_DOCKERFILE = REPO / "ops" / "seat" / "pi" / "Dockerfile"
SEAT_PACKAGES = ("jsonschema==4.26.0", "psutil==7.2.2")
SEAT_PYTHON = "3.12"
DEFAULT_DEPS = Path(os.environ.get("SEAT_LINUX_DEPS") or Path.home() / ".sapper-lab" / "linux-deps")
ARCHES = {"aarch64": "aarch64", "arm64": "aarch64", "x86_64": "x86_64", "amd64": "x86_64"}


class ImageError(RuntimeError):
    pass


def docker_arch() -> str:
    """CPU architecture of the Docker engine (the VM on Docker Desktop), normalized to aarch64 or x86_64."""
    cp = subprocess.run(["docker", "info", "--format", "{{.Architecture}}"], capture_output=True, text=True, timeout=60)
    if cp.returncode != 0:
        raise ImageError("Docker is not reachable: " + cp.stderr.strip()[:200])
    raw = cp.stdout.strip()
    if raw not in ARCHES:
        raise ImageError(f"unsupported Docker architecture {raw!r}")
    return ARCHES[raw]


def base_image(dockerfile: Path) -> str:
    """The pinned FROM reference of a Dockerfile (must carry a sha256 digest)."""
    for line in dockerfile.read_text().splitlines():
        if line.strip().upper().startswith("FROM "):
            ref = line.split()[1]
            if "@sha256:" not in ref:
                raise ImageError(f"{dockerfile.relative_to(REPO)}: base image is not pinned by digest")
            return ref
    raise ImageError(f"{dockerfile} has no FROM line")


def image_info(tag: str) -> dict | None:
    cp = subprocess.run(["docker", "image", "inspect", tag], capture_output=True, text=True, timeout=60)
    if cp.returncode != 0:
        if "No such image" in cp.stderr or "not found" in cp.stderr.lower():
            return None
        raise ImageError("docker image inspect failed: " + cp.stderr.strip()[:200])
    [info] = json.loads(cp.stdout)
    return {"id": info["Id"], "created": info.get("Created"), "arch": ARCHES.get(info.get("Architecture"), info.get("Architecture")),
            "labels": (info.get("Config") or {}).get("Labels") or {}}


def deps_arch(target: Path) -> str | None:
    """Architecture of an existing site-packages dir, read from the installed wheels' platform tags."""
    tags = []
    for wheel in target.glob("*.dist-info/WHEEL"):
        tags += [line.split(":", 1)[1].strip() for line in wheel.read_text().splitlines() if line.startswith("Tag:")]
    found = {a for t in tags for a in ("aarch64", "x86_64") if t.endswith("_" + a)}
    return found.pop() if len(found) == 1 else None


def deps_present(target: Path) -> bool:
    return all((target / name).is_dir() for name in ("jsonschema", "psutil"))


def _pip() -> list[str] | None:
    import importlib.util
    # Only this interpreter's pip (bin/lab guarantees Python >= 3.10): an older system pip3 checks
    # Requires-Python against itself instead of the target and cannot install jsonschema 4.26.
    return [sys.executable, "-m", "pip"] if importlib.util.find_spec("pip") is not None else None


def install_command(target: Path, arch: str) -> list[str]:
    """uv when available, else this interpreter's pip, cross-installing Linux wheels for `arch` (no compilation)."""
    if shutil.which("uv"):
        return ["uv", "pip", "install", "--quiet", "--target", str(target), "--python-platform",
                f"{arch}-unknown-linux-gnu", "--python-version", SEAT_PYTHON, "--only-binary", ":all:", *SEAT_PACKAGES]
    pip = _pip()
    if pip is None:
        raise ImageError("installing the seat site-packages needs uv or pip in this Python (e.g. `brew install uv`)")
    return [*pip, "install", "--quiet", "--target", str(target), "--implementation", "cp",
            "--python-version", SEAT_PYTHON, "--platform", f"manylinux_2_17_{arch}", "--platform", f"manylinux2014_{arch}",
            "--only-binary=:all:", *SEAT_PACKAGES]


def prepare_deps(target: Path = DEFAULT_DEPS, arch: str | None = None, force: bool = False) -> dict:
    """Make `target` hold the seat site-packages for the Docker engine's CPU. Idempotent; never mixes arches."""
    arch = arch or docker_arch()
    target = Path(target).expanduser()
    if target.exists() and deps_present(target) and not force:
        have = deps_arch(target)
        if have != arch:
            raise ImageError(f"{target} holds {have or 'unknown'} wheels but Docker runs {arch}; rerun with --force")
        return {"path": str(target), "arch": arch, "installed": False}
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".linux-deps-", dir=target.parent))
    try:
        cp = subprocess.run(install_command(stage, arch), capture_output=True, text=True, timeout=900)
        if cp.returncode != 0 or not deps_present(stage) or deps_arch(stage) != arch:
            raise ImageError("installing the seat site-packages failed: " + (cp.stderr or cp.stdout).strip()[-400:])
        os.chmod(stage, 0o755)
        if target.exists():
            shutil.rmtree(target)
        os.replace(stage, target)
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
    return {"path": str(target), "arch": arch, "installed": True}


def build(*, pi: bool = True) -> dict:
    """Build both images explicitly (the Docker layer cache keeps an unchanged rebuild cheap)."""
    from lab.sandbox import build_solver_image
    out = {"solver": {"tag": SOLVER_IMAGE, "id": build_solver_image(SOLVER_IMAGE)}}
    if pi:
        from ops.seat.pi.build import PI_IMAGE, build as build_pi
        out["pi"] = {"tag": PI_IMAGE, "id": build_pi(PI_IMAGE)}
    return out


def check(deps: Path = DEFAULT_DEPS) -> dict:
    """Everything a study needs from Docker, without changing anything. `problems` empty means ready."""
    from ops.seat.pi.build import LABEL, PI_IMAGE, context_digest
    problems = []
    report = {"docker_arch": None, "images": {}, "linux_deps": {}}
    try:
        arch = report["docker_arch"] = docker_arch()
    except ImageError as exc:
        return dict(report, problems=[str(exc)])
    for name, tag, dockerfile in (("solver", SOLVER_IMAGE, SOLVER_DOCKERFILE), ("pi", PI_IMAGE, PI_DOCKERFILE)):
        info = image_info(tag)
        entry = {"tag": tag, "dockerfile": str(dockerfile.relative_to(REPO)), "base": base_image(dockerfile)}
        if info is None:
            problems.append(f"{tag} is not built (run: bin/lab images build)")
        else:
            entry.update(id=info["id"], created=info["created"], arch=info["arch"])
            if info["arch"] != arch:
                problems.append(f"{tag} is {info['arch']} but Docker runs {arch}")
            if name == "pi" and info["labels"].get(LABEL) != context_digest():
                problems.append(f"{tag} was built from another ops/seat/pi context (run: bin/lab images build)")
        report["images"][name] = entry
    have = deps_arch(deps) if deps_present(deps) else None
    report["linux_deps"] = {"path": str(deps), "present": deps_present(deps), "arch": have}
    if not deps_present(deps):
        problems.append(f"seat site-packages missing at {deps} (run: bin/lab images build)")
    elif have != arch:
        problems.append(f"{deps} holds {have or 'unknown'} wheels but Docker runs {arch} (run: bin/lab images deps --force)")
    return dict(report, problems=problems)
