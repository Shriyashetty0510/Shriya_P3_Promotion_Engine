"""Each rule type, the stacking policy, validation, and the search safety net."""
import pytest

from engine import CartError, RuleError, RuleIndex, price_cart
from engine.rules import normalize_rule


def cart(*lines):
    return {"lines": [dict(zip(("sku", "category", "price", "qty"), line)) for line in lines]}


def applied(quote):
    return {a["rule"]: a["saving"] for a in quote["applied"]}


# ---------- item discounts ----------

def test_percent_rounds_down_per_unit():
    quote = price_cart(cart(("a", None, 999, 3)), [{"id": "P", "type": "percent_off", "target": {"sku": "a"}, "percent": 33}])
    assert quote["total"] == 3 * (999 - 999 * 33 // 100)


def test_fixed_off_never_exceeds_the_price():
    quote = price_cart(cart(("a", None, 300, 1)), [{"id": "F", "type": "fixed_off", "target": {"sku": "a"}, "amount": 500}])
    assert quote["total"] == 0 and quote["line_discounts"] == [300]


def test_category_target():
    quote = price_cart(cart(("tea", "drink", 300, 2), ("cake", "food", 500, 1)),
                       [{"id": "D", "type": "percent_off", "target": {"category": "drink"}, "percent": 50}])
    assert quote["total"] == 300 + 500


# ---------- buy X get Y ----------

def test_buy_two_get_one_cheapest_free_groups_for_the_lowest_total():
    pizzas = cart(*[("p" + str(price), "pizza", price, 1) for price in (1500, 1400, 1300, 1000, 900, 800)])
    rule = {"id": "G", "type": "buy_x_get_y", "buy": {"category": "pizza", "qty": 2}, "get": {"category": "pizza", "qty": 1}}
    # (1500,1400,1300) frees 1300 and (1000,900,800) frees 800: 2,100 off. Cheapest-free in each group.
    assert price_cart(pizzas, [rule])["total"] == 6900 - 2100


def test_buy_burger_get_drink_half_price():
    rule = {"id": "G", "type": "buy_x_get_y", "buy": {"sku": "burger"}, "get": {"category": "drink"}, "get_percent": 50}
    quote = price_cart(cart(("burger", "main", 900, 1), ("cola", "drink", 300, 2)), [rule])
    assert quote["total"] == 900 + 300 + 150          # one burger, so only one drink at half price


def test_bogo_needs_the_whole_group():
    rule = {"id": "G", "type": "buy_x_get_y", "buy": {"sku": "a", "qty": 2}, "get": {"sku": "a", "qty": 1}}
    assert price_cart(cart(("a", None, 100, 2)), [rule])["total"] == 200
    assert price_cart(cart(("a", None, 100, 7)), [rule])["total"] == 500    # two groups of three


# ---------- bundles ----------

def test_meal_deal_with_category_slots_picks_the_best_items():
    rules = [{"id": "MEAL", "type": "bundle_price", "price": 1200,
              "items": [{"category": "main"}, {"category": "side"}, {"category": "drink"}]},
             {"id": "BURGER20", "type": "percent_off", "target": {"sku": "burger"}, "percent": 20}]
    quote = price_cart(cart(("burger", "main", 900, 1), ("wrap", "main", 700, 1),
                            ("fries", "side", 400, 1), ("cola", "drink", 300, 1)), rules)
    # burger+fries+cola in the deal saves 400; wrap in the deal (200) + 20% off the burger (180) is worse.
    assert quote["total"] == 1900 and applied(quote) == {"MEAL": 400}
    assert sum(quote["applied"][0]["unit_savings"].values()) == 400


def test_bundle_repeats_and_spreads_exactly():
    rule = {"id": "B", "type": "bundle_price", "price": 1000, "items": [{"sku": "a", "qty": 3}]}
    quote = price_cart(cart(("a", None, 401, 7)), [rule])
    assert quote["total"] == 2 * 1000 + 401
    # Each bundle saves 3*401 - 1000 = 203, spread over three equal units as 67, 68, 68.
    assert sorted(quote["applied"][0]["unit_savings"].values()) == [67, 67, 68, 68, 68, 68]


def test_bundle_that_saves_nothing_is_not_applicable():
    rule = {"id": "B", "type": "bundle_price", "price": 300, "items": [{"sku": "a"}, {"sku": "b"}]}
    quote = price_cart(cart(("a", None, 100, 1), ("b", None, 200, 1)), [rule])
    assert quote["total"] == 300 and quote["rejected"] == [{"rule": "B", "reason": "not_applicable"}]


# ---------- order level ----------

def test_threshold_boundary_and_post_item_value():
    t = {"id": "T", "type": "spend_threshold", "min_spend": 1000, "amount": 200}
    f = {"id": "F", "type": "fixed_off", "target": {"sku": "a"}, "amount": 100}
    assert price_cart(cart(("a", None, 999, 1)), [t])["total"] == 999
    assert price_cart(cart(("a", None, 1000, 1)), [t])["total"] == 800
    # The threshold is checked after item promotions: 1050 - 100 = 950 < 1000, so the
    # engine keeps the bigger order discount and drops the item one.
    quote = price_cart(cart(("a", None, 1050, 1)), [t, f])
    assert quote["total"] == 850 and applied(quote) == {"T": 200}
    assert {"rule": "F", "reason": "worse_total"} in quote["rejected"]


def test_partial_item_promotion_keeps_the_threshold():
    rules = [{"id": "P", "type": "percent_off", "target": {"sku": "a"}, "percent": 20},
             {"id": "T", "type": "spend_threshold", "min_spend": 2700, "amount": 1000}]
    quote = price_cart(cart(("a", None, 1000, 3)), rules)
    assert quote["total"] == 1800 and applied(quote) == {"P": 200, "T": 1000}


def test_only_one_order_level_promotion():
    rules = [{"id": "T1", "type": "spend_threshold", "min_spend": 0, "amount": 100},
             {"id": "T2", "type": "spend_threshold", "min_spend": 0, "percent": 15}]
    quote = price_cart(cart(("a", None, 1000, 1)), rules)
    assert quote["total"] == 850 and applied(quote) == {"T2": 150}


def test_order_rule_shares_an_exclusive_group_with_item_rules():
    rules = [{"id": "A", "type": "fixed_off", "target": {"sku": "a"}, "amount": 100, "exclusive_group": "g"},
             {"id": "T", "type": "spend_threshold", "min_spend": 1, "amount": 200, "exclusive_group": "g"}]
    quote = price_cart(cart(("a", None, 1000, 1)), rules)
    assert quote["total"] == 800 and quote["rejected"] == [{"rule": "A", "reason": "exclusive_with T"}]


def test_order_discount_spreads_over_post_promotion_line_values():
    rules = [{"id": "P", "type": "percent_off", "target": {"sku": "a"}, "percent": 50},
             {"id": "T", "type": "spend_threshold", "min_spend": 0, "amount": 1500}]
    quote = price_cart(cart(("a", None, 10000, 1), ("b", None, 10000, 1)), rules)
    assert quote["applied"][-1]["line_shares"] == [500, 1000]
    assert quote["line_discounts"] == [5500, 1000]


# ---------- stacking policy ----------

def test_stackable_rule_compounds_on_top_of_the_base_promotion():
    rules = [{"id": "A", "type": "fixed_off", "target": {"sku": "a"}, "amount": 100},
             {"id": "M", "type": "percent_off", "target": {"sku": "a"}, "percent": 10, "stackable": True}]
    quote = price_cart(cart(("a", None, 1000, 1)), rules)
    assert applied(quote) == {"A": 100, "M": 90} and quote["total"] == 810


def test_stackable_member_discount_on_top_of_bogo():
    rules = [{"id": "G", "type": "buy_x_get_y", "buy": {"sku": "coffee"}, "get": {"sku": "coffee"}},
             {"id": "M", "type": "percent_off", "target": {"category": "drink"}, "percent": 10, "stackable": True}]
    quote = price_cart(cart(("coffee", "drink", 400, 2), ("muffin", "food", 300, 1)), rules)
    assert quote["total"] == 1100 - 400 - 40 and applied(quote) == {"G": 400, "M": 40}


@pytest.mark.parametrize("bad", [
    {"id": "S", "type": "bundle_price", "price": 1, "items": [{"sku": "a"}], "stackable": True},
    {"id": "S", "type": "percent_off", "target": {"sku": "a"}, "percent": 5, "stackable": True, "exclusive_group": "g"},
])
def test_stackable_restrictions(bad):
    with pytest.raises(RuleError):
        normalize_rule(bad)


# ---------- customer conditions without a customer ----------

def test_conditioned_rules_are_blocked_without_an_eligibility_decision():
    rule = {"id": "WELCOME", "type": "once_per_30_days", "amount": 300}
    quote = price_cart(cart(("a", None, 1000, 1)), [rule])
    assert quote["total"] == 1000
    assert quote["rejected"][0]["reason"].startswith("customer_not_eligible")
    assert price_cart(cart(("a", None, 1000, 1)), [rule], blocked={})["total"] == 700


# ---------- validation ----------

@pytest.mark.parametrize("rules", [
    [{"id": "1", "type": "nope"}],
    [{"id": "1", "type": "percent_off", "target": {"sku": "a"}, "percent": 101}],
    [{"id": "1", "type": "percent_off", "target": {"sku": "a"}, "percent": True}],
    [{"id": "1", "type": "fixed_off", "target": {"sku": "a", "category": "b"}, "amount": 1}],
    [{"id": "1", "type": "spend_threshold", "min_spend": 1, "amount": 1, "percent": 1}],
    [{"id": "1", "type": "nth_visit", "nth": 0, "amount": 1}],
    [{"id": "1", "type": "fixed_off", "target": {"sku": "a"}, "amount": 1}] * 2,
])
def test_invalid_rules_are_rejected_at_publish(rules):
    with pytest.raises(RuleError):
        RuleIndex(rules)


@pytest.mark.parametrize("bad", [
    {}, {"lines": [{"sku": "a", "price": 10.5, "qty": 1}]}, {"lines": [{"sku": "a", "price": 100, "qty": 0}]},
    {"lines": [{"sku": "", "price": 100}]}, {"lines": [{"sku": "a", "price": -1}]},
])
def test_invalid_carts_are_rejected(bad):
    with pytest.raises(CartError):
        price_cart(bad, [])


def test_empty_cart_and_free_items():
    assert price_cart({"lines": []}, [])["total"] == 0
    quote = price_cart(cart(("water", None, 0, 2)), [{"id": "P", "type": "percent_off", "target": {"sku": "water"}, "percent": 50}])
    assert quote["total"] == 0 and quote["applied"] == []


# ---------- trace size and the safety net ----------

def test_rules_that_match_nothing_are_counted_not_listed():
    rules = [{"id": f"P{i}", "type": "percent_off", "target": {"sku": f"s{i}"}, "percent": 10} for i in range(500)]
    quote = price_cart(cart(("s7", None, 1000, 1)), rules)
    assert applied(quote) == {"P7": 100} and quote["rejected"] == [] and quote["not_applicable_count"] == 499
    assert len(price_cart(cart(("s7", None, 1000, 1)), rules, full_trace=True)["rejected"]) == 499


def test_budget_exhaustion_is_flagged_and_still_a_valid_price(monkeypatch):
    from engine import milp
    monkeypatch.setattr(milp, "ENABLED", False)      # this test is about the bounded fallback itself (see test_engine_milp.py)
    rules = [{"id": "MEAL", "type": "bundle_price", "price": 500,
              "items": [{"category": "main"}, {"category": "side"}]},
             {"id": "M10", "type": "percent_off", "target": {"category": "main"}, "percent": 10},
             {"id": "T", "type": "spend_threshold", "min_spend": 4000, "amount": 300}]
    lines = [(f"m{i}", "main", 400 + 7 * i, 1) for i in range(6)] + [(f"s{i}", "side", 300 + 5 * i, 1) for i in range(6)]
    exact = price_cart(cart(*lines), rules)
    starved = price_cart(cart(*lines), rules, budget=20)
    assert exact["optimal"] and not starved["optimal"]
    assert starved["discount"] <= exact["discount"]
    assert sum(starved["line_discounts"]) == starved["discount"] == starved["subtotal"] - starved["total"]
    assert starved == price_cart(cart(*lines), rules, budget=20)        # the fallback is deterministic too


def test_pattern_generation_is_capped_and_reported():
    from engine.candidates import build_classes, rule_patterns, selector_index
    from engine.candidates import Stacking
    from engine.rules import normalize_cart, normalize_rule

    lines = [{"sku": f"s{i}", "category": "x", "price": 100 + i, "qty": 1} for i in range(12)]
    rule = normalize_rule({"id": "B", "type": "buy_x_get_y", "buy": {"category": "x", "qty": 2},
                           "get": {"category": "x", "qty": 1}})
    classes = build_classes(normalize_cart({"lines": lines}))
    by_selector = selector_index(classes)
    stacking = Stacking(classes, [])
    everything, complete, built = rule_patterns(rule, 0, classes, by_selector, stacking, 10_000)
    capped, capped_complete, capped_built = rule_patterns(rule, 0, classes, by_selector, stacking, 50)
    assert complete and not capped_complete
    assert len(capped) < len(everything) and capped_built < built


def test_dense_rule_set_stays_valid_deterministic_and_exact_sum():
    from harness.bench_dense import restricted

    rules, carts = restricted(3, 3)
    index = RuleIndex(rules)
    for dense_cart in carts:
        first = price_cart(dense_cart, index, {})
        assert first == price_cart(dense_cart, index, {})
        assert sum(first["line_discounts"]) == first["discount"]
        assert first["total"] == first["subtotal"] - first["discount"] and first["total"] >= 0
        assert first["optimal"] is False


def test_greedy_ordering_key_matches_exact_fractions():
    from fractions import Fraction
    from engine.search import EQUAL_SHARES

    pairs = [(g, u) for g in (1, 7, 100, 999, 12345) for u in (1, 2, 3, 7, 11, 20, 59, 60)]
    by_key = sorted(pairs, key=lambda p: -(p[0] * EQUAL_SHARES // p[1]))
    by_fraction = sorted(pairs, key=lambda p: -Fraction(*p))
    assert [Fraction(*p) for p in by_key] == [Fraction(*p) for p in by_fraction]


def test_bogo_on_equal_priced_items_puts_the_free_unit_where_a_stackable_rule_would_not_eat_it():
    """Buy 1 get 1 half price over equal-priced items of different SKUs, plus a big stackable on one of them:
    the discounted unit must be chosen by total saving, not by class order (best total 655, not 1000)."""
    cart = {"lines": [{"sku": "a", "category": "c", "price": 1000, "qty": 1},
                      {"sku": "d", "category": "c", "price": 1000, "qty": 1}]}
    rules = [{"id": "B", "type": "buy_x_get_y", "buy": {"category": "c", "qty": 1}, "get": {"category": "c", "qty": 1},
              "get_percent": 50},
             {"id": "S", "type": "fixed_off", "target": {"sku": "a"}, "amount": 845, "stackable": True}]
    quote = price_cart(cart, rules)
    assert quote["total"] == 655 and quote["optimal"]
