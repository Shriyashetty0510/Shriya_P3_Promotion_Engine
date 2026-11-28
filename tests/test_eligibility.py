"""Customer conditions as a pure function of order history."""
from datetime import datetime, timezone

from engine.eligibility import THIRTY_DAYS, blocked_rules

ONCE = {"id": "WELCOME", "condition": {"type": "once_per_30_days"}}
THIRD = {"id": "THIRD", "condition": {"type": "nth_visit", "nth": 3}}
NOW = int(datetime(2026, 11, 20, 12, tzinfo=timezone.utc).timestamp())


def confirmed(at, *claims):
    return ("confirmed", at, at + 300, claims)


def test_anonymous_customers_get_no_conditioned_offers():
    assert set(blocked_rules([ONCE, THIRD], "", [], NOW)) == {"WELCOME", "THIRD"}


def test_once_per_30_days_window_is_exact():
    assert "WELCOME" not in blocked_rules([ONCE], "c", [], NOW)
    assert "WELCOME" in blocked_rules([ONCE], "c", [confirmed(NOW - THIRTY_DAYS + 1, "WELCOME")], NOW)
    assert "WELCOME" not in blocked_rules([ONCE], "c", [confirmed(NOW - THIRTY_DAYS, "WELCOME")], NOW)
    assert "WELCOME" not in blocked_rules([ONCE], "c", [confirmed(NOW - 60, "OTHER")], NOW)


def test_reservations_hold_the_claim_until_they_expire_or_are_cancelled():
    live = ("reserved", NOW - 10, NOW + 290, ("WELCOME",))
    expired = ("reserved", NOW - 400, NOW - 100, ("WELCOME",))
    cancelled = ("cancelled", NOW - 10, NOW + 290, ("WELCOME",))
    assert "WELCOME" in blocked_rules([ONCE], "c", [live], NOW)
    assert "WELCOME" not in blocked_rules([ONCE], "c", [expired], NOW)
    assert "WELCOME" not in blocked_rules([ONCE], "c", [cancelled], NOW)


def test_nth_visit_counts_this_calendar_month_including_pending_orders():
    last_month = int(datetime(2026, 10, 31, 23, tzinfo=timezone.utc).timestamp())
    two_this_month = [confirmed(NOW - 3600), confirmed(NOW - 7200), confirmed(last_month)]
    assert "THIRD" not in blocked_rules([THIRD], "c", two_this_month, NOW)
    assert "THIRD" in blocked_rules([THIRD], "c", two_this_month[:1], NOW)            # this would be visit 2
    pending = ("reserved", NOW - 5, NOW + 295, ())
    assert "THIRD" in blocked_rules([THIRD], "c", two_this_month + [pending], NOW)    # visit 4 now
