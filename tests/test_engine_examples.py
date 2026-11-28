"""The worked examples from the P3 problem statement, one test each."""
from engine import RuleIndex, price_cart, refund_amount, spread_discount

SHIRTS_AND_CAP = {"lines": [{"sku": "shirt", "category": "tops", "price": 2000, "qty": 2},
                            {"sku": "cap", "category": "hats", "price": 1000, "qty": 1}]}
X = {"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}}
Y = {"id": "Y", "type": "percent_off", "target": {"sku": "shirt"}, "percent": 40}


def test_greedy_is_wrong():
    # Greedy takes X first ($10 saving) and ends at $40; the best price is Y on both shirts: $34.
    quote = price_cart(SHIRTS_AND_CAP, RuleIndex([X, Y], version=12))
    assert quote["total"] == 3400
    assert [(a["rule"], a["units"], a["saving"]) for a in quote["applied"]] == [("Y", ["shirt#1", "shirt#2"], 1600)]
    assert quote["rejected"] == [{"rule": "X", "reason": "worse_total"}]
    assert quote["version"] == 12


def test_exclusivity_group():
    cart = {"lines": [{"sku": "pizza", "price": 1000, "qty": 1}]}
    p = {"id": "P", "type": "percent_off", "target": {"sku": "pizza"}, "percent": 10, "exclusive_group": "g"}
    q = {"id": "Q", "type": "percent_off", "target": {"sku": "pizza"}, "percent": 15, "exclusive_group": "g"}
    quote = price_cart(cart, [p, q])
    assert quote["total"] == 850 and [a["rule"] for a in quote["applied"]] == ["Q"]
    assert quote["rejected"] == [{"rule": "P", "reason": "exclusive_with Q"}]


def test_tie_break_is_priority_then_rule_id_and_stable():
    cart = {"lines": [{"sku": "a", "price": 1000, "qty": 1}, {"sku": "b", "price": 1000, "qty": 1}]}
    rule = lambda rid, sku, **kw: {"id": rid, "type": "fixed_off", "target": {"sku": sku}, "amount": 100,
                                   "exclusive_group": "g", **kw}
    # Same saving on different items, one group: the lower rule id wins...
    first = price_cart(cart, [rule("B", "a"), rule("A", "b")])
    assert [a["rule"] for a in first["applied"]] == ["A"]
    # ...unless the other has a higher priority, whichever item it is on.
    assert [a["rule"] for a in price_cart(cart, [rule("B", "a", priority=5), rule("A", "b")])["applied"]] == ["B"]
    assert all(price_cart(cart, [rule("A", "b"), rule("B", "a")]) == first for _ in range(1000))


def test_exact_spread_and_partial_return():
    cart = {"lines": [{"sku": s, "price": 1000, "qty": 1} for s in "abc"]}
    quote = price_cart(cart, [{"id": "T", "type": "spend_threshold", "min_spend": 0, "amount": 1000}])
    assert quote["line_discounts"] == [333, 333, 334] and sum(quote["line_discounts"]) == 1000
    assert spread_discount(1000, [1000, 1000, 1000]) == [333, 333, 334]
    # Returning the line that carried 334 refunds what was paid for it: 1000 - 334 = 666.
    assert refund_amount(line_net=1000 - 334, line_qty=1, already_returned=0, returning=1) == 666


def test_trace_shape():
    quote = price_cart(SHIRTS_AND_CAP, RuleIndex([X, Y], version=12))
    applied = quote["applied"][0]
    assert {"rule", "units", "saving"} <= applied.keys()
    assert quote["rejected"][0].keys() == {"rule", "reason"}
    assert {"version", "subtotal", "discount", "total", "line_discounts", "optimal"} <= quote.keys()
