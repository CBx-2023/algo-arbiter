"""Colab backend protocol, pinned live adapter (colab_cli==0.8.0), and read-only probe."""
from __future__ import annotations

import ssl
import time
import uuid
from importlib.metadata import PackageNotFoundError, version
from typing import Any, Callable, Protocol, runtime_checkable

from .models import (
    CcuStatus,
    ColabRunnerError,
    RemoteAssignment,
    VersionMismatchError,
    utc_now_iso,
)

EXPECTED_COLAB_CLI_VERSION = "0.8.0"


class TransientTransportError(ColabRunnerError):
    """Retryable transport/SSL error (e.g., macOS SSLEOFError on colab endpoints)."""


@runtime_checkable
class ColabBackend(Protocol):
    """Minimal backend interface used by ColabDevRunner."""

    def get_ccu_status(self) -> CcuStatus: ...

    def list_assignments(self) -> list[RemoteAssignment]: ...

    def assign(
        self,
        nbh: uuid.UUID,
        *,
        variant: str,
        accelerator: str,
        shape: str,
    ) -> RemoteAssignment: ...

    def unassign(self, endpoint: str) -> None: ...

    def execute_code(
        self,
        *,
        proxy_url: str,
        proxy_token: str,
        code: str,
        timeout_s: float = 60.0,
    ) -> dict[str, Any]: ...


def verify_colab_cli_version(expected: str = EXPECTED_COLAB_CLI_VERSION) -> str:
    """Verify installed google-colab-cli matches the pinned version (§8.2)."""
    try:
        installed = version("google-colab-cli")
    except PackageNotFoundError as exc:
        raise VersionMismatchError(
            f"google-colab-cli=={expected} is not installed in this Python environment"
        ) from exc
    if installed != expected:
        raise VersionMismatchError(
            f"google-colab-cli version mismatch: installed={installed!r}, expected={expected!r}; "
            "re-validate before upgrading per DESIGN-v1.0 §8.2"
        )
    return installed


def _is_transient_transport_error(exc: BaseException) -> bool:
    import requests

    if isinstance(
        exc,
        (
            ssl.SSLError,
            requests.exceptions.SSLError,
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
            TimeoutError,
            ConnectionError,
        ),
    ):
        return True
    msg = str(exc)
    return "UNEXPECTED_EOF_WHILE_READING" in msg or "EOF occurred in violation of protocol" in msg


def _map_assign_params(variant: str, accelerator: str, shape: str) -> tuple[Any, Any, Any]:
    from colab_cli.client import Accelerator, Shape, Variant

    v_map = {
        "DEFAULT": None,
        "GPU": Variant.GPU,
        "TPU": Variant.TPU,
    }
    if variant not in v_map:
        raise ValueError(f"unsupported variant: {variant!r}")
    v_obj = v_map[variant]

    if accelerator == "NONE":
        acc_obj = None
    else:
        acc_obj = Accelerator[accelerator]

    if shape == "STANDARD":
        shape_obj = None
    elif shape == "HIGH_RAM":
        shape_obj = Shape.HIGH_RAM
    else:
        raise ValueError(f"unsupported shape: {shape!r}")

    return v_obj, acc_obj, shape_obj


def _variant_to_str(raw: Any) -> str:
    name = getattr(raw, "name", None)
    if name:
        return str(name)
    return {0: "DEFAULT", 1: "GPU", 2: "TPU"}.get(raw, str(raw))


def _shape_to_str(raw: Any) -> str:
    name = getattr(raw, "name", None)
    if name:
        return str(name)
    return {0: "STANDARD", 1: "HIGH_RAM"}.get(raw, str(raw))


def _acc_to_str(raw: Any) -> str:
    val = getattr(raw, "value", None)
    if val:
        return str(val)
    return str(raw) if raw is not None else "NONE"


def _to_remote_assignment(
    obj: Any,
    *,
    fallback_variant: str = "DEFAULT",
    fallback_accelerator: str = "NONE",
    fallback_shape: str = "STANDARD",
) -> RemoteAssignment:
    rpi = obj.runtime_proxy_info
    exp_iso = rpi.expires_at().strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    variant = _variant_to_str(getattr(obj, "variant", None)) if hasattr(obj, "variant") else fallback_variant
    accelerator = (
        _acc_to_str(getattr(obj, "accelerator", None)) if hasattr(obj, "accelerator") else fallback_accelerator
    )
    shape = _shape_to_str(getattr(obj, "machine_shape", None)) if hasattr(obj, "machine_shape") else fallback_shape
    return RemoteAssignment(
        endpoint=str(obj.endpoint),
        variant=variant,
        accelerator=accelerator,
        shape=shape,
        proxy_url=str(rpi.url),
        proxy_token=str(rpi.token),
        token_expires_at_utc=exp_iso,
    )


