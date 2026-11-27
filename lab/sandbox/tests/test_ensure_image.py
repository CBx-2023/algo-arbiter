"""ensure_solver_image must never rebuild on a transient Docker error (MVP real-1 incident, D-015)."""
import unittest
from unittest import mock

from lab.sandbox import runtime
from lab.sandbox.docker_api import DockerError


class FakeClient:
    def __init__(self, *errors):
        self.errors = list(errors)
        self.calls = 0

    def inspect_image(self, tag):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return {"Id": "sha256:" + "1" * 64}


class EnsureImage(unittest.TestCase):
    def test_transient_error_propagates_without_build(self):
        with mock.patch.object(runtime, "build_solver_image") as build:
            with self.assertRaises(DockerError):
                runtime.ensure_solver_image("sapper-lab-solver:v1", client=FakeClient(DockerError("boom", status=500)))
            build.assert_not_called()

    def test_error_without_status_propagates_without_build(self):
        with mock.patch.object(runtime, "build_solver_image") as build:
            with self.assertRaises(DockerError):
                runtime.ensure_solver_image("sapper-lab-solver:v1", client=FakeClient(DockerError("timeout")))
            build.assert_not_called()

    def test_missing_image_id_is_never_built(self):
        with mock.patch.object(runtime, "build_solver_image") as build:
            with self.assertRaises(DockerError):
                runtime.ensure_solver_image("sha256:" + "2" * 64, client=FakeClient(DockerError("gone", status=404)))
            build.assert_not_called()

    def test_absent_tag_is_built_once(self):
        with mock.patch.object(runtime, "build_solver_image", return_value="sha256:" + "3" * 64) as build:
            got = runtime.ensure_solver_image("sapper-lab-solver:v1", client=FakeClient(DockerError("nf", status=404),
                                                                                         DockerError("nf", status=404)))
            self.assertEqual(got, "sha256:" + "3" * 64)
            build.assert_called_once_with(tag="sapper-lab-solver:v1")

    def test_present_image_returns_id(self):
        with mock.patch.object(runtime, "build_solver_image") as build:
            self.assertEqual(runtime.ensure_solver_image("x:v1", client=FakeClient()), "sha256:" + "1" * 64)
            build.assert_not_called()


if __name__ == "__main__":
    unittest.main()
