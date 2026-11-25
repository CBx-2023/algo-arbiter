"""An opt-in live projection never changes the authoritative idempotency receipt."""
from lab.daemon.client import call
from lab.daemon.tests.test_socket import SocketFixture


class LiveContextTest(SocketFixture):
    def test_ack_replay_and_repeated_input_list_supply_live_guidance(self):
        self.bootstrap()
        work = self.work()
        self.issue(work)
        cred = self.seats[work["seat_id"]]
        def rpc(verb, **params):
            return call(cred["endpoint"], cred["token"], verb, seat_id=cred["seat_id"], generation=1,
                        include_context=True, **self.address(work), **params)
        claim = dict(expected_seq=1, request_key="claim")
        original = self.success(rpc("task.ack", **claim))
        self.success(rpc("input.list"))
        self.success(rpc("task.start", expected_seq=2, request_key="start"))
        replay = rpc("task.ack", **claim)
        self.assertEqual(self.success(replay), original)
        self.assertEqual((original["state"], original["seq"]), ("acknowledged", 2))
        current = replay["context"]["current"]
        self.assertEqual((current["state"], current["seq"]), ("in_progress", 3))
        self.assertNotIn("task.ack", replay["context"]["available_actions"])
        self.assertIn("dev.run", replay["context"]["available_actions"])
        self.assertEqual(rpc("input.list")["context"], replay["context"])
        self.assertEqual(self.show(work)["seq"], 3)
