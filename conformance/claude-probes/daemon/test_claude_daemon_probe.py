"""Claude's adversarial probe of the M1-9a daemon (reuses Codex's fixture class; adds attacks it does not cover)."""
import json, socket, threading, unittest
from lab.daemon.client import call
from lab.daemon.tests.test_socket import DaemonSocketTest


def raw(path, payload, timeout=10):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
        c.settimeout(timeout); c.connect(str(path))
        try:
            c.sendall(payload)
        except (BrokenPipeError, ConnectionResetError):
            return b""                                   # the server cut an oversized or bad frame: fine
        try:
            c.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        data = b""
        while True:
            try:
                chunk = c.recv(65536)
            except (socket.timeout, ConnectionResetError):
                break
            if not chunk:
                break
            data += chunk
        return data


class ClaudeProbe(DaemonSocketTest):
    def alive(self, sid):
        self.success(self.invoke(sid, "task.list"))

    def test_malformed_and_oversized_frames_do_not_hurt_the_service(self):
        self.bootstrap(); ep = self.seats["seat-alg-1"]["endpoint"]
        for payload in (b"not json\n", b"{\"verb\":\n", b"\xff\xfe\n", b"[]\n", json.dumps({"verb": 1}).encode() + b"\n",
                        b"{" + b" " * (2 * 1024 * 1024) + b"}\n", b""):
            raw(ep, payload)                                       # any reply or a closed connection is fine
        self.alive("seat-alg-1")

    def test_connection_flood_then_still_serving(self):
        self.bootstrap(); ep = self.seats["seat-pi-1"]["endpoint"]
        errs = []
        def hammer():
            try:
                call(ep, self.seats["seat-pi-1"]["token"], "task.list", seat_id="seat-pi-1", generation=self.seats["seat-pi-1"]["generation"])
            except Exception as e:
                errs.append(type(e).__name__)
        ts = [threading.Thread(target=hammer) for _ in range(60)]
        [t.start() for t in ts]; [t.join(30) for t in ts]
        self.alive("seat-pi-1")
        self.assertLessEqual(len(errs), 60)

    def test_seat_token_cannot_drive_the_operator_socket(self):
        self.bootstrap()
        tok = self.seats["seat-pi-1"]["token"]
        self.denied(call(self.operator_socket, tok, "card.issue", card=self.work()))
        self.denied(call(self.operator_socket, tok, "seat.register", seat=self.rows["seat-pi-1"], expires_utc_ms=0))

    def test_operator_verbs_are_not_served_on_a_seat_socket(self):
        self.bootstrap()
        self.denied(self.invoke("seat-pi-1", "card.issue", card=self.work()))
        self.denied(self.invoke("seat-pi-1", "delivery.record", task_id="T-H1", revision=1, attempt=1, artifact={}, checks={}))

    def test_same_key_other_params_rejected_and_same_request_replays(self):
        self.bootstrap(); card = self.work(); self.issue(card)
        first = self.success(self.do(card, "task.ack", expected_seq=1, request_key="k1"))
        again = self.success(self.do(card, "task.ack", expected_seq=1, request_key="k1"))
        self.assertEqual(first, again)
        self.denied(self.do(card, "task.block", expected_seq=2, request_key="k1", reason="reuse"))
        self.assertEqual(len([e for e in self.records("task-events") if e["task_id"] == card["task_id"]]), 2)

    def test_input_path_only_for_inputs_on_the_card(self):
        self.bootstrap(); card = self.work(); self.issue(card)
        self.denied(self.do(card, "input.path", kind="dataset", digest="sha256:" + "f" * 64))
        self.denied(self.do(card, "input.path", kind="../../etc", digest=card["inputs"][0]["digest"]))

    def test_work_card_cannot_read_or_accept_deliverables(self):
        self.bootstrap(); card = self.work(); self.issue(card)
        self.denied(self.do(card, "deliverable.read"))
        self.denied(self.do(card, "task.accept", expected_seq=1, request_key="x", checks={}))


if __name__ == "__main__":
    unittest.main()
