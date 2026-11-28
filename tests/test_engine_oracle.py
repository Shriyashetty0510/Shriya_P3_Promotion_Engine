"""The engine against an independent brute force on thousands of random tiny carts.

These are the tests that try to break the search: random mixes of every item rule
type (sku and category selectors), exclusive groups, priorities, stackable rules and
spend thresholds, including the cases where greedy is wrong.
"""
import random

import pytest

from engine import RuleIndex, price_cart
from engine import index as index_module
from tests.oracle import best_saving

SKUS, CATS = "abcd", ("x", "y")


def selector(rnd):
    return {"sku": rnd.choice(SKUS)} if rnd.random() < .6 else {"category": rnd.choice(CATS)}


def random_rule(rnd, i):
    kind = rnd.choice(["percent_off", "fixed_off", "buy_x_get_y", "bundle_price", "spend_threshold"])
    rule = {"id": f"R{i}", "type": kind, "priority": rnd.randint(0, 2)}
    if kind in ("percent_off", "fixed_off"):
        rule["target"] = selector(rnd)
        rule.update(percent=rnd.randint(1, 80)) if kind == "percent_off" else rule.update(amount=rnd.randint(10, 900))
        if rnd.random() < .2:
            rule["stackable"] = True
            return rule
    elif kind == "buy_x_get_y":
        rule.update(buy={**selector(rnd), "qty": rnd.randint(1, 2)}, get={**selector(rnd), "qty": 1})
        if rnd.random() < .3:
            rule["get_percent"] = 50
    elif kind == "bundle_price":
        rule.update(price=rnd.randint(100, 2500),
                    items=[{**selector(rnd), "qty": rnd.randint(1, 2)} for _ in range(rnd.randint(1, 2))])
    else:
        rule["min_spend"] = rnd.randint(0, 4000)
        rule.update(percent=rnd.randint(1, 30)) if rnd.random() < .5 else rule.update(amount=rnd.randint(10, 1500))
    if rnd.random() < .35:
        rule["exclusive_group"] = rnd.choice("gh")
    return rule


def random_cart(rnd, max_units):
    lines, units = [], 0
    while units < max_units and (not lines or rnd.random() < .7):
        qty = rnd.randint(1, min(2, max_units - units))
        lines.append({"sku": rnd.choice(SKUS), "category": rnd.choice(CATS),
                      "price": rnd.choice([100, 250, 400, 999, 1000, 1500, rnd.randint(1, 2000)]), "qty": qty})
        units += qty
    return {"lines": lines}


@pytest.mark.parametrize("seed", range(8))
def test_engine_matches_brute_force(seed):
    rnd = random.Random(seed)
    for _ in range(250):
        rules = [random_rule(rnd, i) for i in range(rnd.randint(0, 5))]
        cart = random_cart(rnd, max_units=5)
        result = price_cart(cart, rules)
        assert result["optimal"]
        assert result["discount"] == best_saving(cart, rules), (cart, rules, result)
        assert result["total"] == result["subtotal"] - result["discount"]
        assert sum(result["line_discounts"]) == result["discount"]
        assert sum(a["saving"] for a in result["applied"]) == result["discount"]


