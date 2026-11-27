"""OpenAI-format chat completions with bounded requests and one fixed provider route.

Plain-text messages (the lite agent) and, since line P1, native tool calls with a
synthesized stream (pi 1.5.2). The admitted request shape is a strict allowlist
built from a capture of what pi 1.5.2 sends (tests/fixtures/pi-1.5.2-requests.json).
"""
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
# pi resends the whole context every turn (contextWindow 131072 tokens).
MAX_REQUEST_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_MESSAGES = 2048
MAX_OUTPUT = 8192
MAX_TOOLS = 32
MAX_TOOL_SCHEMA_BYTES = 64 * 1024
MAX_TOOL_CALLS = 32
MAX_TEXT_PARTS = 256
# Below pi's 300 s HTTP idle timeout; an 8192-token non-streamed answer can take minutes.
UPSTREAM_TIMEOUT = 240
REQUEST_KEY = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
FUNCTION_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
CALL_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
FINISH_REASONS = ("stop", "length", "tool_calls", "content_filter", "insufficient_system_resource")
TOOL_CHOICES = ("auto", "none", "required")
# The complete request allowlist. Everything else is denied (400). The gateway
# consumes stream/stream_options itself, renames max_completion_tokens to
# max_tokens, and drops an empty tools list; nothing else is silently dropped.
TOP_LEVEL = frozenset({"model", "messages", "max_tokens", "max_completion_tokens", "temperature", "thinking",
                       "stream", "stream_options", "tools", "tool_choice"})
# Reservation framing in bytes (each byte bounds at most one token, see README):
MESSAGE_FRAMING = 128      # role/BOS/EOS/turn markers and <tool_result> tags per message
TOOL_CALL_FRAMING = 128    # <DSML calls>/<DSML invoke name=...> block per tool call
PARAMETER_FRAMING = 96     # <DSML parameter name=.. string=..>..</DSML parameter> per argument
TOOLS_FRAMING = 2048       # the fixed "## Tools" system-prompt template (about 1.4 KB) and tool_choice
REQUEST_FRAMING = 1024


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


def size(text):
    """Upper bound on the tokens of one string: its UTF-8 bytes, also after NFKD decomposition."""
    return max(len(text.encode()), len(unicodedata.normalize("NFKD", text).encode()))


def text_content(value):
    """A string, or an array of only {"type":"text","text":...} parts, flattened as the encoder does."""
    if isinstance(value, str):
        return value
    if (isinstance(value, list) and 1 <= len(value) <= MAX_TEXT_PARTS
            and all(isinstance(p, dict) and set(p) == {"type", "text"} and p["type"] == "text"
                    and isinstance(p["text"], str) for p in value)):
        return "\n\n".join(p["text"] for p in value)
    raise ValueError


def tool_call(call):
    if (not isinstance(call, dict) or set(call) != {"id", "type", "function"} or call["type"] != "function"
            or not isinstance(call["id"], str) or not CALL_ID.fullmatch(call["id"])
            or not isinstance(call["function"], dict) or set(call["function"]) != {"name", "arguments"}
            or not isinstance(call["function"]["name"], str) or not FUNCTION_NAME.fullmatch(call["function"]["name"])
            or not isinstance(call["function"]["arguments"], str)):
        raise ValueError
    return {"id": call["id"], "type": "function",
            "function": {"name": call["function"]["name"], "arguments": call["function"]["arguments"]}}


