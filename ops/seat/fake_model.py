"""Offline CI upstream. A deterministic action policy for testing the pilot transport."""
import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def next_action(state):
    if state["state"] == "issued":
        return {"verb": "task.ack"}
    if not state["discovered"]:
        return {"verb": "input.list"}
    for name in state["cases"]:
        if name not in state["runs"]:
            return {"verb": "dev.run", "case": name}
    for name in state["cases"]:
        if state["results"].get(name, {}).get("verdict") != "valid":
            return {"verb": "dev.result", "case": name}
    return {"verb": "task.done" if state["frozen"] else "freeze"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 262144:
                raise ValueError
            req = json.loads(self.rfile.read(size))
            if req["model"] != "deepseek-flash" or req["thinking"] != {"type": "disabled"}:
                raise ValueError
            state = json.loads(req["messages"][-1]["content"])["seat_state"]
            action = json.dumps({"tool": "lab", "args": next_action(state)})
        except (KeyError, TypeError, ValueError):
            self.send_error(400)
            return
        result = {"object": "chat.completion", "id": "offline", "model": "deepseek-flash",
                  "choices": [{"index": 0, "message": {"role": "assistant", "content": action},
                               "finish_reason": "stop"}],
                  "usage": {"prompt_tokens": 40, "completion_tokens": 20, "total_tokens": 60}}
        raw = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    with ThreadingHTTPServer(("0.0.0.0", parser.parse_args().port), Handler) as server:
        server.serve_forever()
