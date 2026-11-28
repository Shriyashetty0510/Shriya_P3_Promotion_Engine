"""Per-unit returns and the spend-threshold claw-back (engine/returns.py), pure functions of a quote."""
import json
import random
from pathlib import Path

import pytest

from engine import RuleIndex, price_cart, refund_entitlement, unit_table

PACK = json.loads((Path(__file__).parents[1] / "harness" / "golden_carts.json").read_text())


def L(sku, price, qty=1, cat="c"):
    return {"sku": sku, "category": cat, "price": price, "qty": qty}


def priced(rules, lines, version=1):
    index = RuleIndex(rules, version)
    cart = {"lines": lines}
    result = price_cart(cart, index)
    thresholds = {a["rule"]: index.rules[index.position[a["rule"]]]["min_spend"]
                  for a in result["applied"] if a["level"] == "order"}
    return cart, result, unit_table(lines, result), thresholds


@pytest.mark.parametrize("case", PACK, ids=[c["name"] for c in PACK])
def test_unit_nets_add_up_to_lines_and_total(case):
    cart, result, table, _ = priced(case["rules"], case["cart"]["lines"])
    assert all(u["net"] >= 0 for u in table)
    assert sum(u["net"] for u in table) == result["total"]
    for n, line in enumerate(cart["lines"]):
        assert sum(u["net"] for u in table if u["line"] == n) == line["price"] * line["qty"] - result["line_discounts"][n]


@pytest.mark.parametrize("case", PACK, ids=[c["name"] for c in PACK])
def test_returning_everything_refunds_exactly_what_was_paid(case):
    _, result, table, thresholds = priced(case["rules"], case["cart"]["lines"])
    rng = random.Random(7)
    for _ in range(20):                                   # any order, any split into returns
        order = [u["id"] for u in table]
        rng.shuffle(order)
        returned, refunded = set(), 0
        while order:
            step = [order.pop() for _ in range(min(len(order), rng.randint(1, 3)))]
            returned |= set(step)
            now = max(0, refund_entitlement(table, result, thresholds, returned) - refunded)
            refunded += now
        assert refunded == result["total"]


def test_free_unit_refunds_nothing_and_paid_unit_refunds_its_price():
    cart, result, table, thresholds = priced(
        [{"id": "B", "type": "buy_x_get_y", "buy": {"sku": "p", "qty": 2}, "get": {"sku": "p"}}], [L("p", 1000, 3)])
    nets = sorted(u["net"] for u in table)
    assert nets == [0, 1000, 1000] and result["total"] == 2000
    free = next(u["id"] for u in table if u["net"] == 0)
    assert refund_entitlement(table, result, thresholds, {free}) == 0
    paid = next(u["id"] for u in table if u["net"] == 1000)
    assert refund_entitlement(table, result, thresholds, {paid}) == 1000      # the line average would say 666


THRESHOLD = [{"id": "T", "type": "spend_threshold", "min_spend": 3000, "amount": 300}]
THREE = [L("a", 1000), L("b", 1000), L("c", 1000)]


def test_return_below_the_threshold_claws_back_the_whole_order_discount():
    _, result, table, thresholds = priced(THRESHOLD, THREE)
    assert result["total"] == 2700 and thresholds == {"T": 3000}
    ids = [u["id"] for u in table]
    first = refund_entitlement(table, result, thresholds, {ids[0]})
    assert first == 700                                       # not 900: 2000 left is below 3000, so the 300 is lost
    second = refund_entitlement(table, result, thresholds, {ids[0], ids[1]}) - first
    assert second == 1000
    third = refund_entitlement(table, result, thresholds, set(ids)) - first - second
    assert (first, second, third) == (700, 1000, 1000) and first + second + third == 2700


def test_return_that_keeps_the_order_above_the_threshold_refunds_its_share():
    rules = [{"id": "T", "type": "spend_threshold", "min_spend": 2000, "amount": 300}]
    _, result, table, thresholds = priced(rules, THREE)
    assert refund_entitlement(table, result, thresholds, {table[0]["id"]}) == 900      # 1000 - its 100 share


def test_no_return_no_refund():
    _, result, table, thresholds = priced(THRESHOLD, THREE)
    assert refund_entitlement(table, result, thresholds, set()) == 0


def test_random_carts_with_thresholds_never_refund_more_than_paid_and_sum_exactly():
    rng = random.Random(3)
    for _ in range(300):
        lines = [L(f"s{i}", rng.randint(100, 3000), rng.randint(1, 4), cat=f"k{i % 2}") for i in range(rng.randint(1, 5))]
        rules = [{"id": "T1", "type": "spend_threshold", "min_spend": rng.randint(0, 6000), "percent": rng.randint(1, 30)},
                 {"id": "T2", "type": "spend_threshold", "min_spend": rng.randint(0, 6000), "amount": rng.randint(1, 500),
                  "stackable": True},
                 {"id": "I", "type": "percent_off", "target": {"category": "k0"}, "percent": rng.randint(0, 50)}]
        _, result, table, thresholds = priced(rules, lines)
        assert sum(u["net"] for u in table) == result["total"]
        ids = [u["id"] for u in table]
        rng.shuffle(ids)
        returned, refunded = set(), 0
        for unit in ids:
            returned.add(unit)
            refunded += max(0, refund_entitlement(table, result, thresholds, returned) - refunded)
            assert refunded <= result["total"]
        assert refunded == result["total"]
