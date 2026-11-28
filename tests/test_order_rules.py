"""More than one order-level promotion: one non-stackable (best wins) plus any stackable ones."""
import itertools
import random

import pytest

from engine import RuleIndex, price_cart
from engine.rules import RuleError, normalize_rule

CART = {"lines": [{"sku": "a", "price": 1000, "qty": 1}, {"sku": "b", "price": 1000, "qty": 1},
                  {"sku": "c", "price": 1000, "qty": 1}]}


def order(rid, min_spend, stackable=False, group=None, priority=0, **reward):
    rule = {"id": rid, "type": "spend_threshold", "min_spend": min_spend, "priority": priority, **reward}
    if stackable:
        rule["stackable"] = True
    if group:
        rule["exclusive_group"] = group
    return rule


def test_non_stackable_order_rules_still_exclude_each_other():
    quote = price_cart(CART, [order("A", 1000, amount=300), order("B", 2000, amount=500)])
    assert [a["rule"] for a in quote["applied"]] == ["B"] and quote["total"] == 2500


def test_stackable_order_rules_combine_with_the_best_non_stackable_one():
    rules = [order("A", 1000, amount=300), order("B", 2000, amount=500),
             order("S1", 1000, stackable=True, amount=100), order("S2", 2500, stackable=True, percent=10)]
    quote = price_cart(CART, rules)
    assert [a["rule"] for a in quote["applied"]] == ["B", "S1", "S2"]
    # canonical order is rule id; each takes its share of what the earlier ones left: 500, then 100, then 10% of 2400.
    assert [a["saving"] for a in quote["applied"]] == [500, 100, 240]
    assert quote["total"] == 3000 - 840


def test_each_threshold_is_checked_on_the_value_after_item_promotions():
    rules = [{"id": "Y", "type": "percent_off", "target": {"sku": "a"}, "percent": 10},
             order("S", 3000, stackable=True, amount=150)]
    cart = {"lines": [{"sku": "a", "price": 1000, "qty": 1}, {"sku": "b", "price": 1000, "qty": 2}]}
    # With Y the order is worth 2900 and misses the 3000 threshold (saving 100 in total); without Y the
    # threshold qualifies for 150. The engine gives up the 100 item saving to win the larger one.
    quote = price_cart(cart, rules)
    assert quote["total"] == 3000 - 150 and [a["rule"] for a in quote["applied"]] == ["S"]


def test_one_stackable_rule_per_exclusive_group_the_larger_saving():
    rules = [order("S1", 0, stackable=True, group="g", amount=100), order("S2", 0, stackable=True, group="g", amount=250)]
    quote = price_cart(CART, rules)
    assert [a["rule"] for a in quote["applied"]] == ["S2"]
    assert {"rule": "S1", "reason": "exclusive_with S2"} in quote["rejected"]


def test_stackable_order_rule_in_a_group_an_item_rule_uses_still_loses_to_the_better_total():
    rules = [{"id": "I", "type": "fixed_off", "target": {"sku": "a"}, "amount": 50, "exclusive_group": "g"},
             order("S", 0, stackable=True, group="g", amount=400)]
    quote = price_cart(CART, rules)
    assert [a["rule"] for a in quote["applied"]] == ["S"] and quote["total"] == 2600


def test_lines_add_up_exactly_with_several_order_rules():
    rules = [order("A", 0, amount=1000), order("S1", 0, stackable=True, percent=7), order("S2", 0, stackable=True, amount=333)]
    quote = price_cart(CART, rules)
    assert sum(quote["line_discounts"]) == quote["discount"] == sum(a["saving"] for a in quote["applied"])
    for a in quote["applied"]:
        assert sum(a["line_shares"]) == a["saving"]
    assert all(d <= 1000 for d in quote["line_discounts"])


def test_deterministic_and_replayable():
    rules = [order("A", 0, amount=300), order("S1", 0, stackable=True, percent=5), order("S2", 0, stackable=True, percent=5)]
    first = price_cart(CART, rules)
    assert all(price_cart(CART, list(reversed(rules))) == first for _ in range(200))


def test_stackable_validation():
    assert normalize_rule(order("S", 0, stackable=True, group="g", amount=1))["stackable"] is True
    with pytest.raises(RuleError):
        normalize_rule({"id": "x", "type": "bundle_price", "price": 1, "items": [{"sku": "a"}], "stackable": True})


