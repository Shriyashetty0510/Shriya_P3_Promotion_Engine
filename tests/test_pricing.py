import itertools
from engine import price_cart

SHIRTS_CAP = {"lines": [{"sku": "shirt", "category": "top", "price": 2000, "qty": 2},
                        {"sku": "cap", "category": "hat", "price": 1000, "qty": 1}]}
X = {"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2},
     "get": {"sku": "cap", "qty": 1}}
Y = {"id": "Y", "type": "percent_off", "target": {"sku": "shirt"}, "percent": 40}


def test_greedy_is_wrong_case():
    # spec: best = Y on both shirts, cap full price = $34 (greedy X-first gives $40)
    r = price_cart(SHIRTS_CAP, [X, Y], version=12)
    assert r["total"] == 3400
    assert [a["rule"] for a in r["applied"]] == ["Y"]
    assert r["applied"][0]["saving"] == 1600
    assert r["rejected"] == [{"rule": "X", "reason": "worse_total"}]
    assert r["version"] == 12


def test_no_rules_full_price():
    assert price_cart(SHIRTS_CAP, [])["total"] == 5000


def test_not_applicable_rule_is_rejected_with_reason():
    r = price_cart(SHIRTS_CAP, [{"id": "Z", "type": "percent_off",
                                 "target": {"category": "shoes"}, "percent": 50}])
    assert r["total"] == 5000
    assert r["rejected"] == [{"rule": "Z", "reason": "not_applicable"}]


def test_fixed_off_never_exceeds_price():
    r = price_cart({"lines": [{"sku": "a", "category": "c", "price": 300, "qty": 1}]},
                   [{"id": "F", "type": "fixed_off", "target": {"sku": "a"}, "amount": 500}])
    assert r["total"] == 0


def test_buy2_get1_same_item_cheapest_free():
    cart = {"lines": [{"sku": "s", "category": "c", "price": 1000, "qty": 3}]}
    rule = {"id": "B", "type": "buy_x_get_y", "buy": {"sku": "s", "qty": 2},
            "get": {"sku": "s", "qty": 1}}
    assert price_cart(cart, [rule])["total"] == 2000


def test_unit_used_by_one_promotion_only():
    r = price_cart({"lines": [{"sku": "a", "category": "c", "price": 1000, "qty": 1}]},
                   [{"id": "P", "type": "percent_off", "target": {"sku": "a"}, "percent": 10},
                    {"id": "Q", "type": "percent_off", "target": {"sku": "a"}, "percent": 20}])
    assert r["total"] == 800 and len(r["applied"]) == 1


def test_deterministic_1000_runs_and_tie_break():
    # P and Q give identical savings -> same winner (lower id) with identical trace
    cart = {"lines": [{"sku": "a", "category": "c", "price": 1000, "qty": 1}]}
    rules = [{"id": "Q", "type": "percent_off", "target": {"sku": "a"}, "percent": 10},
             {"id": "P", "type": "percent_off", "target": {"sku": "a"}, "percent": 10}]
    first = price_cart(cart, rules)
    assert first["applied"][0]["rule"] == "P"
    assert all(price_cart(cart, rules) == first for _ in range(1000))


def test_rule_input_order_does_not_change_result():
    results = [price_cart(SHIRTS_CAP, list(p)) for p in itertools.permutations([X, Y])]
    assert all(r == results[0] for r in results)


def test_invariant_total_equals_subtotal_minus_line_savings():
    r = price_cart(SHIRTS_CAP, [X, Y])
    assert r["total"] == r["subtotal"] - sum(a["saving"] for a in r["applied"])
