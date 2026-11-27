"""A minimal streaming chat-completions stand-in for image-only tests of the pi seat (no gateway, no D3).

python3 fake_sse.py PORT POLICY   (POLICY: "stall" answers one `sleep 600` bash call, then text)
It speaks the SSE shape the gateway synthesizes (docs/design/pi-seat.md section 2) on 127.0.0.1 only.
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        turn = sum(m["role"] == "assistant" for m in req["messages"])
        if turn == 0:
            delta = {"role": "assistant", "content": None, "tool_calls": [{"index": 0, "id": "call_0", "type": "function",
                     "function": {"name": "bash", "arguments": json.dumps({"command": "sleep 600"})}}]}
            reason = "tool_calls"
        else:
            delta, reason = {"role": "assistant", "content": "finished"}, "stop"
        chunks = [{"id": "x", "object": "chat.completion.chunk", "created": 1, "model": "deepseek-flash",
                   "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                  {"id": "x", "object": "chat.completion.chunk", "created": 1, "model": "deepseek-flash",
                   "choices": [{"index": 0, "delta": {}, "finish_reason": reason}]},
                  {"id": "x", "object": "chat.completion.chunk", "created": 1, "model": "deepseek-flash", "choices": [],
                   "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}]
        raw = b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks) + b"data: [DONE]\n\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