def _brute(subtotal, rules):
    """Best order-level saving by trying every valid set: one non-stackable at most, stackables one per group."""
    best = 0
    groups = [None] + [None] * 0
    for mask in itertools.product([0, 1], repeat=len(rules)):
        chosen = [r for r, m in zip(sorted(rules, key=lambda r: (-r["priority"], r["id"])), mask) if m]
        if sum(not r.get("stackable") for r in chosen) > 1:
            continue
        gs = [r["exclusive_group"] for r in chosen if r.get("exclusive_group")]
        if len(gs) != len(set(gs)):
            continue
        remaining, saved = subtotal, 0
        for r in chosen:
            if subtotal < r["min_spend"]:
                saved = -1
                break
            s = remaining * r["percent"] // 100 if "percent" in r else r["amount"]
            s = min(s, remaining)
            remaining -= s
            saved += s
        best = max(best, saved)
    return best


@pytest.mark.parametrize("seed", range(6))
def test_order_rules_match_brute_force(seed):
    rnd = random.Random(seed)
    for _ in range(120):
        rules = []
        for i in range(rnd.randint(1, 6)):
            reward = {"percent": rnd.randint(1, 40)} if rnd.random() < .5 else {"amount": rnd.randint(10, 900)}
            rules.append(order(f"R{i}", rnd.choice([0, 500, 1000, 2000, 2900, 3000]), stackable=rnd.random() < .6,
                               group=rnd.choice([None, None, "g", "h"]), priority=rnd.randint(0, 2), **reward))
        quote = price_cart(CART, RuleIndex(rules))
        assert quote["discount"] == _brute(3000, rules), (rules, quote["applied"])


@pytest.mark.parametrize("seed", range(4))
def test_item_savings_and_order_rules_together_match_brute_force(seed):
    """Item discounts lower the value an order threshold is checked on, so the engine must trade them off.
    Brute force: every subset of discounted items, then every valid set of order rules."""
    rnd = random.Random(500 + seed)
    for _ in range(80):
        prices = [rnd.choice([500, 1000, 1500]) for _ in range(3)]
        cart = {"lines": [{"sku": s, "price": p, "qty": 1} for s, p in zip("abc", prices)]}
        items = {s: rnd.randint(20, 400) for s in "abc" if rnd.random() < .7}
        rules = [{"id": f"I{s}", "type": "fixed_off", "target": {"sku": s}, "amount": amount} for s, amount in items.items()]
        orders = []
        for i in range(rnd.randint(1, 4)):
            reward = {"percent": rnd.randint(1, 30)} if rnd.random() < .5 else {"amount": rnd.randint(10, 500)}
            orders.append(order(f"R{i}", rnd.choice([0, 1000, 2000, 2500, 3000]), stackable=rnd.random() < .6,
                                group=rnd.choice([None, None, "g"]), priority=rnd.randint(0, 2), **reward))
        subtotal, best = sum(prices), 0
        for mask in itertools.product([0, 1], repeat=len(items)):
            item_saving = sum(items[s] for s, m in zip(items, mask) if m)
            base = subtotal - item_saving
            best = max(best, item_saving + _brute(base, orders))
        quote = price_cart(cart, RuleIndex(rules + orders))
        assert quote["discount"] == best, (cart, rules, orders, quote["applied"])


def test_two_capped_searches_in_one_quote_do_not_mix_up_their_selections():
    """Regression: a quote with two binding exclusive groups once rebuilt a selection from the wrong search
    object (and looped forever). Seed 14 of the brute-force test above produced it."""
    cart = {"lines": [{"sku": "a", "price": 1000, "qty": 1}, {"sku": "b", "price": 500, "qty": 1},
                      {"sku": "c", "price": 1500, "qty": 1}]}
    rules = [{"id": f"I{s}", "type": "fixed_off", "target": {"sku": s}, "amount": a} for s, a in
             {"a": 99, "b": 351, "c": 159}.items()]
    rules += [order("R0", 2500, percent=11), order("R1", 0, stackable=True, amount=370),
              order("R2", 3000, stackable=True, group="g", percent=14)]
    quote = price_cart(cart, rules)
    assert sum(quote["line_discounts"]) == quote["discount"] and quote["optimal"]
