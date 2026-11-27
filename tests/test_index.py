import random
from engine import price_cart, RuleIndex, compile_rules

SKUS = ["a", "b", "c", "d", "e", "f"]
CATS = ["x", "y"]


def _rule(rnd, i):
    t = rnd.choice(["percent_off", "fixed_off", "buy_x_get_y", "bundle_price", "spend_threshold"])
    r = {"id": f"R{i:03d}", "type": t, "priority": rnd.randint(0, 2)}
    if rnd.random() < .3:
        r["exclusive_group"] = rnd.choice("gh")
    if t == "percent_off":
        r.update(target=rnd.choice([{"sku": rnd.choice(SKUS)}, {"category": rnd.choice(CATS + ["z"])}]),
                 percent=rnd.randint(5, 60))
    elif t == "fixed_off":
        r.update(target={"sku": rnd.choice(SKUS)}, amount=rnd.randint(50, 500))
    elif t == "buy_x_get_y":
        r.update(buy={"sku": rnd.choice(SKUS), "qty": rnd.randint(1, 2)},
                 get={"sku": rnd.choice(SKUS), "qty": 1})
    elif t == "bundle_price":
        r.update(price=rnd.randint(500, 2500),
                 items=[{"sku": s, "qty": rnd.randint(1, 2)} for s in rnd.sample(SKUS, 2)])
    else:
        r.update(min_spend=rnd.randint(500, 6000))
        r.update(percent=rnd.randint(1, 20)) if rnd.random() < .5 else r.update(amount=rnd.randint(50, 800))
    return r


def _cart(rnd):
    return {"lines": [{"sku": s, "category": rnd.choice(CATS), "price": rnd.randint(100, 3000),
                       "qty": rnd.randint(1, 3)} for s in rnd.sample(SKUS, rnd.randint(1, 4))]}


def test_pruning_never_changes_the_answer():
    # reference = same engine with the index switched off (every rule evaluated)
    rnd = random.Random(11)
    for _ in range(600):
        rules = [_rule(rnd, i) for i in range(rnd.randint(0, 7))]
        cart = _cart(rnd)
        pruned = price_cart(cart, RuleIndex(rules, 5))
        full = price_cart(cart, RuleIndex(rules, 5, prune=False))
        assert pruned == full


def test_plain_list_and_compiled_index_agree():
    rnd = random.Random(12)
    for _ in range(200):
        rules = [_rule(rnd, i) for i in range(rnd.randint(0, 6))]
        cart = _cart(rnd)
        assert price_cart(cart, rules, 3) == price_cart(cart, compile_rules(rules, 3))


def test_index_version_is_used_and_can_be_overridden():
    cart = {"lines": [{"sku": "a", "category": "x", "price": 1000, "qty": 1}]}
    idx = compile_rules([], version=12)
    assert price_cart(cart, idx)["version"] == 12
    assert price_cart(cart, idx, version=13)["version"] == 13
    assert price_cart(cart, [])["version"] == 1


def test_select_only_returns_relevant_rules():
    rules = [{"id": f"P{i}", "type": "percent_off", "target": {"sku": f"s{i}"}, "percent": 10}
             for i in range(500)]
    rules.append({"id": "T", "type": "spend_threshold", "min_spend": 100000, "amount": 500})
    idx = RuleIndex(rules)
    cart = {"lines": [{"sku": "s7", "category": "x", "price": 1000, "qty": 1},
                      {"sku": "s9", "category": "x", "price": 1000, "qty": 1}]}
    item, order, relevant = idx.select(cart)
    assert [r["id"] for r in item] == ["P7", "P9"]
    assert order == []                      # min_spend 1000.00 > subtotal 20.00


def test_quantity_prefilter_buy_x_get_y_and_bundle():
    idx = RuleIndex([
        {"id": "B", "type": "buy_x_get_y", "buy": {"sku": "s", "qty": 2}, "get": {"sku": "s", "qty": 1}},
        {"id": "N", "type": "bundle_price", "price": 100,
         "items": [{"sku": "s", "qty": 1}, {"sku": "t", "qty": 1}]}])
    two = {"lines": [{"sku": "s", "category": "c", "price": 500, "qty": 2}]}
    three = {"lines": [{"sku": "s", "category": "c", "price": 500, "qty": 3},
                       {"sku": "t", "category": "c", "price": 500, "qty": 1}]}
    assert [r["id"] for r in idx.select(two)[0]] == []      # needs 3 units; bundle needs t
    assert [r["id"] for r in idx.select(three)[0]] == ["B", "N"]


def test_selection_keeps_priority_then_id_order():
    rules = [{"id": f"R{i}", "type": "percent_off", "target": {"sku": "a"}, "percent": 10,
              "priority": p} for i, p in [(3, 0), (1, 0), (2, 5)]]
    cart = {"lines": [{"sku": "a", "category": "x", "price": 1000, "qty": 1}]}
    assert [r["id"] for r in RuleIndex(rules).select(cart)[0]] == ["R2", "R1", "R3"]


def test_trace_reasons_for_ruled_out_rules_and_trace_irrelevant_flag():
    rules = [{"id": "Z", "type": "percent_off", "target": {"category": "shoes"}, "percent": 50},
             {"id": "T", "type": "spend_threshold", "min_spend": 999999, "amount": 100},
             {"id": "A", "type": "percent_off", "target": {"sku": "a"}, "percent": 10}]
    cart = {"lines": [{"sku": "a", "category": "x", "price": 1000, "qty": 1}]}
    r = price_cart(cart, RuleIndex(rules))
    assert {x["rule"]: x["reason"] for x in r["rejected"]} == {"T": "threshold_not_met",
                                                               "Z": "not_applicable"}
    short = price_cart(cart, RuleIndex(rules), trace_irrelevant=False)
    assert short["rejected"] == [] and short["total"] == r["total"] == 900


def test_bad_rules_fail_at_compile_time():
    for bad in ([{"id": "1", "type": "nope"}],
                [{"id": "1", "type": "percent_off", "target": {"sku": "a"}, "percent": 1},
                 {"id": "1", "type": "percent_off", "target": {"sku": "b"}, "percent": 1}],
                [{"id": "1", "type": "bundle_price", "price": -1, "items": [{"sku": "a", "qty": 1}]}]):
        try:
            RuleIndex(bad)
        except ValueError:
            continue
        raise AssertionError("expected ValueError")


def test_same_cart_1000_times_is_identical_with_index():
    rnd = random.Random(3)
    rules = [_rule(rnd, i) for i in range(6)]
    idx = RuleIndex(rules, 2)
    cart = _cart(rnd)
    first = price_cart(cart, idx)
    assert all(price_cart(cart, idx) == first for _ in range(1000))
