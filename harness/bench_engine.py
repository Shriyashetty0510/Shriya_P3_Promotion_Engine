"""Engine-only latency: no HTTP, no database. Target: p95 < 50 ms for a 30-line cart
against 500 active rules.

  python -m harness.bench_engine [carts]

Workloads:
  generated    harness.datagen: 500 mixed rules, 30-line carts (the load-test workload)
  thresholds   30 discounted lines and spend thresholds just under the subtotal, so the
               capped search (keep the threshold or take the item savings) must run
  meal_deals   adversarial: n mains x n sides x n drinks, all different prices, with
               overlapping category bundles, a buy-2-get-1 and a category discount: one
               big component full of equivalent pairings. Past the work budget the engine
               returns its bounded fallback (optimal=false); for 8x3 the exact answer is
               also computed with an unlimited budget to show the gap.
"""
import statistics
import sys
import time

from engine import RuleIndex, price_cart
from harness import datagen


def measure(name, index, carts):
    times, flagged = [], 0
    for cart in carts:
        start = time.perf_counter()
        quote = price_cart(cart, index, {})
        times.append((time.perf_counter() - start) * 1000)
        flagged += not quote["optimal"]
    times.sort()
    p95 = times[max(0, int(len(times) * 0.95) - 1)]
    print(f"{name:13s} carts={len(times):4d}  p50={statistics.median(times):7.2f} ms  p95={p95:7.2f} ms  "
          f"max={times[-1]:7.2f} ms  not_optimal={flagged}")
    return p95


def thresholds():
    lines = [{"sku": f"s{i}", "category": "food", "price": 1000 + 37 * i, "qty": 1} for i in range(30)]
    subtotal = sum(line["price"] for line in lines)
    rules = [{"id": f"P{i}", "type": "percent_off", "target": {"sku": f"s{i}"}, "percent": 5 + i} for i in range(30)]
    rules += [{"id": f"T{j}", "type": "spend_threshold", "min_spend": subtotal - 500 * j, "amount": 700 + 300 * j}
              for j in range(1, 6)]
    return RuleIndex(rules), {"lines": lines}


def meal_deals(n):
    lines = [{"sku": f"{kind}{i}", "category": kind, "price": 300 + 37 * i + 11 * k, "qty": 1}
             for k, kind in enumerate(("main", "side", "drink")) for i in range(n)]
    rules = [{"id": "MEAL", "type": "bundle_price", "price": 1500,
              "items": [{"category": "main"}, {"category": "side"}, {"category": "drink"}]},
             {"id": "DUO", "type": "bundle_price", "price": 1000, "items": [{"category": "main"}, {"category": "side"}]},
             {"id": "THIRSTY", "type": "buy_x_get_y", "buy": {"category": "drink", "qty": 2},
              "get": {"category": "drink", "qty": 1}},
             {"id": "MAIN15", "type": "percent_off", "target": {"category": "main"}, "percent": 15}]
    return RuleIndex(rules), {"lines": lines}


if __name__ == "__main__":
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    items = datagen.menu()
    worst = measure("generated", RuleIndex(datagen.rules(items=items)), datagen.carts(count=count, items=items))
    index, cart = thresholds()
    measure("thresholds", index, [cart] * 20)
    for n in (8, 10):
        index, cart = meal_deals(n)
        measure(f"meal_deals {n}x3", index, [cart] * 5)
    index, cart = meal_deals(8)
    fallback, exact = price_cart(cart, index, {}), price_cart(cart, index, {}, budget=10**9)
    print(f"meal_deals 8x3: fallback total {fallback['total']} vs exact {exact['total']} "
          f"(gap {fallback['total'] - exact['total']})")
    print("PASS" if worst < 50 else "FAIL", "generated-workload p95 vs the 50 ms budget")
