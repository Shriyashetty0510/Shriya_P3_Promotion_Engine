import random
from engine import price_cart
from engine.spread import refund_for_line

SHIRT_CAP = {"lines": [{"sku": "shirt", "category": "top", "price": 2000, "qty": 1},
                       {"sku": "cap", "category": "hat", "price": 1000, "qty": 1}]}


def bundle(id_, price, *items, **kw):
    return {"id": id_, "type": "bundle_price", "price": price,
            "items": [{"sku": s, "qty": q} for s, q in items], **kw}


def thr(id_, min_spend, amount=None, percent=None, **kw):
    r = {"id": id_, "type": "spend_threshold", "min_spend": min_spend, **kw}
    r.update({"amount": amount} if amount is not None else {"percent": percent})
    return r


def pct(id_, sku, p):
    return {"id": id_, "type": "percent_off", "target": {"sku": sku}, "percent": p}


def check_invariants(r):
    assert r["total"] == r["subtotal"] - r["discount"]
    assert sum(r["line_discounts"]) == r["discount"]
    assert sum(a["saving"] for a in r["applied"]) == r["discount"]


# ---------- bundle price ----------

def test_bundle_sets_fixed_price_and_saving_is_spread_exactly():
    r = price_cart(SHIRT_CAP, [bundle("B", 2500, ("shirt", 1), ("cap", 1))])
    assert r["total"] == 2500 and r["discount"] == 500
    # 500 over prices 2000/1000: floors 333/166, leftover cent to the bigger remainder
    assert r["applied"][0]["unit_savings"] == {"cap#1": 167, "shirt#1": 333}
    check_invariants(r)


def test_bundle_applies_to_every_complete_set():
    cart = {"lines": [{"sku": "shirt", "category": "top", "price": 2000, "qty": 2},
                      {"sku": "cap", "category": "hat", "price": 1000, "qty": 3}]}
    r = price_cart(cart, [bundle("B", 2500, ("shirt", 1), ("cap", 1))])
    assert r["total"] == 2 * 2500 + 1000          # 2 bundles, 1 leftover cap at full price
    check_invariants(r)


def test_bundle_not_beneficial_is_not_applicable():
    r = price_cart(SHIRT_CAP, [bundle("B", 3000, ("shirt", 1), ("cap", 1))])
    assert r["total"] == 3000 and r["applied"] == []
    assert r["rejected"] == [{"rule": "B", "reason": "not_applicable"}]


def test_bundle_missing_item_is_not_applicable():
    r = price_cart(SHIRT_CAP, [bundle("B", 100, ("shirt", 1), ("shoe", 1))])
    assert r["rejected"] == [{"rule": "B", "reason": "not_applicable"}]


def test_bundle_competes_with_percent_rule_best_total_wins():
    # bundle saves 500; 40% off the shirt saves 800 -> percent rule must win (exact search)
    r = price_cart(SHIRT_CAP, [bundle("B", 2500, ("shirt", 1), ("cap", 1)),
                               pct("Y", "shirt", 40)])
    assert r["total"] == 2200 and [a["rule"] for a in r["applied"]] == ["Y"]
    assert r["rejected"] == [{"rule": "B", "reason": "worse_total"}]


def test_bundle_units_cannot_be_reused_by_another_rule():
    # bundle saves 500 (on 3000); a 10% cap rule would overlap a unit -> only one fits
    r = price_cart(SHIRT_CAP, [bundle("B", 2500, ("shirt", 1), ("cap", 1)),
                               pct("C", "cap", 10)])
    assert len(r["applied"]) == 1 and r["total"] == 2500
    check_invariants(r)


# ---------- order-level spend threshold ----------

def test_threshold_applies_when_spend_reached():
    cart = {"lines": [{"sku": "a", "category": "c", "price": 12000, "qty": 1}]}
    r = price_cart(cart, [thr("T", 10000, amount=1000)])
    assert r["total"] == 11000 and r["applied"][0]["level"] == "order"
    check_invariants(r)


def test_threshold_not_met_is_traced():
    cart = {"lines": [{"sku": "a", "category": "c", "price": 9000, "qty": 1}]}
    r = price_cart(cart, [thr("T", 10000, amount=1000)])
    assert r["total"] == 9000
    assert r["rejected"] == [{"rule": "T", "reason": "threshold_not_met"}]


def test_threshold_percent_and_never_exceeds_order_value():
    cart = {"lines": [{"sku": "a", "category": "c", "price": 5000, "qty": 1}]}
    assert price_cart(cart, [thr("T", 1, percent=10)])["total"] == 4500
    assert price_cart(cart, [thr("T", 1, amount=999999)])["total"] == 0


