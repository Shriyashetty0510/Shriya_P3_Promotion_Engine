"""Where pricing time goes: cProfile over the generated load-test workload (engine only).

  python -m harness.profile_engine [carts]

This is the "show the profile and identify the fix" tool: run it whenever the load
test's p95 drifts up, and compare against the numbers recorded in DESIGN.md.
"""
import cProfile
import pstats
import sys

from engine import RuleIndex, price_cart
from harness import datagen

if __name__ == "__main__":
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 200
    items = datagen.menu()
    index = RuleIndex(datagen.rules(items=items))
    carts = datagen.carts(count=count, items=items)
    profiler = cProfile.Profile()
    profiler.enable()
    for cart in carts:
        price_cart(cart, index, {})
    profiler.disable()
    pstats.Stats(profiler).strip_dirs().sort_stats("cumulative").print_stats(22)
