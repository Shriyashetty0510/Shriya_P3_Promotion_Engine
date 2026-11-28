"""Golden carts for customer-conditioned offers (once per 30 days, Nth visit), end to end:
order history -> eligibility -> priced total and trace. Totals are hand-computed literals."""
from datetime import datetime, timezone

import pytest

from engine import RuleIndex, blocked_rules, price_cart
from engine.eligibility import THIRTY_DAYS

NOW = int(datetime(2026, 11, 20, 12, tzinfo=timezone.utc).timestamp())
CART = {"lines": [{"sku": "pizza", "category": "food", "price": 1000, "qty": 2}]}      # subtotal 2000
WELCOME = {"id": "WELCOME", "type": "once_per_30_days", "amount": 500}                  # 5.00 off
THIRD = {"id": "THIRD", "type": "nth_visit", "nth": 3, "percent": 20}                   # 20% off the 3rd visit
MEMBER = {"id": "MEMBER", "type": "percent_off", "target": {"sku": "pizza"}, "percent": 10,
          "condition": {"type": "once_per_30_days"}}


def run(rules, customer, history):
    index = RuleIndex(rules, version=5)
    return price_cart(CART, index, blocked_rules(index.conditioned, customer, history, NOW), full_trace=True)


def used(at, *claims, status="confirmed"):
    return (status, at, at + 300, claims)


def reason(quote, rule):
    return next(r["reason"] for r in quote["rejected"] if r["rule"] == rule)


CASES = [
    # name, rules, customer, history, expected total, expected applied
    ("first_use_gets_offer", [WELCOME], "c1", [], 1500, ["WELCOME"]),
    ("used_yesterday_is_blocked", [WELCOME], "c1", [used(NOW - 86400, "WELCOME")], 2000, []),
    ("used_29_days_ago_is_blocked", [WELCOME], "c1", [used(NOW - THIRTY_DAYS + 1, "WELCOME")], 2000, []),
    ("used_exactly_30_days_ago_is_allowed", [WELCOME], "c1", [used(NOW - THIRTY_DAYS, "WELCOME")], 1500, ["WELCOME"]),
    ("live_reservation_blocks_second_branch", [WELCOME], "c1", [used(NOW - 1, "WELCOME", status="reserved")], 2000, []),
    ("expired_reservation_gives_offer_back", [WELCOME], "c1", [("reserved", NOW - 900, NOW - 600, ("WELCOME",))], 1500, ["WELCOME"]),
    ("cancelled_order_gives_offer_back", [WELCOME], "c1", [used(NOW - 60, "WELCOME", status="cancelled")], 1500, ["WELCOME"]),
    ("anonymous_gets_no_customer_offer", [WELCOME], "", [], 2000, []),
    ("other_offer_use_does_not_block", [WELCOME], "c1", [used(NOW - 60, "OTHER")], 1500, ["WELCOME"]),
    ("third_visit_gets_20_percent", [THIRD], "c1", [used(NOW - 7200), used(NOW - 3600)], 1600, ["THIRD"]),
    ("second_visit_gets_nothing", [THIRD], "c1", [used(NOW - 3600)], 2000, []),
    ("fourth_visit_gets_nothing", [THIRD], "c1", [used(NOW - 9000), used(NOW - 7200), used(NOW - 3600)], 2000, []),
    ("pending_order_counts_as_a_visit", [THIRD], "c1", [used(NOW - 7200), used(NOW - 60, status="reserved")], 1600, ["THIRD"]),
    ("condition_on_item_rule_blocked", [MEMBER], "c1", [used(NOW - 60, "MEMBER")], 2000, []),
    ("condition_on_item_rule_allowed", [MEMBER], "c1", [], 1800, ["MEMBER"]),
    ("blocked_offer_falls_back_to_next_best", [WELCOME, {"id": "FLAT", "type": "percent_off", "target": {"sku": "pizza"}, "percent": 5}],
     "c1", [used(NOW - 60, "WELCOME")], 1900, ["FLAT"]),
]


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_customer_golden(case):
    _, rules, customer, history, total, applied = case
    quote = run(rules, customer, history)
    assert quote["total"] == total
    assert sorted(a["rule"] for a in quote["applied"]) == sorted(applied)
    assert sum(quote["line_discounts"]) == quote["discount"] == 2000 - total
    assert quote["version"] == 5


def test_blocked_offer_is_explained_in_the_trace():
    quote = run([WELCOME], "c1", [used(NOW - 60, "WELCOME")])
    assert reason(quote, "WELCOME").startswith("customer_not_eligible: once_per_30_days already used")
    assert reason(run([THIRD], "c1", [used(NOW - 3600)]), "THIRD").startswith("customer_not_eligible: visit 2")
    assert reason(run([WELCOME], "", []), "WELCOME").startswith("customer_not_eligible")


def test_two_branches_same_second_exactly_one_gets_the_offer():
    """Both tills quote the same customer in the same second; redemptions are serialised, so the
    second one sees the first one's claim in its history."""
    history = []
    totals = []
    for _ in range(2):
        quote = run([WELCOME], "c1", history)
        totals.append(quote["total"])
        if quote["applied"]:
            history.append(used(NOW, "WELCOME", status="reserved"))
    assert totals == [1500, 2000]


def test_same_inputs_same_trace_1000_times():
    first = run([WELCOME, THIRD], "c1", [used(NOW - 7200), used(NOW - 3600)])
    assert all(run([WELCOME, THIRD], "c1", [used(NOW - 7200), used(NOW - 3600)]) == first for _ in range(1000))
