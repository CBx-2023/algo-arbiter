"""OpenAI-format text completions with bounded requests and one fixed provider route."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import secrets
import ssl
import stat
import unicodedata
from urllib.parse import urlsplit

from .meter import Denied, MODEL, sha

PROVIDER = "https://api.deepseek.com/chat/completions"
FAKE_KEY = b"public-test-only-gateway-secret"
MAX_REQUEST_BYTES = 256 * 1024
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
REQUEST_KEY = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")


def read_key(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077 or st.st_uid != os.geteuid() or st.st_size > 514:
            raise ValueError("provider credential requires an owner-only regular file")
        raw = stream.read(515).strip()
    if not 16 <= len(raw) <= 512 or any(x < 33 or x > 126 for x in raw):
        raise ValueError("invalid provider credential file")
    return raw


def unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate JSON field")
    return obj


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def payload(raw):
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        if not isinstance(obj, dict) or not {"model", "messages", "max_tokens"} <= obj.keys() <= {
                "model", "messages", "max_tokens", "temperature", "thinking"}:
            raise ValueError
        if obj["model"] != MODEL:
            raise Denied("model_not_allowed")
        if obj.get("thinking", {"type": "disabled"}) != {"type": "disabled"}:
            raise Denied("thinking_not_allowed")
        if not isinstance(obj["messages"], list) or not 1 <= len(obj["messages"]) <= 256:
            raise ValueError
        if type(obj["max_tokens"]) is not int or not 1 <= obj["max_tokens"] <= 8192:
            raise ValueError
        if "temperature" in obj and (type(obj["temperature"]) not in (int, float) or not 0 <= obj["temperature"] <= 2):
            raise ValueError
        # The public DeepSeek V4.1 chat encoder renders each plain content once,
        # with BOS/EOS/role/assistant/thinking boundary markers. No tool schemas,
        # response templates, search, media or hidden thinking are admitted.
        # Byte-level BPE merges cannot increase the UTF-8 byte count. Budget
        # 128 extra bytes per message and 1024 additional tokens for framing.
        reserve = obj["max_tokens"] + 1024
        for message in obj["messages"]:
            if (not isinstance(message, dict) or set(message) != {"role", "content"}
                    or message["role"] not in ("user", "system", "assistant")
                    or not isinstance(message["content"], str)):
                raise ValueError
            content = message["content"]
            reserve += 128 + max(len(content.encode()), len(unicodedata.normalize("NFKD", content).encode()))
        obj["thinking"] = {"type": "disabled"}
        return obj, reserve
    except (TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise Denied("invalid_chat_request", 400) from exc


def measured(value):
    if not isinstance(value, dict):
        return None
    names = ("prompt_tokens", "completion_tokens", "total_tokens")
    if any(type(value.get(k)) is not int or value[k] < 0 for k in names):
        return None
    if value["total_tokens"] != value["prompt_tokens"] + value["completion_tokens"]:
        return None
    return {k: value[k] for k in names}


class Upstream:
    def __init__(self, key, fake_url=None):
        self.key = key
        self.fingerprint = sha(key)[:8]
        self.url = urlsplit(PROVIDER if fake_url is None else fake_url)
        if fake_url is not None and (key != FAKE_KEY or self.url.scheme != "http"
                                     or self.url.hostname not in {"localhost", "127.0.0.1", "fake-upstream"}
                                     or self.url.username or self.url.password or self.url.query
                                     or self.url.fragment or self.url.path not in {"/chat/completions", "/v1/chat/completions"}):
            raise ValueError("test upstream must use a local fake service and the fixture credential")

    def chat(self, content):
        # http.client neither follows redirects nor inherits proxy environment.
        if self.url.scheme == "https":
            conn = http.client.HTTPSConnection(self.url.hostname, 443, timeout=100, context=ssl.create_default_context())
        else:
            conn = http.client.HTTPConnection(self.url.hostname, self.url.port, timeout=100)
        try:
            conn.request("POST", self.url.path, body=encode(content), headers={
                "Content-Type": "application/json", "Authorization": "Bearer " + self.key.decode("ascii")})
            reply = conn.getresponse()
            raw = reply.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise Denied("upstream_response_too_large", 502)
            if self.key in raw:
                raise Denied("unsafe_upstream_response", 502)
            try:
                value = json.loads(raw, object_pairs_hook=unique)
            except (ValueError, UnicodeError, RecursionError):
                value = {}
            return reply.status, value if isinstance(value, dict) else {}
        finally:
            conn.close()


class Gateway:
    def __init__(self, meter, upstream):
        self.meter, self.upstream = meter, upstream

    def complete(self, token, request_key, raw):
        if not REQUEST_KEY.fullmatch(request_key):
            raise Denied("invalid_idempotency_key", 400)
        obj, reserve = payload(raw)
        record = self.meter.reserve(token, request_key, reserve, MODEL, self.upstream.fingerprint,
                                    max_output=obj["max_tokens"])
        try:
            status, reply = self.upstream.chat(obj)
        except (OSError, http.client.HTTPException, Denied) as exc:
            self.meter.settle(record, None, "upstream_unconfirmed")
            raise Denied("upstream_unconfirmed", 502) from exc
        usage = measured(reply.get("usage"))
        self.meter.settle(record, usage, f"http_{status}")
        if status != 200:
            raise Denied(f"upstream_http_{status}", 502)
        if usage is None:
            raise Denied("upstream_usage_unconfirmed", 502)
        try:
            choice, = reply["choices"]
            message = choice["message"]
            if message["role"] != "assistant" or not isinstance(message["content"], str):
                raise ValueError
            reason = choice.get("finish_reason")
            if reason not in ("stop", "length", "content_filter", "insufficient_system_resource"):
                raise ValueError
            # Return only the known response fields; upstream errors, headers
            # and auxiliary fields do not pass through to an untrusted seat.
            return {"id": "chatcmpl-" + record["request_id"], "object": "chat.completion",
                    "created": record["admitted_ms"] // 1000, "model": MODEL, "usage": usage,
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": message["content"]},
                                 "finish_reason": reason}]}
        except (KeyError, ValueError, TypeError) as exc:
            raise Denied("invalid_upstream_response", 502) from exc


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Never log request lines, arbitrary paths, headers or messages.

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def answer(self, status, obj):
        body = encode(obj)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        self.answer(code, {"error": {"code": "invalid_http"}})

    def do_GET(self):
        if self.path == "/health":
            self.answer(200, {"ok": True})
        else:
            self.send_error(404)

    def do_POST(self):
        try:
            if self.path != "/v1/chat/completions":
                raise Denied("not_found", 404)
            auth = self.headers.get_all("Authorization", [])
            if len(auth) != 1 or not re.fullmatch(r"Bearer [A-Za-z0-9_-]{43}", auth[0]):
                raise Denied("invalid_gateway_token", 401)
            lengths = self.headers.get_all("Content-Length", [])
            if (self.headers.get("Transfer-Encoding") or len(lengths) != 1
                    or not re.fullmatch(r"[0-9]{1,8}", lengths[0])):
                raise Denied("invalid_content_length", 400)
            n = int(lengths[0])
            if not 1 <= n <= MAX_REQUEST_BYTES:
                raise Denied("request_too_large", 413)
            raw = self.rfile.read(n)
            if len(raw) != n:
                raise Denied("incomplete_body", 400)
            keys = self.headers.get_all("Idempotency-Key", [])
            if len(keys) > 1:
                raise Denied("invalid_idempotency_key", 400)
            key = keys[0] if keys else secrets.token_hex(16)
            reply = self.server.gateway.complete(auth[0][7:], key, raw)
        except Denied as exc:
            self.answer(exc.status, {"error": {"code": exc.code}})
            return
        except Exception:
            self.answer(503, {"error": {"code": "gateway_unavailable"}})
            return
        self.answer(200, reply)


class GatewayServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass  # Client disconnects and malformed requests never enter a traceback log.