@pytest.mark.parametrize("seed", range(4))
def test_binding_spend_thresholds_match_brute_force(seed):
    """Thresholds placed just under the subtotal, so keeping them means giving up
    some item savings: the capped search (best_under) has to find the exact optimum."""
    rnd = random.Random(1000 + seed)
    for _ in range(200):
        rules = [random_rule(rnd, i) for i in range(rnd.randint(1, 4))]
        rules = [r for r in rules if r["type"] != "spend_threshold"]
        cart = random_cart(rnd, max_units=5)
        subtotal = sum(line["price"] * line["qty"] for line in cart["lines"])
        for j in range(rnd.randint(1, 2)):
            rules.append({"id": f"T{j}", "type": "spend_threshold", "min_spend": subtotal - rnd.randint(0, subtotal // 3),
                          "amount": rnd.randint(50, 1200)})
        result = price_cart(cart, rules)
        assert result["discount"] == best_saving(cart, rules), (cart, rules, result)
        assert sum(result["line_discounts"]) == result["discount"]


def test_index_never_changes_the_answer(monkeypatch):
    """The inverted index only skips work: pricing with it disabled gives the same result."""
    rnd = random.Random(99)
    cases = [(random_cart(rnd, 6), [random_rule(rnd, i) for i in range(rnd.randint(0, 7))]) for _ in range(400)]
    with_index = [price_cart(cart, rules, full_trace=True) for cart, rules in cases]
    every_item_rule = lambda self, lines: sorted(self._need)
    monkeypatch.setattr(index_module.RuleIndex, "select", every_item_rule)
    without_index = [price_cart(cart, rules, full_trace=True) for cart, rules in cases]
    assert with_index == without_index


def test_rule_order_never_matters():
    rnd = random.Random(7)
    for _ in range(300):
        rules = [random_rule(rnd, i) for i in range(rnd.randint(1, 6))]
        cart = random_cart(rnd, 6)
        shuffled = rules[:]
        rnd.shuffle(shuffled)
        assert price_cart(cart, rules) == price_cart(cart, shuffled)


def test_same_cart_priced_1000_times_gives_identical_result():
    rnd = random.Random(3)
    rules = [random_rule(rnd, i) for i in range(6)]
    cart = random_cart(rnd, 6)
    index = RuleIndex(rules, version=4)
    first = price_cart(cart, index)
    assert all(price_cart(cart, index) == first for _ in range(1000))


def test_bogo_on_equal_prices_puts_the_discount_on_the_better_item():
    cart = {"lines": [{"sku": "a", "category": "x", "price": 1000, "qty": 1},
                      {"sku": "d", "category": "x", "price": 1000, "qty": 1}]}
    rules = [
        {"id": "B", "type": "buy_x_get_y", "buy": {"category": "x", "qty": 1},
         "get": {"category": "x", "qty": 1}, "get_percent": 50},
        {"id": "S", "type": "fixed_off", "target": {"sku": "a"}, "amount": 845, "stackable": True},
    ]
    quote = price_cart(cart, rules)
    assert quote["total"] == 655 and quote["optimal"]
    assert quote["total"] == quote["subtotal"] - best_saving(cart, rules)
    assert quote["line_discounts"] == [845, 500]


@pytest.mark.parametrize("seed", range(6))
def test_same_pool_buy_x_get_y_with_tied_prices_matches_brute_force(seed):
    rnd = random.Random(5000 + seed)
    for _ in range(250):
        price = rnd.choice([400, 1000, 1500])
        lines = [{"sku": sku, "category": "x", "price": rnd.choice([price, price, rnd.randint(100, 2000)]),
                  "qty": rnd.randint(1, 2)} for sku in rnd.sample("abcd", rnd.randint(2, 3))]
        cart = {"lines": lines}
        rules = [{"id": "B", "type": "buy_x_get_y", "buy": {"category": "x", "qty": rnd.randint(1, 2)},
                  "get": {"category": "x", "qty": rnd.randint(1, 2)}, "get_percent": rnd.choice([50, 100])}]
        for j, sku in enumerate(rnd.sample("abcd", rnd.randint(1, 2))):
            if rnd.random() < .5:
                rules.append({"id": f"S{j}", "type": "fixed_off", "target": {"sku": sku},
                              "amount": rnd.randint(50, 1500), "stackable": True})
            else:
                rules.append({"id": f"S{j}", "type": "percent_off", "target": {"sku": sku},
                              "percent": rnd.randint(5, 90), "stackable": True})
        result = price_cart(cart, rules)
        assert result["optimal"]
        assert result["discount"] == best_saving(cart, rules), (cart, rules, result)
        assert sum(result["line_discounts"]) == result["discount"]
