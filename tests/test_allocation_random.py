"""Dependency-free randomized checks; not a replacement for Hypothesis."""
import random
from engine import spread_discount

def test_random_allocations():
    rng=random.Random(128)
    for _ in range(5000):
        amounts=[rng.randrange(0,10**7) for _ in range(rng.randrange(1,31))]
        total=sum(amounts); discount=rng.randrange(total+1)
        shares=spread_discount(discount,amounts)
        assert sum(shares)==discount
        assert all(0<=s<=a for s,a in zip(shares,amounts))
        assert shares==spread_discount(discount,amounts)
        if total: assert all(abs(s*total-discount*a)<total for s,a in zip(shares,amounts))