def call_bound(call):
    """Bytes of a replayed tool call as the V4.1 encoder renders it (DSML parameters)."""
    name, args = call["function"]["name"], call["function"]["arguments"]
    bound = TOOL_CALL_FRAMING + size(call["id"]) + size(name) + size(args) + PARAMETER_FRAMING
    try:
        parsed = json.loads(args)
        if isinstance(parsed, str):
            parsed = json.loads(parsed)  # the encoder also accepts double-encoded arguments
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        # Non-string values are re-serialized with ", "/": " separators, so count them as rendered.
        for key, value in parsed.items():
            bound += PARAMETER_FRAMING + size(key) + size(
                value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
    return bound


def chat_messages(items):
    """Validate and normalize the conversation; return it with its byte bound."""
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_MESSAGES:
        raise ValueError
    out, bound, pending = [], 0, set()
    for message in items:
        if not isinstance(message, dict):
            raise ValueError
        role = message.get("role")
        # Every tool call is answered by tool messages directly after it, each id once.
        if role != "tool" and pending:
            raise ValueError
        if role in ("system", "user"):
            if set(message) != {"role", "content"}:
                raise ValueError
            content = text_content(message["content"])
            out.append({"role": role, "content": content})
            bound += size(content)
        elif role == "assistant":
            if not {"role", "content"} <= set(message) <= {"role", "content", "tool_calls"}:
                raise ValueError
            content, calls = message["content"], None
            if "tool_calls" in message:
                if not isinstance(message["tool_calls"], list) or not 1 <= len(message["tool_calls"]) <= MAX_TOOL_CALLS:
                    raise ValueError
                calls = [tool_call(c) for c in message["tool_calls"]]
            if not (isinstance(content, str) or (content is None and calls)):
                raise ValueError
            entry = {"role": "assistant", "content": content}
            bound += size(content or "")
            if calls:
                pending = {c["id"] for c in calls}
                if len(pending) != len(calls):
                    raise ValueError
                entry["tool_calls"] = calls
                bound += sum(call_bound(c) for c in calls)
            out.append(entry)
        elif role == "tool":
            if set(message) != {"role", "content", "tool_call_id"} or message["tool_call_id"] not in pending:
                raise ValueError
            pending.discard(message["tool_call_id"])
            content = text_content(message["content"])
            out.append({"role": "tool", "tool_call_id": message["tool_call_id"], "content": content})
            bound += size(message["tool_call_id"]) + size(content)
        else:
            raise ValueError
        bound += MESSAGE_FRAMING
    if pending:
        raise ValueError
    return out, bound


def chat_tools(items):
    if not isinstance(items, list) or len(items) > MAX_TOOLS:
        raise ValueError
    tools, names = [], set()
    for tool in items:
        if not isinstance(tool, dict) or set(tool) != {"type", "function"} or tool["type"] != "function":
            raise ValueError
        function = tool["function"]
        if (not isinstance(function, dict) or not {"name"} <= set(function) <= {"name", "description", "parameters"}
                or not isinstance(function["name"], str) or not FUNCTION_NAME.fullmatch(function["name"])
                or function["name"] in names
                or not isinstance(function.get("description", ""), str)
                or not isinstance(function.get("parameters", {}), dict)):
            raise ValueError
        names.add(function["name"])
        tools.append({"type": "function", "function": {k: function[k] for k in ("name", "description", "parameters")
                                                        if k in function}})
    if len(encode(tools)) > MAX_TOOL_SCHEMA_BYTES:
        raise Denied("tool_schema_too_large", 400)
    return tools


def payload(raw):
    """Return (upstream request, reserved tokens, stream options or None)."""
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        if not isinstance(obj, dict) or not {"model", "messages"} <= obj.keys() <= TOP_LEVEL:
            raise ValueError
        if obj["model"] != MODEL:
            raise Denied("model_not_allowed")
        if obj.get("thinking", {"type": "disabled"}) != {"type": "disabled"}:
            raise Denied("thinking_not_allowed")
        limits = [obj[k] for k in ("max_tokens", "max_completion_tokens") if k in obj]
        if len(limits) != 1 or type(limits[0]) is not int or not 1 <= limits[0] <= MAX_OUTPUT:
            raise ValueError
        max_tokens, = limits
        if "temperature" in obj and (type(obj["temperature"]) not in (int, float) or not 0 <= obj["temperature"] <= 2):
            raise ValueError
        stream = obj.get("stream", False)
        if type(stream) is not bool:
            raise ValueError
        options = obj.get("stream_options", {})
        if "stream_options" in obj and (not stream or not isinstance(options, dict)
                                        or not set(options) <= {"include_usage"}
                                        or type(options.get("include_usage", False)) is not bool):
            raise ValueError
        tools = chat_tools(obj.get("tools", []))
        if "tool_choice" in obj and (not tools or obj["tool_choice"] not in TOOL_CHOICES):
            raise ValueError
        # The public DeepSeek V4.1 chat encoder renders each content once, with
        # BOS/EOS/role/thinking boundary markers; tool schemas once in the system
        # prompt template, replayed tool calls as DSML parameter tags and tool
        # results inside <tool_result> tags. Byte-level BPE merges cannot
        # increase the UTF-8 byte count, so the bytes of everything rendered
        # plus fixed framing bound the prompt. No media, search, response
        # templates, prefix completion or hidden thinking are admitted.
        messages, reserve = chat_messages(obj["messages"])
        reserve += max_tokens + REQUEST_FRAMING
        upstream = {"model": MODEL, "messages": messages, "max_tokens": max_tokens}
        if "temperature" in obj:
            upstream["temperature"] = obj["temperature"]
        if tools:
            upstream["tools"] = tools
            # Rendered with json.dumps' default ", "/": " separators, unlike the compact limit above.
            reserve += TOOLS_FRAMING + size(json.dumps([t["function"] for t in tools], ensure_ascii=False))
        if "tool_choice" in obj:
            upstream["tool_choice"] = obj["tool_choice"]
        upstream["thinking"] = {"type": "disabled"}
        return upstream, reserve, ({"include_usage": options.get("include_usage", False)} if stream else None)
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError, OverflowError) as exc:
        raise Denied("invalid_chat_request", 400) from exc


