"""Engine-only latency when the 500 rules are concentrated on few categories.

  python -m harness.bench_dense [carts_per_setting]

harness.datagen spreads rules over 40 categories, so a 30-line cart touches about 40 of
the 500 rules. Here the same generator is restricted to K categories (menu, rules and
carts all use only those K), so most rules become relevant to every cart and the
exact search and pattern generation work on much larger problems.

This prints the real numbers behind the README's "Known limits". It is informational:
it does not fail, because dense rule sets are a documented limit, not a target.
"""
import statistics
import sys
import time

from engine import RuleIndex, price_cart
from harness import datagen


def restricted(k, count):
    cats = datagen.CATEGORIES[:k]
    original = datagen.CATEGORIES
    datagen.CATEGORIES = cats
    try:
        items = datagen.menu()
        rules = datagen.rules(items=items)
        carts = datagen.carts(count=count, items=items)
    finally:
        datagen.CATEGORIES = original
    return rules, carts


if __name__ == "__main__":
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    print(f"{'categories':>10s} {'p50 ms':>9s} {'p95 ms':>9s} {'p99 ms':>9s} {'max ms':>9s} {'not optimal':>12s}")
    for k in (40, 20, 10, 6, 3):
        rules, carts = restricted(k, count)
        index = RuleIndex(rules)
        for cart in carts[:30]:                  # warm-up: the first carts of a process run slower (cold caches)
            price_cart(cart, index, {})
        times, flagged = [], 0
        for cart in carts:
            start = time.perf_counter()
            quote = price_cart(cart, index, {})
            times.append((time.perf_counter() - start) * 1000)
            flagged += not quote["optimal"]
        times.sort()
        pct = lambda q: times[min(len(times) - 1, int(len(times) * q))]
        print(f"{k:>10d} {statistics.median(times):9.1f} {pct(.95):9.1f} {pct(.99):9.1f} {times[-1]:9.1f} {flagged:>6d}/{count}")
