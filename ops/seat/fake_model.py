"""Offline CI upstream. A deterministic action policy for testing the pilot transport."""
import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def next_action(observation):
    # Replay the paid attempt's first five choices before exercising recovery.
    turn = 25 - observation["turns_left"]
    prefix = ["task.ack", "input.list", "task.start", "task.ack", "input.list"]
    actions = observation["available_actions"]
    if turn == 5:
        assert observation["receipt"]["state"] == "acknowledged"
        assert observation["current"]["state"] == "in_progress"
        assert {a["args"]["case"] for a in actions if a["args"]["verb"] == "dev.run"} == {"odd-pair", "buffer-detour"}
    if turn <= len(prefix):
        return {"tool": "lab", "args": {"verb": prefix[turn - 1]}}
    if turn == 6:
        assert observation["consecutive_no_progress"] >= 2
    return next((a for a in actions if a["args"]["verb"] == "dev.run"), actions[0])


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
            observation = json.loads(req["messages"][-1]["content"])
            action = json.dumps(next_action(observation))
        except (KeyError, TypeError, ValueError, AssertionError):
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
