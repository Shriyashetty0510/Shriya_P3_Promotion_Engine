"""Property-based tests (Hypothesis): the exact-sum spread and pricing invariants."""
from hypothesis import given, settings
from hypothesis import strategies as st

from engine import price_cart, refund_amount, spread_discount


@st.composite
def amounts_and_discount(draw):
    amounts = draw(st.lists(st.integers(min_value=0, max_value=10**7), min_size=1, max_size=30))
    return amounts, draw(st.integers(min_value=0, max_value=sum(amounts)))


@settings(max_examples=1000, deadline=None)
@given(amounts_and_discount())
def test_spread_is_exact_bounded_fair_and_deterministic(case):
    amounts, discount = case
    shares = spread_discount(discount, amounts)
    total = sum(amounts)
    assert sum(shares) == discount                                  # not a cent lost or created
    assert all(0 <= s <= a for s, a in zip(shares, amounts))         # never more than the line
    assert shares == spread_discount(discount, amounts)               # deterministic
    if total:                                                        # within one unit of exact proportion
        assert all(abs(s * total - discount * a) < total for s, a in zip(shares, amounts))


@settings(max_examples=300, deadline=None)
@given(st.integers(min_value=0, max_value=10**6), st.integers(min_value=1, max_value=20), st.data())
def test_partial_returns_always_add_up_to_the_line_net(line_net, qty, data):
    returned, refunds = 0, []
    while returned < qty:
        n = data.draw(st.integers(min_value=1, max_value=qty - returned))
        refunds.append(refund_amount(line_net, qty, returned, n))
        returned += n
    assert sum(refunds) == line_net and all(r >= 0 for r in refunds)


selector = st.one_of(st.fixed_dictionaries({"sku": st.sampled_from("abc")}),
                     st.fixed_dictionaries({"category": st.sampled_from("xy")}))
item_rule = st.one_of(
    st.fixed_dictionaries({"type": st.just("percent_off"), "target": selector, "percent": st.integers(0, 100)}),
    st.fixed_dictionaries({"type": st.just("fixed_off"), "target": selector, "amount": st.integers(0, 3000)}),
    st.fixed_dictionaries({"type": st.just("buy_x_get_y"), "buy": selector, "get": selector}),
    st.fixed_dictionaries({"type": st.just("bundle_price"), "price": st.integers(0, 4000),
                           "items": st.lists(selector, min_size=1, max_size=2)}),
    st.fixed_dictionaries({"type": st.just("spend_threshold"), "min_spend": st.integers(0, 5000),
                           "amount": st.integers(0, 3000)}),
)
line = st.fixed_dictionaries({"sku": st.sampled_from("abc"), "category": st.sampled_from("xy"),
                              "price": st.integers(0, 3000), "qty": st.integers(1, 3)})


@settings(max_examples=300, deadline=None)
@given(st.lists(line, max_size=4), st.lists(st.tuples(item_rule, st.sampled_from([None, "g"]), st.integers(0, 2)), max_size=5))
def test_every_quote_is_internally_consistent(lines, raw_rules):
    rules = [{**rule, "id": f"R{i}", "exclusive_group": group, "priority": priority}
             for i, (rule, group, priority) in enumerate(raw_rules)]
    quote = price_cart({"lines": lines}, rules)
    amounts = [l["price"] * l["qty"] for l in lines]
    assert quote["subtotal"] == sum(amounts)
    assert quote["total"] == quote["subtotal"] - quote["discount"] >= 0
    assert sum(quote["line_discounts"]) == quote["discount"]            # line allocations are exact
    assert all(0 <= d <= a for d, a in zip(quote["line_discounts"], amounts))
    assert sum(a["saving"] for a in quote["applied"]) == quote["discount"]
    assert quote == price_cart({"lines": lines}, list(reversed(rules)))  # input order never matters
