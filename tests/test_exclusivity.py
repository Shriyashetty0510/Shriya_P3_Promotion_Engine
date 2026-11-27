from engine import price_cart

CART = {"lines": [{"sku": "a", "category": "c", "price": 1000, "qty": 1},
                  {"sku": "b", "category": "d", "price": 1000, "qty": 1}]}


def pct(id_, sku, p, group=None, priority=0):
    r = {"id": id_, "type": "percent_off", "target": {"sku": sku},
         "percent": p, "priority": priority}
    if group:
        r["exclusive_group"] = group
    return r


def test_same_group_only_one_applies_lower_total_wins():
    # spec: P (10%) and Q (15%) in one group, both match -> Q wins, P traced
    r = price_cart(CART, [pct("P", "a", 10, "g"), pct("Q", "a", 15, "g")])
    assert [a["rule"] for a in r["applied"]] == ["Q"]
    assert r["rejected"] == [{"rule": "P", "reason": "exclusive_with Q"}]
    assert r["total"] == 2000 - 150


def test_same_group_even_on_different_units_cannot_stack():
    r = price_cart(CART, [pct("P", "a", 10, "g"), pct("Q", "b", 20, "g")])
    assert [a["rule"] for a in r["applied"]] == ["Q"]
    assert r["total"] == 1800


def test_different_groups_and_no_group_stack_on_different_units():
    r = price_cart(CART, [pct("P", "a", 10, "g1"), pct("Q", "b", 20, "g2"),
                          pct("R", "a", 5)])
    assert r["total"] == 2000 - 100 - 200      # R can't share unit a with P
    assert {a["rule"] for a in r["applied"]} == {"P", "Q"}


def test_exclusivity_can_change_which_combo_is_best():
    # without groups P+Q would both fire; the group forces the better single rule
    free = price_cart(CART, [pct("P", "a", 10), pct("Q", "b", 20)])
    grouped = price_cart(CART, [pct("P", "a", 10, "g"), pct("Q", "b", 20, "g")])
    assert free["total"] == 1700 and grouped["total"] == 1800


def test_group_tie_is_deterministic_priority_then_id():
    rules = [pct("Q", "a", 10, "g"), pct("P", "a", 10, "g")]
    first = price_cart(CART, rules)
    assert first["applied"][0]["rule"] == "P"
    assert all(price_cart(CART, list(reversed(rules))) == first for _ in range(200))
    hi = price_cart(CART, [pct("Q", "a", 10, "g", priority=5), pct("P", "a", 10, "g")])
    assert hi["applied"][0]["rule"] == "Q"


def test_non_matching_group_member_is_not_applicable_not_exclusive():
    r = price_cart(CART, [pct("P", "a", 10, "g"), pct("Z", "zzz", 50, "g")])
    assert r["rejected"] == [{"rule": "Z", "reason": "not_applicable"}]
