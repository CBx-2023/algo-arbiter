"""check_meter: the seat phase reconciles only its own card's gateway rows (D-018)."""
import unittest

from lab.mvp.seat_phase import check_meter

SEAT = "seat-mvp-x"


def row(status="reported", total=100, reserved=500, reason=None, seat=SEAT):
    return {"status": status, "reason": reason, "total_tokens": total if status == "reported" else None,
            "prompt_tokens": total - 10 if status == "reported" else None,
            "completion_tokens": 10 if status == "reported" else None, "reserved_tokens": reserved, "seat_id": seat}


def meter(committed=10_000, unconfirmed_elsewhere=160_289):
    return {"global_limit": 5_000_000, "global_committed": committed, "reserved_unconfirmed": unconfirmed_elsewhere}


def check(rows, real=True, budget=1_000, turns=10, m=None):
    return check_meter(rows, m or meter(), seat_id=SEAT, max_turns=turns, token_budget=budget, real=real)


class CheckMeter(unittest.TestCase):
    def test_other_cards_unconfirmed_reservations_do_not_block(self):
        self.assertIsNone(check([row(), row()]))           # the shared meter holds 160,289 unconfirmed elsewhere

    def test_own_upstream_unconfirmed_row_is_charged_at_reservation_in_real_mode(self):
        self.assertIsNone(check([row(), row("unknown", reserved=500, reason="upstream_unconfirmed")], budget=600))
        self.assertIn("exceed the card budget", check([row(), row("unknown", reserved=950, reason="upstream_unconfirmed")]))

    def test_fake_mode_admits_no_unconfirmed_row(self):
        self.assertIn("unconfirmed", check([row("unknown", reason="upstream_unconfirmed")], real=False))

    def test_other_states_seats_turns_and_global_limit_are_refused(self):
        self.assertIn("rows in state", check([row("unknown", reason="http_500")]))
        self.assertIn("another seat", check([row(seat="seat-other")]))
        self.assertIn("admitted turns", check([row()] * 3, turns=2))
        self.assertIn("global meter", check([row()], m=meter(committed=5_000_001)))


if __name__ == "__main__":
    unittest.main()
