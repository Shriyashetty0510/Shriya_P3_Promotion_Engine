"""The 40-cart golden pack against the running service (both replicas).

For each case: publish its rules as a new version, quote the cart on one replica,
replay it on the other, and check the total, the applied rules, the exact line sums
and that every rule is explained. Exits non-zero on the first wrong cart.

  python -m harness.run_golden            # REPLICAS=http://...,http://...
"""
import json
from pathlib import Path

from harness.client import Api

PACK = json.loads((Path(__file__).parent / "golden_carts.json").read_text())


def main():
    api = Api()
    traps = 0
    for i, case in enumerate(PACK):
        version = api.publish(case["rules"], replica=i)
        quote = api.post(i, "/quotes", {"cart": case["cart"]})
        replay = api.get(i + 1, f"/quotes/{quote['quote_id']}/replay?full_trace=true")
        applied = sorted(a["rule"] for a in quote["applied"])
        explained = sorted([a["rule"] for a in replay["applied"]] + [r["rule"] for r in replay["rejected"]])
        problems = []
        if quote["total"] != case["expected_total"]:
            problems.append(f"total {quote['total']} != {case['expected_total']}")
        if applied != sorted(case["expected_applied"]):
            problems.append(f"applied {applied} != {sorted(case['expected_applied'])}")
        if sum(quote["line_discounts"]) != quote["discount"]:
            problems.append("line discounts do not add up to the discount")
        if quote["version"] != version:
            problems.append(f"priced with version {quote['version']}, published {version}")
        if not replay["matches"]:
            problems.append("replay on the other replica does not match")
        if explained != sorted(r["id"] for r in case["rules"]):
            problems.append("some rule is not explained in the trace")
        if problems:
            raise SystemExit(f"FAIL {case['name']}: " + "; ".join(problems))
        if "greedy_total" in case:
            traps += 1
            print(f"  {case['name']:34s} total {quote['total']:>6}  (greedy would charge {case['greedy_total']})")
    print(f"PASS golden pack: {len(PACK)} carts, {traps} greedy traps, every total, trace and replay correct")


if __name__ == "__main__":
    main()
