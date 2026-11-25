"""Local D3 daemon. Seat listeners and the operator listener have separate credentials."""
import argparse
import asyncio
from contextlib import ExitStack, nullcontext
import ctypes
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import pwd
import secrets
import signal
import socket
import stat
import struct
import sys

from lab.ledger import Ledger
from .budgets import limits
from .client import MAX_FRAME
from .policy import ServiceError, VERBS, digest, validate
from .registry import Registry, now_ms, token_hash
from .workflow import TaskService


def peer_uid(sock):
    if hasattr(socket, "SO_PEERCRED"):
        raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("iII"))
        return struct.unpack("iII", raw)[1]
    uid, gid = ctypes.c_uint(), ctypes.c_uint()
    if ctypes.CDLL(None, use_errno=True).getpeereid(sock.fileno(), ctypes.byref(uid), ctypes.byref(gid)) != 0:
        raise OSError(ctypes.get_errno(), "getpeereid")
    return uid.value


def private_directory(path, *, mode):
    try:
        path.mkdir(mode=mode, parents=True)
    except FileExistsError:
        pass
    else:
        path.chmod(mode)
    info = path.lstat()
    permissions = stat.S_IMODE(info.st_mode)
    unsafe = permissions != 0o711 if mode == 0o711 else bool(permissions & 0o077)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or unsafe:
        raise ValueError(f"unsafe service directory: {path}")


