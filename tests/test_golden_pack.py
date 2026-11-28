"""The 40-cart golden pack (harness/golden_carts.json) through the engine.

Expected totals in the pack are hand-computed literals, not engine output. The same
file is replayed against the running service by harness/run_golden.py.
"""
import json
from pathlib import Path

import pytest

from engine import RuleIndex, price_cart
from tests.oracle import best_saving, greedy_saving

PACK = json.loads((Path(__file__).parents[1] / "harness" / "golden_carts.json").read_text())


def test_pack_shape():
    assert len(PACK) == 40
    assert sum("greedy_total" in case for case in PACK) == 8


@pytest.mark.parametrize("case", PACK, ids=[c["name"] for c in PACK])
def test_golden_cart(case):
    quote = price_cart(case["cart"], RuleIndex(case["rules"], version=7), full_trace=True)
    assert quote["total"] == case["expected_total"]
    assert sorted(a["rule"] for a in quote["applied"]) == sorted(case["expected_applied"])
    # Every rule is explained exactly once, and every rejection has a reason.
    explained = [a["rule"] for a in quote["applied"]] + [r["rule"] for r in quote["rejected"]]
    assert sorted(explained) == sorted(r["id"] for r in case["rules"])
    assert all(r["reason"] for r in quote["rejected"])
    assert sum(quote["line_discounts"]) == quote["discount"] == quote["subtotal"] - quote["total"]
    assert quote["version"] == 7 and quote["optimal"]
    # The brute force agrees with the literal, and the literal is the lowest total.
    assert quote["subtotal"] - best_saving(case["cart"], case["rules"]) == case["expected_total"]


@pytest.mark.parametrize("case", [c for c in PACK if "greedy_total" in c], ids=lambda c: c["name"])
def test_greedy_really_is_wrong_on_the_traps(case):
    subtotal = sum(line["price"] * line.get("qty", 1) for line in case["cart"]["lines"])
    assert subtotal - greedy_saving(case["cart"], case["rules"]) == case["greedy_total"] > case["expected_total"]


def test_spread_example_in_the_pack():
    case = next(c for c in PACK if c["name"] == "threshold_spread_333_333_334")
    assert price_cart(case["cart"], case["rules"])["line_discounts"] == [333, 333, 334]
