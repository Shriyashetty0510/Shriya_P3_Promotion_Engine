import pytest
from hypothesis import given, strategies as st
from engine import spread_discount, refund_for_line
from hypothesis import settings, HealthCheck


def test_spec_example_333_333_334():
    assert spread_discount(1000, [1000, 1000, 1000]) == [333, 333, 334]


def test_partial_return_refunds_666_not_1000():
    shares = spread_discount(1000, [1000, 1000, 1000])
    # customer paid line price 1000 minus its 334 discount share = 666
    assert refund_for_line(shares, 2, 1000) == 666


def test_proportional_to_line_value():
    assert spread_discount(100, [100, 300]) == [25, 75]


def test_zero_cases():
    assert spread_discount(0, [500, 500]) == [0, 0]
    assert spread_discount(0, []) == []
    assert spread_discount(0, [0, 0]) == [0, 0]


def test_full_discount_equals_line_amounts():
    assert spread_discount(1500, [500, 1000]) == [500, 1000]


def test_rejects_bad_input():
    with pytest.raises(ValueError):
        spread_discount(5000, [1000, 1000])
    with pytest.raises(ValueError):
        spread_discount(-1, [1000])


#amounts = st.lists(st.integers(min_value=1, max_value=10**7), min_size=1, max_size=30)


#@given(amounts, st.data())
#def test_property_exact_sum_bounds_and_determinism(lines, data):
    #discount = data.draw(st.integers(min_value=0, max_value=sum(lines)))
@st.composite
def discount_cases(draw):
    lines = draw(
        st.lists(
            st.integers(min_value=1, max_value=10**7),
            min_size=1,
            max_size=30,
        )
    )
    discount = draw(st.integers(min_value=0, max_value=sum(lines)))
    return lines, discount


#@given(discount_cases())
#def test_property_exact_sum_bounds_and_determinism(case):
@settings(
    max_examples=100,
    suppress_health_check=[HealthCheck.too_slow],
)
@given(discount_cases())
def test_property_exact_sum_bounds_and_determinism(case):
    lines, discount = case
    shares = spread_discount(discount, lines)
    assert sum(shares) == discount                         # not a cent lost
    assert all(0 <= s <= a for s, a in zip(shares, lines))  # never over a line
    assert shares == spread_discount(discount, lines)       # deterministic
    total = sum(lines)                                      # within 1 cent of ideal
    assert all(abs(s * total - discount * a) < total for s, a in zip(shares, lines))