def lock_directory(stack, directory):
    fd = os.open(directory / ".daemon.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    stack.callback(os.close, fd)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def admin_secret(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("operator credential must be owner-only, regular, and owned by daemon UID")
        raw = stream.read(259).removesuffix(b"\n").removesuffix(b"\r")
    if not 32 <= len(raw) <= 256 or any(not 33 <= byte <= 126 for byte in raw):
        raise ValueError("operator credential must contain 32 to 256 ASCII characters")
    return hashlib.sha256(raw).hexdigest()


def decode(raw):
    def unique(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("duplicate key")
        return result

    def forbidden(_):
        raise ValueError("non-finite number")
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=forbidden)
    # Reject overflows from exponent notation and unpaired surrogates before auditing.
    json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if not isinstance(obj, dict):
        raise ValueError("expected object")
    return obj


class Server:
    def __init__(self, state, sockets, admin_hash, test_same_uid, gateway_state=None):
        self.ledger = Ledger(state / "l0")
        self.registry = Registry(self.ledger, sockets, test_same_uid)
        self.tasks = TaskService(self.ledger, self.registry, gateway_state)
        self.admin_hash = admin_hash
        self.admin_id = digest("operator/" + admin_hash)
        self.sockets = sockets
        self.listeners = {}
        self.stop = asyncio.Event()
        self.serial = asyncio.Lock()
        self.verbs = {v for verbs in VERBS["by_role"].values() for v in verbs}
        self.verbs.update({"adapter.turn.admit", "seat.register", "seat.renew", "seat.revoke", "card.issue", "delivery.record", "events.validate", "adapter.validate"})

    @staticmethod
    def socket_permissions(path, gid):
        os.chmod(path, 0o600)
        if gid is not None:
            os.chown(path, -1, gid)
            os.chmod(path, 0o660)

    async def bind(self, sid, gid):
        path = self.sockets / (sid + ".sock")
        # Both daemon locks are held. Remove only leftover sockets in the
        # dedicated, daemon-owned namespace (SIGKILL leaves their names behind).
        if os.path.lexists(path):
            if any(path.samefile(self.sockets / (active + ".sock")) for active in self.listeners):
                raise ValueError("seat path aliases an active endpoint on this filesystem")
            if not stat.S_ISSOCK(path.lstat().st_mode):
                raise ValueError(f"socket path occupied by another file: {path}")
            path.unlink()
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.bind(str(path))
        except BaseException:
            sock.close()
            raise
        try:
            self.socket_permissions(path, gid)
            listener = await asyncio.start_unix_server(
                lambda rd, wr: self.connection(sid, rd, wr), sock=sock, limit=MAX_FRAME)
            self.listeners[sid] = listener
        except BaseException:
            sock.close()
            path.unlink(missing_ok=True)
            raise

    async def register(self, params):
        if not {"seat", "expires_utc_ms"} <= params.keys() <= {"seat", "expires_utc_ms", "owner_uid", "socket_gid", "renew_on_activity"}:
            raise ServiceError("invalid_request", "expected seat, expiry and optional owner_uid, socket_gid, renew_on_activity")
        seat = params["seat"]
        approval, cred, token = self.registry.prepare(**params)
        sid, gid = cred["seat_id"], cred["socket_gid"]
        path = self.sockets / (sid + ".sock")
        new_listener = sid not in self.listeners
        previous_gid = self.registry.credentials.get(sid, {}).get("socket_gid")
        try:
            if new_listener:
                await self.bind(sid, gid)
            elif gid != previous_gid:
                self.socket_permissions(path, gid)
        except (OSError, ValueError) as exc:
            if not new_listener and gid != previous_gid:
                self.socket_permissions(path, previous_gid)
            raise ServiceError("invalid_endpoint", "cannot provision seat socket with requested group") from exc
        try:
            previous = self.registry.seats.get(sid)
            old_caps = limits(previous["budget"]) if previous else {}
            new_caps = limits(seat["budget"])
            shrinking = any(new_caps[m] < value for m, value in old_caps.items())
            with self.tasks.model_usage.locked_usage() if shrinking else nullcontext() as usage:
                if shrinking:
                    self.tasks.reservations.check_capacity(seat, usage)
                self.registry.register(seat, approval, cred)
        except BaseException:
            if new_listener:
                self.listeners.pop(sid).close()
                path.unlink(missing_ok=True)
            elif gid != previous_gid:
                self.socket_permissions(path, previous_gid)
            raise
        return dict(credential_id=cred["credential_id"], expires_utc_ms=cred["expires_utc_ms"],
                    token=token, seat_id=sid, generation=cred["generation"], socket_gid=gid, endpoint=str(path))

    async def dispatch(self, sid, uid, request, audit):
        verb, params = request.get("verb"), request.get("params")
        if not isinstance(verb, str) or not isinstance(params, dict):
            raise ServiceError("invalid_request", "expected verb and parameter object")
        if sid == "admin":
            token = request.get("token")
            if (uid != os.geteuid() or type(token) is not str
                    or not hmac.compare_digest(self.admin_hash, token_hash(token))):
                raise ServiceError("unauthorized", "invalid operator credential")
            audit["credential_id"] = self.admin_id
            if set(request) != {"verb", "params", "token"}:
                raise ServiceError("invalid_request", "unexpected operator identity fields")
            if verb == "seat.register":
                return await self.register(params)
            if verb == "seat.renew":
                if set(params) != {"credential_id"} or not isinstance(params["credential_id"], str):
                    raise ServiceError("invalid_request", "expected credential_id")
                return self.registry.renew_current(params["credential_id"])
            if verb == "seat.revoke":
                if set(params) != {"credential_id"} or not isinstance(params["credential_id"], str):
                    raise ServiceError("invalid_request", "expected credential_id")
                return self.registry.revoke(params["credential_id"])
            if verb == "adapter.validate":
                if set(params) != {"adapter"}:
                    raise ServiceError("invalid_request", "expected adapter")
                validate("adapter", params["adapter"])
                return {"valid": True}
            return self.tasks.admin(verb, params)

        seat, audit["credential_id"] = self.registry.authenticate(sid, request, uid)
        if ("include_context" in request and type(request["include_context"]) is not bool
                or set(request) - {"include_context"} != {"verb", "params", "token", "seat_id", "generation"}):
            raise ServiceError("invalid_request", "unexpected seat request fields")
        result = self.tasks.call(seat, verb, params)
        self.registry.renew(sid, seat["generation"], audit["credential_id"], activity=True)
        return result

    async def connection(self, sid, reader, writer):
        audit = dict(endpoint_seat=sid, credential_id=None, verb=None, params_digest=None,
                     generation=None)
        try:
            try:
                raw = await asyncio.wait_for(reader.readline(), timeout=5)
                if not raw.endswith(b"\n") or len(raw) > MAX_FRAME:
                    raise ValueError("incomplete or oversized request")
                request = decode(raw)
                malformed = False
            except (ValueError, RecursionError, TimeoutError):
                request, malformed = {}, True
            async with self.serial:
                if self.stop.is_set():
                    return
                if sid != "admin" and sid in self.registry.seats:
                    audit["generation"] = self.registry.seats[sid]["generation"]
                    audit["credential_id"] = self.registry.identify(request.get("token"))
                if type(request.get("generation")) is int:
                    audit["presented_generation"] = request["generation"]
                verb = request.get("verb")
                if isinstance(verb, str) and verb in self.verbs:
                    audit["verb"] = verb
                audit["params_digest"] = digest(request.get("params"))
                try:
                    if malformed:
                        raise ServiceError("invalid_request", "malformed JSON request")
                    result = await self.dispatch(sid, peer_uid(writer.get_extra_info("socket")), request, audit)
                    response = {"ok": True, "result": result}
                    if sid != "admin" and request.get("include_context"):
                        context = self.tasks.progress_context(self.registry.seats[sid], request["params"].get("task_id"))
                        if context is not None:
                            response["context"] = context
                except ServiceError as exc:
                    response = {"ok": False, "error": exc.code, "message": str(exc)}
                except Exception:
                    # A storage or service invariant may be indeterminate. Stop
                    # admitting calls and let the next launch replay durable state.
                    self.stop.set()
                    raise
                # Registration returns its secret only to the operator. The audit
                # commits a digest of the public receipt, never a reusable secret.
                public = response
                if verb == "seat.register" and response["ok"]:
                    public = {**response, "result": {k: v for k, v in result.items() if k != "token"}}
                audit.update(utc_ms=now_ms(), ok=response["ok"], error=response.get("error"),
                             result_digest=digest(public))
                try:
                    self.ledger.append("daemon-audit", audit, secrets.token_hex(16))
                except Exception:
                    self.stop.set()
                    raise
            writer.write(json.dumps(response, ensure_ascii=False, allow_nan=False).encode("utf-8") + b"\n")
            await writer.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            writer.close()

    async def serve(self):
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.stop.set)
        self.tasks.development.start(self.stop.set)
        try:
            for sid, cred in self.registry.credentials.items():
                if not self.registry.endpoint_enabled(cred):
                    # A v1 UID-only approval did not delegate a group. The
                    # operator can register the next generation on admin.sock.
                    print(f"{sid} generation {cred['generation']}: missing approved socket group; "
                          "register the next generation to activate this endpoint", file=sys.stderr)
                    continue
                await self.bind(sid, cred.get("socket_gid"))
            await self.bind("admin", None)
            await self.stop.wait()
        finally:
            for sid, listener in self.listeners.items():
                listener.close()
                await listener.wait_closed()
                (self.sockets / (sid + ".sock")).unlink(missing_ok=True)
            await self.tasks.development.drain()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--sockets", type=Path, required=True)
    parser.add_argument("--admin-token-file", type=Path, required=True)
    parser.add_argument("--gateway-state", type=Path, default=os.environ.get("LAB_GATEWAY_STATE"), help="read-only mount of the trusted model meter")
    parser.add_argument("--test-same-uid", action="store_true",
                        help="permit test seat registrations sharing the operator UID")
    args = parser.parse_args()
    os.umask(0o077)
    state, sockets = args.state.absolute(), args.sockets.absolute()
    shared_path = sockets.resolve()
    if shared_path.is_relative_to(state.resolve()) or state.resolve().is_relative_to(shared_path):
        raise ValueError("specify separate state and socket directories")
    if not args.test_same_uid:
        homes = {Path.home().resolve()}
        try:
            homes.add(Path(pwd.getpwuid(os.geteuid()).pw_dir).resolve())
        except KeyError:
            pass  # a numeric container UID may lack a passwd entry
        if any(shared_path.is_relative_to(home) for home in homes):
            raise ValueError("place the shared socket directory outside the operator home")
    private_directory(state, mode=0o700)
    private_directory(sockets, mode=0o711)
    with ExitStack() as locks:
        lock_directory(locks, state)
        lock_directory(locks, sockets)
        daemon = Server(state, sockets, admin_secret(args.admin_token_file), args.test_same_uid, args.gateway_state)
        asyncio.run(daemon.serve())


if __name__ == "__main__":
    main()