class LiveColabBackend:
    """Pinned live adapter using ONLY public `colab_cli==0.8.0` Client & ColabRuntime APIs."""

    def __init__(
        self,
        *,
        client: Any | None = None,
        read_retries: int = 4,
        read_backoff_s: float = 0.8,
        expected_version: str = EXPECTED_COLAB_CLI_VERSION,
    ):
        self.colab_cli_version = verify_colab_cli_version(expected_version)
        self._read_retries = read_retries
        self._read_backoff_s = read_backoff_s
        if client is not None:
            self._client = client
        else:
            import os

            from colab_cli.auth import AuthProvider, get_credentials
            from colab_cli.client import Client, Prod

            oauth_cfg = os.path.expanduser("~/.colab-cli-oauth-config.json")
            creds = get_credentials(oauth_cfg, provider=AuthProvider.OAUTH2)
            self._client = Client(Prod(), creds)

    def _call_read_with_retry(self, fn: Callable[[], Any]) -> Any:
        last_exc: BaseException | None = None
        for attempt in range(self._read_retries + 1):
            try:
                return fn()
            except Exception as exc:
                if not _is_transient_transport_error(exc):
                    raise
                last_exc = exc
                if attempt >= self._read_retries:
                    break
                time.sleep(self._read_backoff_s * (2**attempt))
        raise TransientTransportError(f"Colab transport failed after retries: {last_exc}") from last_exc

    def get_ccu_status(self) -> CcuStatus:
        info = self._call_read_with_retry(self._client.get_consumption_user_info)
        return CcuStatus(
            balance_cu=float(info.paid_compute_units_balance),
            consumption_rate_hourly=float(info.consumption_rate_hourly),
            assignments_count=int(info.assignments_count),
            observed_at_utc=utc_now_iso(),
        )

    def list_assignments(self) -> list[RemoteAssignment]:
        items = self._call_read_with_retry(self._client.list_assignments)
        return [_to_remote_assignment(item) for item in items]

    def assign(
        self,
        nbh: uuid.UUID,
        *,
        variant: str,
        accelerator: str,
        shape: str,
    ) -> RemoteAssignment:
        """Single invocation of public Client.assign(); outer retry lives in ColabDevRunner."""
        v_obj, acc_obj, shape_obj = _map_assign_params(variant, accelerator, shape)
        try:
            res = self._client.assign(
                nbh,
                variant=v_obj,
                accelerator=acc_obj,
                shape=shape_obj,
            )
        except Exception as exc:
            if _is_transient_transport_error(exc):
                raise TransientTransportError(f"Colab assign transport/SSL error: {exc}") from exc
            raise
        return _to_remote_assignment(
            res,
            fallback_variant=variant,
            fallback_accelerator=accelerator,
            fallback_shape=shape,
        )

    def unassign(self, endpoint: str) -> None:
        """Idempotent unassign with transient SSL retry (never calls assign)."""

        def _do() -> None:
            self._client.unassign(endpoint)

        self._call_read_with_retry(_do)

    def execute_code(
        self,
        *,
        proxy_url: str,
        proxy_token: str,
        code: str,
        timeout_s: float = 60.0,
    ) -> dict[str, Any]:
        """Run one Python shard on the assigned Colab runtime and collect structured outputs."""
        from colab_cli.runtime import ColabRuntime

        rt = ColabRuntime(url=proxy_url, token=proxy_token)
        try:
            outputs = rt.execute_code(code, allow_stdin=False, timeout=timeout_s)
        except Exception as exc:
            if _is_transient_transport_error(exc):
                raise TransientTransportError(f"Colab runtime execution transport error: {exc}") from exc
            raise
        finally:
            try:
                rt.stop(shutdown_kernel=False)
            except Exception:
                pass

        stdout_parts: list[str] = []
        stderr_parts: list[str] = []
        errors: list[dict[str, Any]] = []
        for out in outputs:
            otype = out.get("output_type")
            if otype == "stream":
                if out.get("name") == "stderr":
                    stderr_parts.append(str(out.get("text", "")))
                else:
                    stdout_parts.append(str(out.get("text", "")))
            elif otype == "error":
                errors.append(
                    {
                        "ename": out.get("ename"),
                        "evalue": out.get("evalue"),
                    }
                )
        return {
            "status": "error" if errors else "ok",
            "stdout": "".join(stdout_parts),
            "stderr": "".join(stderr_parts),
            "errors": errors,
            "raw_outputs_count": len(outputs),
        }


class ReadOnlyAssignmentProbe:
    """Version-pinned (colab_cli==0.8.0) strictly GET-only 4-tuple lookup adapter (§8.2).

    NEVER issues POST /tun/m/assign; ONLY performs GET /tun/m/assign to inspect whether
    a previously persisted (nbh, variant, accelerator, shape) already has an existing
    assignment on the Colab backend.
    """

    def __init__(self, client: Any, *, expected_version: str = EXPECTED_COLAB_CLI_VERSION):
        self.colab_cli_version = verify_colab_cli_version(expected_version)
        self._client = client

    def lookup_existing(
        self,
        nbh: uuid.UUID,
        *,
        variant: str,
        accelerator: str,
        shape: str,
    ) -> RemoteAssignment | None:
        from colab_cli.client import Assignment

        v_obj, acc_obj, shape_obj = _map_assign_params(variant, accelerator, shape)
        try:
            res = self._client._get_assignment(nbh, variant=v_obj, accelerator=acc_obj, shape=shape_obj)
        except Exception as exc:
            if _is_transient_transport_error(exc):
                raise TransientTransportError(f"Read-only probe transport error: {exc}") from exc
            raise
        if isinstance(res, Assignment):
            return _to_remote_assignment(
                res,
                fallback_variant=variant,
                fallback_accelerator=accelerator,
                fallback_shape=shape,
            )
        return None
