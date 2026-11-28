"""How far from the best price is the default (latency-bounded) search on dense rule sets?

  python -m harness.gap_check [carts_per_setting] [reference_budget]

Prices the same carts twice, once with the default work budget and once with a much larger
one (default 200,000 work units), and reports the difference in total. The reference is a
LOWER bound on the true gap: the reference run raises only the search budget, while pattern
generation keeps its fixed caps (300 candidates per rule, 800 per cart), so it can still miss
a better combination that those caps excluded. Carts the reference itself could not prove
optimal are counted separately.

Informational: dense rule sets are a documented limit, so this never fails.
"""
import sys
import time

from engine import RuleIndex, price_cart
from harness.bench_dense import restricted


def main():
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    reference = int(sys.argv[2]) if len(sys.argv) > 2 else 200_000
    print(f"{'categories':>10s} {'carts':>6s} {'worse':>6s} {'mean gap':>9s} {'worst gap':>10s} "
          f"{'ref proven':>11s} {'ref max ms':>11s}")
    for k in (20, 10, 6, 3):
        rules, carts = restricted(k, count)
        index = RuleIndex(rules)
        worse, gaps, proven, slowest = 0, [], 0, 0.0
        for cart in carts:
            base = price_cart(cart, index, {})
            start = time.perf_counter()
            best = price_cart(cart, index, {}, budget=reference)
            slowest = max(slowest, (time.perf_counter() - start) * 1000)
            proven += best["optimal"]
            gap = (base["total"] - best["total"]) / best["total"] * 100 if best["total"] else 0.0
            gaps.append(gap)
            worse += base["total"] > best["total"]
        print(f"{k:>10d} {count:>6d} {worse:>6d} {sum(gaps) / len(gaps):>8.2f}% {max(gaps):>9.2f}% "
              f"{proven:>6d}/{count:<4d} {slowest:>11.0f}")


if __name__ == "__main__":
    main()
