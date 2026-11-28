"""The pattern-work budget is spent best-first, and a rule list priced twice gives the same answer."""
import json

import engine.pricing as pricing
from engine import RuleIndex, price_cart
from engine.candidates import build_classes, rule_bound, selector_index
from engine.rules import normalize_cart


def cart(*lines):
    return {"lines": [dict(zip(("sku", "category", "price", "qty"), line)) for line in lines]}


def _cheap_then_valuable():
    # Many cheap items (a big, low-value enumeration) and two expensive ones. The low-value
    # bundle is listed with the HIGHER priority, so rule order alone would feed it first.
    lines = [(f"c{i}", "cheap", 100, 1) for i in range(12)] + [("g1", "gold", 5000, 1), ("g2", "gold", 5000, 1)]
    rules = [
        {"id": "A_cheap", "type": "bundle_price", "priority": 10,
         "items": [{"category": "cheap", "qty": 3}], "price": 200},
        {"id": "B_gold", "type": "bundle_price", "priority": 1,
         "items": [{"category": "gold", "qty": 2}], "price": 6000},
    ]
    return cart(*lines), rules


def test_rule_bound_ranks_the_valuable_bundle_above_the_cheap_one():
    cart_, rules = _cheap_then_valuable()
    classes = build_classes(normalize_cart(cart_))
    by_selector = selector_index(classes)
    bounds = {r["id"]: rule_bound(r, by_selector) for r in RuleIndex(rules).rules}
    assert bounds["B_gold"] == 4000 and bounds["A_cheap"] == 100


def test_a_tiny_budget_still_reaches_the_valuable_rule(monkeypatch):
    cart_, rules = _cheap_then_valuable()
    monkeypatch.setattr(pricing, "PATTERN_WORK", 5)
    quote = price_cart(cart_, RuleIndex(rules), {})
    assert any(a["rule"] == "B_gold" for a in quote["applied"])      # 4000 saved
    monkeypatch.setattr(pricing, "RANK_BY_BOUND", False)             # the old order starves it
    starved = price_cart(cart_, RuleIndex(rules), {})
    assert quote["total"] < starved["total"]


def test_bound_is_zero_when_the_cart_cannot_fill_the_rule():
    rules = [{"id": "G", "type": "bundle_price", "items": [{"category": "gold", "qty": 3}], "price": 100}]
    classes = build_classes(normalize_cart(cart(("g1", "gold", 5000, 2))))
    assert rule_bound(RuleIndex(rules).rules[0], selector_index(classes)) == 0


def test_dense_pricing_is_deterministic_and_exact_sum():
    from harness.bench_dense import restricted
    rules, carts = restricted(6, 3)
    index = RuleIndex(rules)
    for c in carts:
        first = json.dumps(price_cart(c, index, {}), sort_keys=True, default=str)
        assert all(json.dumps(price_cart(c, index, {}), sort_keys=True, default=str) == first for _ in range(5))
        q = price_cart(c, index, {})
        assert sum(q["line_discounts"]) == q["subtotal"] - q["total"]


def test_stacked_total_matches_the_list_version():
    import random
    from engine.candidates import _stacked_total, stack_discounts
    rnd = random.Random(7)
    for _ in range(2000):
        overlays = [{"type": "percent_off", "percent": rnd.randint(1, 60)} if rnd.random() < .5
                    else {"type": "fixed_off", "amount": rnd.randint(1, 900)} for _ in range(rnd.randint(0, 4))]
        price = rnd.randint(1, 3000)
        base = rnd.randint(0, price)
        assert _stacked_total(price, base, overlays) == sum(stack_discounts(price, base, overlays))


def test_size_cutoff_never_bites_on_normal_carts(monkeypatch):
    """The exact search is skipped only for components over EXACT_MAX_PATTERNS. On the normal
    500-rule workload no component gets near it, so raising it changes no result."""
    import engine.search as search
    from harness import datagen
    items = datagen.menu()
    index = RuleIndex(datagen.rules(items=items))
    carts = datagen.carts(count=60, items=items)
    default = [price_cart(c, index, {}) for c in carts]
    monkeypatch.setattr(search, "EXACT_MAX_PATTERNS", 10 ** 9)
    unlimited = [price_cart(c, index, {}) for c in carts]
    assert default == unlimited and all(q["optimal"] for q in default)


def test_huge_components_skip_to_the_flagged_fallback():
    from harness.bench_dense import restricted
    rules, carts = restricted(3, 4)
    index = RuleIndex(rules)
    for c in carts:
        q = price_cart(c, index, {})
        assert q["optimal"] is False and q["total"] <= q["subtotal"]
        assert sum(q["line_discounts"]) == q["subtotal"] - q["total"]


def test_normal_carts_of_the_load_workload_are_priced_to_proven_optimum():
    """Regression: with a flat 5,000-move budget 4 of 4,000 generated carts came back optimal=False and 3 of
    them were overcharged. The budget now follows the cart's largest component (engine.search.Budget)."""
    from harness import datagen
    index = RuleIndex(datagen.rules())
    carts = datagen.carts(seed=11, count=4000)
    for i in (536, 1378, 1510, 3208):          # the carts that used to fail
        assert price_cart(carts[i], index, {})["optimal"], i


def test_work_per_cart_is_capped_so_the_tail_stays_inside_the_latency_target(monkeypatch):
    """p99 regression: with a 40,000-unit budget a dense 20-category cart ran 100+ ms (p99 ~ 97 ms). The cap is
    counted in work units (deterministic, so replays match); NORMAL_BUDGET is sized so the worst cart stays
    near 40 ms. Assert the cap itself rather than milliseconds, which depend on the machine."""
    import engine.search as search
    from harness.bench_dense import restricted
    spent = [0]
    real = search.Budget.spend

    def counting(self, work):
        spent[0] += work
        return real(self, work)

    monkeypatch.setattr(search.Budget, "spend", counting)
    rules, carts = restricted(20, 40)
    index = RuleIndex(rules)
    worst = 0
    for c in carts:
        spent[0] = 0
        price_cart(c, index, {})
        worst = max(worst, spent[0])
    # main budget + the overshoot of the last state + every thinned re-solve together (FALLBACK_POOL)
    assert worst <= search.NORMAL_BUDGET + search.FALLBACK_POOL + 200, worst


def test_fallbacks_share_one_pool_per_cart():
    from engine.search import FALLBACK_BUDGET, FALLBACK_POOL, Budget
    assert FALLBACK_POOL >= FALLBACK_BUDGET
    b = Budget()
    assert b.fallback_left == FALLBACK_POOL
