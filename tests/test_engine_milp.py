"""The integer-program path (engine/milp.py) for dense components.

Every component is forced through it here (NORMAL_MAX_COMPONENT = 0) and priced against the same
independent brute force as the DP tests; then a dense generated cart is checked end to end.
"""
import random

import pytest

from engine import RuleIndex, milp, price_cart, search
from harness.bench_dense import restricted
from tests.oracle import best_saving
from tests.test_engine_oracle import random_cart, random_rule

needs_scipy = pytest.mark.skipif(not milp.available(), reason="scipy is not installed")


def force_milp(monkeypatch, capped=False):
    monkeypatch.setattr(search, "NORMAL_MAX_COMPONENT", 0)
    monkeypatch.setattr(search, "CAPPED_MILP", capped)


@needs_scipy
@pytest.mark.parametrize("seed", range(6))
def test_milp_matches_brute_force(seed, monkeypatch):
    force_milp(monkeypatch)
    rnd = random.Random(seed)
    for _ in range(200):
        rules = [random_rule(rnd, i) for i in range(rnd.randint(0, 5))]
        cart = random_cart(rnd, max_units=5)
        result = price_cart(cart, rules)
        assert result["optimal"]
        assert result["discount"] == best_saving(cart, rules), (cart, rules, result)
        assert sum(result["line_discounts"]) == result["discount"] == result["subtotal"] - result["total"]


@needs_scipy
@pytest.mark.parametrize("seed", range(3))
def test_milp_with_binding_thresholds_matches_brute_force(seed, monkeypatch):
    force_milp(monkeypatch, capped=True)
    rnd = random.Random(1000 + seed)
    for _ in range(150):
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


@needs_scipy
def test_dense_carts_are_proven_optimal_never_worse_and_deterministic(monkeypatch):
    rules, carts = restricted(10, 4)
    index = RuleIndex(rules)
    exact = [price_cart(cart, index, {}) for cart in carts]
    assert all(q["optimal"] for q in exact)
    assert exact == [price_cart(cart, index, {}) for cart in carts]            # same cart, same result and trace
    for q in exact:
        assert sum(q["line_discounts"]) == q["discount"] == q["subtotal"] - q["total"]
    monkeypatch.setattr(milp, "ENABLED", False)
    bounded = [price_cart(cart, index, {}) for cart in carts]
    assert not any(q["optimal"] for q in bounded)                               # the old bounded search, as documented
    assert all(e["total"] <= b["total"] for e, b in zip(exact, bounded))
    assert sum(e["total"] for e in exact) < sum(b["total"] for b in bounded)    # and it really is cheaper for the customer


@needs_scipy
def test_milp_prune_keeps_the_optimum():
    """Dominance pruning only removes patterns that can never be needed."""
    rules, carts = restricted(10, 3)
    index = RuleIndex(rules)
    from engine import candidates as C
    from engine.rules import normalize_cart
    for cart in carts:
        lines = normalize_cart(cart)
        classes = C.build_classes(lines)
        by = C.selector_index(classes)
        stacking = C.Stacking(classes, [])
        patterns = []
        for pos in index.select(lines):
            rule = index.rules[pos]
            if rule["stackable"] or rule["type"] in ("spend_threshold", "nth_visit", "once_per_30_days"):
                continue
            patterns += C.rule_patterns(rule, pos, classes, by, stacking, 800, None)[0]
        s = search.Search(classes, patterns)
        kept = milp._prune(sorted(patterns, key=s.rank.get), s.rank, s.group_of)
        assert len(kept) < len(patterns)
        full, _ = milp.solve(s.room, patterns, s.rank, s.group_of)
        small, _ = milp.solve(s.room, kept, s.rank, s.group_of)
        assert sum(p.gain * n for p, n in full.items()) == sum(p.gain * n for p, n in small.items())