def leaks(value, key):
    """Whether the provider key occurs in any decoded string of a reply (escaped JSON evades a byte scan)."""
    if isinstance(value, str):
        return key in value
    if isinstance(value, dict):
        return any(leaks(k, key) or leaks(v, key) for k, v in value.items())
    if isinstance(value, list):
        return any(leaks(v, key) for v in value)
    return False


def reply_message(reply, tools_offered):
    """The only reply fields an untrusted seat receives; raises ValueError on any other shape."""
    choice, = reply["choices"]
    message = choice["message"]
    if not isinstance(message, dict) or message["role"] != "assistant":
        raise ValueError
    content = message["content"]
    calls = message.get("tool_calls") or []
    if not isinstance(calls, list) or len(calls) > MAX_TOOL_CALLS or (calls and not tools_offered):
        raise ValueError
    calls = [tool_call({k: c[k] for k in ("id", "type", "function")}) for c in calls]
    if len({c["id"] for c in calls}) != len(calls):
        raise ValueError
    if not (isinstance(content, str) or (content is None and calls)):
        raise ValueError
    reason = choice.get("finish_reason")
    if reason not in FINISH_REASONS or (reason == "tool_calls" and not calls):
        raise ValueError
    out = {"role": "assistant", "content": content}
    if calls:
        out["tool_calls"] = calls
    return out, reason


def sse(reply, include_usage):
    """A complete answer as OpenAI chat.completion.chunk events: delta, finish, optional usage, [DONE]."""
    (choice,) = reply["choices"]
    head = {k: reply[k] for k in ("id", "created", "model")}
    head["object"] = "chat.completion.chunk"
    delta = {"role": "assistant", "content": choice["message"]["content"]}
    if "tool_calls" in choice["message"]:
        delta["tool_calls"] = [{"index": i, **c} for i, c in enumerate(choice["message"]["tool_calls"])]
    events = [{**head, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
              {**head, "choices": [{"index": 0, "delta": {}, "finish_reason": choice["finish_reason"]}]}]
    if include_usage:
        events.append({**head, "choices": [], "usage": reply["usage"]})
    return b"".join(b"data: " + encode(e) + b"\n\n" for e in events) + b"data: [DONE]\n\n"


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
            conn = http.client.HTTPSConnection(self.url.hostname, 443, timeout=UPSTREAM_TIMEOUT,
                                               context=ssl.create_default_context())
        else:
            conn = http.client.HTTPConnection(self.url.hostname, self.url.port, timeout=UPSTREAM_TIMEOUT)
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
        """Return (reply, stream): the known-field reply and None or {"include_usage": bool}."""
        if not REQUEST_KEY.fullmatch(request_key):
            raise Denied("invalid_idempotency_key", 400)
        obj, reserve, stream = payload(raw)
        record = self.meter.reserve(token, request_key, reserve, MODEL, self.upstream.fingerprint,
                                    max_output=obj["max_tokens"])
        try:
            # Always one non-streaming upstream call; a stream is synthesized afterwards.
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
            message, reason = reply_message(reply, "tools" in obj)
        except (KeyError, ValueError, TypeError) as exc:
            raise Denied("invalid_upstream_response", 502) from exc
        # Return only the known response fields; upstream errors, headers
        # and auxiliary fields do not pass through to an untrusted seat.
        result = {"id": "chatcmpl-" + record["request_id"], "object": "chat.completion",
                  "created": record["admitted_ms"] // 1000, "model": MODEL, "usage": usage,
                  "choices": [{"index": 0, "message": message, "finish_reason": reason}]}
        if leaks(result, self.upstream.key.decode("ascii")):
            raise Denied("unsafe_upstream_response", 502)
        return result, stream


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Never log request lines, arbitrary paths, headers or messages.

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def answer(self, status, obj, stream=None):
        if stream is None:
            body, kind = encode(obj), "application/json"
        else:
            # The whole event stream is known before the first byte is sent, so it
            # goes out with a Content-Length instead of chunked transfer encoding.
            body, kind = sse(obj, stream["include_usage"]), "text/event-stream; charset=utf-8"
        self.send_response(status)
        self.send_header("Content-Type", kind)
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
            reply, stream = self.server.gateway.complete(auth[0][7:], key, raw)
        except Denied as exc:
            self.answer(exc.status, {"error": {"code": exc.code}})
            return
        except Exception:
            self.answer(503, {"error": {"code": "gateway_unavailable"}})
            return
        self.answer(200, reply, stream)


class GatewayServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass  # Client disconnects and malformed requests never enter a traceback log.
