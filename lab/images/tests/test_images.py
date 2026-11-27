"""lab.images: architecture detection, pinned bases, site-packages for the Docker CPU, readiness check (offline)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import lab.images as im


def fake_wheel(target: Path, name: str, tag: str):
    (target / name).mkdir(parents=True, exist_ok=True)
    d = target / f"{name}-1.0.dist-info"
    d.mkdir(exist_ok=True)
    (d / "WHEEL").write_text(f"Wheel-Version: 1.0\nTag: {tag}\n")


class Arch(unittest.TestCase):
    def test_docker_architecture_is_normalized(self):
        for raw, want in (("aarch64", "aarch64"), ("arm64", "aarch64"), ("x86_64", "x86_64"), ("amd64", "x86_64")):
            with mock.patch.object(im.subprocess, "run", return_value=mock.Mock(returncode=0, stdout=raw + "\n", stderr="")):
                self.assertEqual(im.docker_arch(), want)

    def test_unreachable_or_unknown_docker_is_an_error(self):
        with mock.patch.object(im.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="", stderr="down")):
            self.assertRaises(im.ImageError, im.docker_arch)
        with mock.patch.object(im.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="riscv64", stderr="")):
            self.assertRaises(im.ImageError, im.docker_arch)


class Bases(unittest.TestCase):
    def test_both_dockerfiles_pin_their_base_by_digest(self):
        for f in (im.SOLVER_DOCKERFILE, im.PI_DOCKERFILE):
            self.assertRegex(im.base_image(f), r"@sha256:[0-9a-f]{64}$")


class Deps(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_wheel_tags_tell_the_architecture(self):
        t = self.tmp / "d"
        fake_wheel(t, "psutil", "cp36-abi3-manylinux_2_17_x86_64")
        fake_wheel(t, "jsonschema", "py3-none-any")
        self.assertEqual(im.deps_arch(t), "x86_64")
        fake_wheel(t, "rpds", "cp312-cp312-manylinux_2_17_aarch64")
        self.assertIsNone(im.deps_arch(t))                     # mixed: unknown, never trusted

    def test_install_command_targets_the_requested_platform(self):
        with mock.patch.object(im.shutil, "which", return_value="/usr/bin/uv"):
            cmd = im.install_command(self.tmp, "x86_64")
            self.assertEqual(cmd[:3], ["uv", "pip", "install"])
            self.assertIn("x86_64-unknown-linux-gnu", cmd)
        with mock.patch.object(im.shutil, "which", return_value=None), \
                mock.patch("importlib.util.find_spec", return_value=object()):
            cmd = im.install_command(self.tmp, "aarch64")
            self.assertIn("manylinux_2_17_aarch64", cmd)
            self.assertIn("--only-binary=:all:", cmd)

    def test_existing_dir_of_another_arch_is_refused_and_matching_dir_is_kept(self):
        t = self.tmp / "d"
        fake_wheel(t, "psutil", "cp36-abi3-manylinux_2_17_aarch64")
        fake_wheel(t, "jsonschema", "py3-none-any")
        self.assertRaises(im.ImageError, im.prepare_deps, t, arch="x86_64")
        self.assertFalse(im.prepare_deps(t, arch="aarch64")["installed"])

    def test_failed_install_leaves_no_partial_dir(self):
        t = self.tmp / "new"
        with mock.patch.object(im.subprocess, "run", return_value=mock.Mock(returncode=1, stdout="", stderr="boom")), \
                mock.patch.object(im, "install_command", return_value=["false"]):
            self.assertRaises(im.ImageError, im.prepare_deps, t, arch="x86_64")
        self.assertFalse(t.exists())
        self.assertEqual([p.name for p in self.tmp.iterdir()], [])


class Check(unittest.TestCase):
    def test_missing_images_and_deps_are_reported_without_changing_anything(self):
        with mock.patch.object(im, "docker_arch", return_value="x86_64"), mock.patch.object(im, "image_info", return_value=None):
            out = im.check(Path(tempfile.mkdtemp()) / "none")
        self.assertEqual(out["docker_arch"], "x86_64")
        self.assertEqual(len(out["problems"]), 3)
        self.assertTrue(all("bin/lab images" in p for p in out["problems"]))


if __name__ == "__main__":
    unittest.main()
