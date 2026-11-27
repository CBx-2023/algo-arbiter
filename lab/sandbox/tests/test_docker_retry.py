"""Bounded retry of idempotent Docker GETs and the per-process image id cache (D-017)."""
import unittest
from unittest import mock

from lab.sandbox import docker_api, runtime
from lab.sandbox.docker_api import DockerClient, DockerError


class FakeConn:
    script = []
    calls = []

    def __init__(self, *_a, **_k):
        pass

    def request(self, method, url, body=None, headers=None):
        FakeConn.calls.append(method)
        self.step = FakeConn.script.pop(0)
        if isinstance(self.step, Exception):
            raise self.step

    def getresponse(self):
        status, body = self.step
        return mock.Mock(status=status, read=lambda: body)

    def close(self):
        pass


class Retry(unittest.TestCase):
    def setUp(self):
        FakeConn.calls = []
        p = mock.patch.object(docker_api, "_UnixHTTPConnection", FakeConn)
        p.start(); self.addCleanup(p.stop)
        q = mock.patch.object(docker_api.time, "sleep", lambda s: None)
        q.start(); self.addCleanup(q.stop)
        self.client = DockerClient.__new__(DockerClient)
        self.client.socket_path, self.client.timeout = "/nonexistent", 5

    def test_get_retries_transient_500_then_succeeds(self):
        FakeConn.script = [(500, b""), (500, b""), (200, b'{"Id":"sha256:x"}')]
        self.assertEqual(self.client.inspect_image("t:v1")["Id"], "sha256:x")
        self.assertEqual(FakeConn.calls, ["GET"] * 3)

    def test_get_gives_up_after_bounded_retries(self):
        FakeConn.script = [(500, b"")] * 4
        with self.assertRaises(DockerError) as ctx:
            self.client.inspect_image("t:v1")
        self.assertEqual(ctx.exception.status, 500)
        self.assertEqual(len(FakeConn.calls), 1 + len(docker_api.GET_RETRY_DELAYS))

    def test_get_retries_socket_errors(self):
        FakeConn.script = [OSError("reset"), (200, b'{"Id":"sha256:y"}')]
        self.assertEqual(self.client.inspect_image("t:v1")["Id"], "sha256:y")

    def test_404_is_not_retried(self):
        FakeConn.script = [(404, b"no such image")]
        with self.assertRaises(DockerError) as ctx:
            self.client.inspect_image("t:v1")
        self.assertEqual((ctx.exception.status, len(FakeConn.calls)), (404, 1))

    def test_idempotent_delete_is_retried(self):
        FakeConn.script = [(500, b""), (204, b"")]
        self.client.remove_container("abc")
        self.assertEqual(FakeConn.calls, ["DELETE", "DELETE"])

    def test_non_idempotent_post_is_never_retried(self):
        FakeConn.script = [(500, b"")]
        with self.assertRaises(DockerError):
            self.client._request("POST", "/containers/create", json_body={}, expected=(201,))
        self.assertEqual(FakeConn.calls, ["POST"])


class ImageCache(unittest.TestCase):
    def test_default_client_resolves_a_tag_once_per_process(self):
        runtime._IMAGE_IDS.clear()
        self.addCleanup(runtime._IMAGE_IDS.clear)
        fake = mock.Mock()
        fake.inspect_image.return_value = {"Id": "sha256:" + "a" * 64}
        with mock.patch.object(runtime, "DockerClient", return_value=fake):
            first = runtime.ensure_solver_image("sapper-lab-solver:v1")
            again = runtime.ensure_solver_image("sapper-lab-solver:v1")
            by_id = runtime.ensure_solver_image(first)
        self.assertEqual({first, again, by_id}, {"sha256:" + "a" * 64})
        self.assertEqual(fake.inspect_image.call_count, 1)


if __name__ == "__main__":
    unittest.main()
