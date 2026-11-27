"""Stdlib-only Docker Engine HTTP-over-Unix-socket client.

Talking directly to Docker's local Unix socket eliminates CLI fork latency
(~25-40 ms saved per poll/pause/stats call) and keeps cgroup v2 polling
completely outside the solver container's cgroup (zero CPU perturbation).
"""
from __future__ import annotations

import http.client
import json
import time
import os
import socket
import struct
import urllib.parse
from pathlib import Path
from typing import Any


GET_RETRY_DELAYS = (0.25, 0.5, 1.0)   # seconds; at most 1.75 s added to an idempotent GET or DELETE


class DockerError(RuntimeError):
    """Error returned by the Docker Engine API."""

    def __init__(self, message: str, *, status: int | None = None, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, sock_path: str, timeout: float = 30.0):
        super().__init__("localhost", timeout=timeout)
        self._sock_path = sock_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._sock_path)
        self.sock = sock


def resolve_docker_socket(explicit: str | None = None) -> str:
    """Locate the active local Docker Unix socket."""
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    env_host = os.environ.get("DOCKER_HOST", "")
    if env_host.startswith("unix://"):
        candidates.append(env_host[len("unix://") :])
    candidates.extend(
        [
            str(Path.home() / ".docker" / "run" / "docker.sock"),
            "/var/run/docker.sock",
        ]
    )
    for path in candidates:
        if path and os.path.exists(path):
            return path
    raise DockerError(f"Docker Unix socket not found; checked: {candidates}")


def demux_docker_logs(raw: bytes) -> tuple[bytes, bytes]:
    """Decode Docker multiplexed stdout/stderr stream (8-byte frame header)."""
    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []
    idx = 0
    total = len(raw)
    while idx + 8 <= total:
        stream_type, _, _, _, size = struct.unpack(">BBBB I", raw[idx : idx + 8])
        idx += 8
        if idx + size > total:
            # Truncated tail frame (e.g., due to max_bytes cap)
            chunk = raw[idx:total]
            idx = total
        else:
            chunk = raw[idx : idx + size]
            idx += size
        if stream_type == 1:
            stdout_chunks.append(chunk)
        elif stream_type == 2:
            stderr_chunks.append(chunk)
    return b"".join(stdout_chunks), b"".join(stderr_chunks)


class DockerClient:
    """Minimal thread-safe Docker Engine API client (new socket per call)."""

    def __init__(self, socket_path: str | None = None, timeout: float = 30.0):
        self.socket_path = resolve_docker_socket(socket_path)
        self.timeout = timeout

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        expected: tuple[int, ...] = (200, 201, 204),
        raw_response: bool = False,
        timeout: float | None = None,
    ) -> Any:
        url = path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        body_bytes = None
        headers: dict[str, str] = {}
        if json_body is not None:
            body_bytes = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(body_bytes))

        # Docker Desktop's containerd image store intermittently answers 5xx under concurrent container churn
        # (MVP real-1/real-2, D-017). Only idempotent GETs are retried, briefly and boundedly.
        delays = GET_RETRY_DELAYS if method in ("GET", "DELETE") else ()   # DELETE /containers accepts 404: idempotent (D-019)
        for attempt in range(len(delays) + 1):
            conn = _UnixHTTPConnection(self.socket_path, timeout=timeout or self.timeout)
            try:
                conn.request(method, url, body=body_bytes, headers=headers)
                resp = conn.getresponse()
                data = resp.read()
                status = resp.status
            except OSError as exc:
                if attempt < len(delays):
                    time.sleep(delays[attempt])
                    continue
                raise DockerError(f"Docker socket I/O error on {method} {url}: {exc}") from exc
            finally:
                conn.close()
            if status >= 500 and status not in expected and attempt < len(delays):
                time.sleep(delays[attempt])
                continue
            break

        if status not in expected:
            text = data.decode("utf-8", "replace")[:500]
            raise DockerError(f"Docker API {method} {url} failed ({status}): {text}", status=status, body=text)
        if raw_response:
            return data
        if not data:
            return None
        return json.loads(data.decode("utf-8"))

    def ping(self) -> bool:
        data = self._request("GET", "/_ping", expected=(200,), raw_response=True)
        return data.strip() == b"OK"

    def inspect_image(self, image: str) -> dict[str, Any]:
        quoted = urllib.parse.quote(image, safe="")
        return self._request("GET", f"/images/{quoted}/json", expected=(200,))

    def create_container(self, config: dict[str, Any], *, name: str | None = None) -> str:
        params = {"name": name} if name else None
        resp = self._request("POST", "/containers/create", params=params, json_body=config, expected=(201,))
        return str(resp["Id"])

    def start_container(self, container_id: str) -> None:
        self._request("POST", f"/containers/{container_id}/start", expected=(204, 304))

    def inspect_container(self, container_id: str) -> dict[str, Any]:
        return self._request("GET", f"/containers/{container_id}/json", expected=(200,))

    def stats_oneshot(self, container_id: str) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/containers/{container_id}/stats",
            params={"stream": "false", "one-shot": "true"},
            expected=(200,),
        )

    def pause_container(self, container_id: str) -> None:
        self._request("POST", f"/containers/{container_id}/pause", expected=(204,))

    def unpause_container(self, container_id: str) -> None:
        self._request("POST", f"/containers/{container_id}/unpause", expected=(204,))

    def kill_container(self, container_id: str, *, signal: str = "SIGKILL") -> None:
        self._request(
            "POST",
            f"/containers/{container_id}/kill",
            params={"signal": signal},
            expected=(204, 409),
        )

    def remove_container(self, container_id: str, *, force: bool = True, volumes: bool = True) -> None:
        self._request(
            "DELETE",
            f"/containers/{container_id}",
            params={"force": str(force).lower(), "v": str(volumes).lower()},
            expected=(204, 404),
        )

    def container_logs(self, container_id: str) -> tuple[bytes, bytes]:
        raw = self._request(
            "GET",
            f"/containers/{container_id}/logs",
            params={"stdout": "true", "stderr": "true"},
            expected=(200,),
            raw_response=True,
        )
        return demux_docker_logs(raw)