def test_spec_exact_spread_and_partial_return():
    cart = {"lines": [{"sku": s, "category": "c", "price": 1000, "qty": 1} for s in "abc"]}
    r = price_cart(cart, [thr("T", 1, amount=1000)])
    assert r["line_discounts"] == [333, 333, 334]
    assert refund_for_line(r["line_discounts"], 2, 1000) == 666
    check_invariants(r)


def test_threshold_uses_value_after_item_promotions():
    # item promo (10% = 1000) drops the order to 9000 < 10000: they cannot both apply.
    cart = {"lines": [{"sku": "a", "category": "c", "price": 10000, "qty": 1}]}
    small = price_cart(cart, [pct("P", "a", 10), thr("T", 10000, amount=500)])
    assert small["total"] == 9000 and [a["rule"] for a in small["applied"]] == ["P"]
    assert small["rejected"] == [{"rule": "T", "reason": "threshold_not_met"}]
    # a big enough threshold reward beats the item promo -> the search picks T alone
    big = price_cart(cart, [pct("P", "a", 10), thr("T", 10000, amount=1500)])
    assert big["total"] == 8500 and [a["rule"] for a in big["applied"]] == ["T"]
    assert big["rejected"] == [{"rule": "P", "reason": "worse_total"}]


def test_threshold_stacks_with_item_promo_and_spreads_on_post_promo_value():
    cart = {"lines": [{"sku": "a", "category": "c", "price": 10000, "qty": 1},
                      {"sku": "b", "category": "c", "price": 10000, "qty": 1}]}
    r = price_cart(cart, [pct("P", "a", 50), thr("T", 10000, amount=1500)])
    assert r["total"] == 20000 - 5000 - 1500
    # order discount 1500 spread over post-promo line values 5000 / 10000 -> 500 / 1000
    assert r["applied"][-1]["line_shares"] == [500, 1000]
    assert r["line_discounts"] == [5000 + 500, 1000]
    check_invariants(r)


def test_best_order_rule_wins_and_tie_is_deterministic():
    cart = {"lines": [{"sku": "a", "category": "c", "price": 20000, "qty": 1}]}
    rules = [thr("T2", 10000, amount=1000), thr("T1", 10000, amount=1000),
             thr("T3", 10000, amount=500)]
    first = price_cart(cart, rules)
    assert first["applied"][0]["rule"] == "T1" and first["total"] == 19000
    assert all(price_cart(cart, rules[::-1]) == first for _ in range(100))


def test_exclusive_group_applies_to_order_rules():
    cart = {"lines": [{"sku": "a", "category": "c", "price": 20000, "qty": 1}]}
    r = price_cart(cart, [thr("T1", 1, amount=1000, exclusive_group="g"),
                          thr("T2", 1, amount=2000, exclusive_group="g")])
    assert [a["rule"] for a in r["applied"]] == ["T2"]
    assert r["rejected"] == [{"rule": "T1", "reason": "exclusive_with T2"}]


def test_exclusive_group_across_item_and_order_rules():
    cart = {"lines": [{"sku": "a", "category": "c", "price": 20000, "qty": 1}]}
    p = pct("P", "a", 10); p["exclusive_group"] = "g"
    t = thr("T", 1, amount=500, exclusive_group="g")
    r = price_cart(cart, [p, t])
    assert [a["rule"] for a in r["applied"]] == ["P"]      # 2000 > 500, and they cannot stack
    assert r["rejected"] == [{"rule": "T", "reason": "exclusive_with P"}]


# ---------- randomised invariant (stand-in for property-based test) ----------

def test_random_carts_line_discounts_always_sum_to_discount():
    rnd = random.Random(7)
    skus = ["a", "b", "c", "d"]
    for _ in range(300):
        cart = {"lines": [{"sku": s, "category": "x" if s in "ab" else "y",
                           "price": rnd.randint(1, 5000), "qty": rnd.randint(1, 3)}
                          for s in rnd.sample(skus, rnd.randint(1, 4))]}
        rules = [pct("P", "a", rnd.randint(1, 60)), pct("Q", "b", rnd.randint(1, 60)),
                 bundle("B", rnd.randint(1, 8000), ("a", 1), ("c", 1)),
                 thr("T", rnd.randint(1, 8000), amount=rnd.randint(1, 2000)),
                 thr("U", rnd.randint(1, 8000), percent=rnd.randint(1, 30))]
        r = price_cart(cart, rules)
        check_invariants(r)
        assert 0 <= r["total"] <= r["subtotal"]
        assert all(d >= 0 for d in r["line_discounts"])
        assert price_cart(cart, rules[::-1]) == r              # input order never matters
