"""Build or locate the pi seat image sapper-lab-pi-seat:v1 (docs/design/pi-seat.md section 3).

``python -B -m ops.seat.pi.build`` builds it explicitly (Docker layer cache makes an unchanged rebuild
cheap) and prints ``BUILT <tag> <image id> <context digest>``. The build context is exactly CONTEXT, staged
into a temporary directory; its digest is stored as an image label.

``ensure_pi_image()`` mirrors lab.sandbox.ensure_solver_image (D-015): it returns the existing image ID,
builds only when the tag is genuinely absent, never builds for an image ID, serializes builds, and never
rebuilds an existing tag. An existing image built from another context is refused (``PiImageError``)
instead of being rebuilt behind a run's back; rebuild it explicitly.
"""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

PI_IMAGE = "sapper-lab-pi-seat:v1"
PI_VERSION = "1.5.2"
LABEL = "org.sapper-lab.pi-seat.context"
HERE = Path(__file__).resolve().parent
CONTEXT = ("Dockerfile", "package.json", "package-lock.json", "seat.py", "launch.py", "lab-client.sh",
           "instructions.md", "models.json", "settings.json")
_BUILD_LOCK = threading.Lock()


class PiImageError(RuntimeError):
    pass


def context_digest(here=HERE):
    h = hashlib.sha256()
    for name in CONTEXT:
        raw = (here / name).read_bytes()
        h.update(name.encode() + b"\0" + hashlib.sha256(raw).digest())
    return "sha256:" + h.hexdigest()


def inspect(ref):
    """(image id, context label) or None when Docker reports the image as absent."""
    cp = subprocess.run(["docker", "image", "inspect", ref], capture_output=True, text=True, timeout=60)
    if cp.returncode != 0:
        if "No such image" in cp.stderr or "not found" in cp.stderr.lower():
            return None
        raise PiImageError("docker image inspect failed: " + cp.stderr.strip()[:200])
    [info] = json.loads(cp.stdout)
    return info["Id"], (info.get("Config") or {}).get("Labels", {}).get(LABEL)


def build(tag=PI_IMAGE, here=HERE):
    digest = context_digest(here)
    with tempfile.TemporaryDirectory(prefix="pi-seat-context-") as tmp:
        for name in CONTEXT:
            shutil.copyfile(here / name, Path(tmp) / name)
        subprocess.run(["docker", "build", "--label", f"{LABEL}={digest}", "-t", tag, tmp], check=True,
                       capture_output=True, text=True, timeout=1800)
    found = inspect(tag)
    if found is None or found[1] != digest:
        raise PiImageError("built image is missing or carries another context label")
    return found[0]


def ensure_pi_image(tag=PI_IMAGE):
    found = inspect(tag)
    if found is None:
        if tag.startswith("sha256:"):
            raise PiImageError(f"pi seat image {tag} not found")
        with _BUILD_LOCK:
            found = inspect(tag)
            if found is None:
                return build(tag)
    image_id, label = found
    if not tag.startswith("sha256:") and label != context_digest():
        raise PiImageError(f"{tag} was built from another ops/seat/pi context; rebuild it explicitly with "
                           "`python -B -m ops.seat.pi.build` before starting a seat phase")
    return image_id


if __name__ == "__main__":
    tag = sys.argv[1] if len(sys.argv) > 1 else PI_IMAGE
    image = build(tag)
    print("BUILT", tag, image, context_digest())
