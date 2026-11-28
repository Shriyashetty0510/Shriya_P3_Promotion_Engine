"""Live invariant checker across both replicas. Exits non-zero if any invariant breaks.

  1. Atomic publish: 200 quotes fired at both replicas while a new version is published
     mid-flight are each priced by exactly one version (the two versions give the same
     total but a different, version-specific split across lines), and every quote sent
     after the publish returned uses the new version.
  2. Replay: 200 of those quotes replayed on the other replica match exactly.
  3. Determinism: one cart quoted 1,000 times across both replicas gives one result.
  4. Exact sums: every quote's line discounts add up to its discount, in minor units.
  5. Once per 30 days: 200 concurrent redemptions by one customer, alternating between
     the replicas, give exactly one winner; the 199 others are priced without the offer
     and say why; another customer still gets it; cancelling gives it back.
  6. Nth visit: only the customer's 2nd order this month gets a 2nd-visit offer.

  python -m harness.check_invariants      # REPLICAS=http://...,http://...
"""
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from harness.client import Api, fingerprint

CART = {"lines": [{"sku": "a", "category": "food", "price": 1000, "qty": 1},
                  {"sku": "b", "category": "food", "price": 1000, "qty": 1},
                  {"sku": "c", "category": "drink", "price": 500, "qty": 2}]}


def split_rules(amount_a):
    """Same total saving (300) in both versions, split differently between lines a and b."""
    return [{"id": "A", "type": "fixed_off", "target": {"sku": "a"}, "amount": amount_a},
            {"id": "B", "type": "fixed_off", "target": {"sku": "b"}, "amount": 300 - amount_a}]


def order_for(api, replica, customer):
    """Quote the standard cart for `customer` and redeem it; returns the reserved order."""
    quote = api.post(replica, "/quotes", {"cart": CART, "customer": customer})
    return api.post(replica, f"/quotes/{quote['quote_id']}/redeem")


def check(condition, message):
    if not condition:
        raise SystemExit(f"FAIL: {message}")


def atomic_publish_and_replay(api, pool):
    v1 = api.publish(split_rules(100))
    expected = {v1: [100, 200, 0]}

    def timed_quote(i):
        sent = time.monotonic()
        return sent, api.post(i, "/quotes", {"cart": CART})

    futures = [pool.submit(timed_quote, i) for i in range(200)]
    time.sleep(0.05)                                   # let some quotes land on v1 first
    v2 = api.publish(split_rules(200), replica=1)
    published = time.monotonic()
    expected[v2] = [200, 100, 0]
    results = [f.result() for f in futures]
    quotes = [q for _, q in results]
    for sent, quote in results:
        check(quote["version"] in expected, f"quote priced by unexpected version {quote['version']}")
        check(quote["line_discounts"] == expected[quote["version"]], f"quote mixes versions: {quote['line_discounts']}")
        if sent > published:
            check(quote["version"] == v2, "a quote sent after the publish returned used the old version")
    after = [api.post(i, "/quotes", {"cart": CART}) for i in range(40)]
    check(all(q["version"] == v2 for q in after), "a replica still prices with the old version after publish")
    counts = {v: sum(q["version"] == v for q in quotes) for v in expected}
    print(f"PASS atomic publish: 200 in-flight quotes priced by one version each {counts}, 40 later quotes all v{v2}")

    replays = list(pool.map(lambda iq: api.get(iq[0] + 1, f"/quotes/{iq[1]['quote_id']}/replay"), enumerate(quotes)))
    check(all(r["matches"] and fingerprint(r) == fingerprint(q) for r, q in zip(replays, quotes)),
          "a replay on the other replica did not reproduce the original quote")
    print(f"PASS replay: {len(replays)} quotes replayed on the other replica, all identical "
          f"(versions {sorted({r['version'] for r in replays})})")
    return quotes + after


def determinism(api, pool):
    pack = json.loads((Path(__file__).parent / "golden_carts.json").read_text())
    case = next(c for c in pack if c["name"] == "greedy_overlap_chain")
    api.publish(case["rules"] + [{"id": "Z", "type": "fixed_off", "target": {"sku": "a"}, "amount": 500}])
    quotes = list(pool.map(lambda i: api.post(i, "/quotes", {"cart": case["cart"]}), range(1000)))
    distinct = {json.dumps(fingerprint(q), sort_keys=True) for q in quotes}
    check(len(distinct) == 1, f"the same cart gave {len(distinct)} different results")
    print(f"PASS determinism: 1,000 quotes of one cart across both replicas, 1 distinct result "
          f"(total {quotes[0]['total']})")
    return quotes


def once_per_30_days(api, pool):
    api.publish([{"id": "WELCOME", "type": "once_per_30_days", "amount": 300},
                 {"id": "D10", "type": "percent_off", "target": {"category": "drink"}, "percent": 10}])
    alice, bob = f"alice-{uuid.uuid4()}", f"bob-{uuid.uuid4()}"
    quotes = list(pool.map(lambda i: api.post(i, "/quotes", {"cart": CART, "customer": alice}), range(200)))
    check(all(any(a["rule"] == "WELCOME" for a in q["applied"]) for q in quotes), "a quote did not show the offer")
    orders = list(pool.map(lambda iq: api.post(iq[0] + 1, f"/quotes/{iq[1]['quote_id']}/redeem"), enumerate(quotes)))
    winners = [o for o in orders if o["claims"] == ["WELCOME"]]
    check(len(winners) == 1, f"{len(winners)} redemptions got the once-per-30-days offer")
    for loser in (o for o in orders if not o["claims"]):
        check(not any(a["rule"] == "WELCOME" for a in loser["applied"]), "a losing order kept the offer")
        check(any(r["rule"] == "WELCOME" and r["reason"].startswith("customer_not_eligible") for r in loser["rejected"]),
              "a losing order does not explain why the offer is missing")
    check(len({o["order_id"] for o in orders}) == 200, "redemptions did not create one order per quote")
    check(any(a["rule"] == "WELCOME" for a in api.post(0, "/quotes", {"cart": CART, "customer": bob})["applied"]),
          "another customer lost the offer")
    api.post(1, f"/orders/{winners[0]['order_id']}/cancel")
    again = order_for(api, 0, alice)
    check(again["claims"] == ["WELCOME"], "cancelling the winning order did not give the offer back")
    api.post(1, f"/orders/{again['order_id']}/confirm")
    check(not any(a["rule"] == "WELCOME" for a in api.post(1, "/quotes", {"cart": CART, "customer": alice})["applied"]),
          "the offer is still available after a confirmed redemption")
    print("PASS once per 30 days: 200 concurrent redemptions on two replicas -> exactly 1 winner, "
          "199 priced without it with a reason; cancel frees it; confirm keeps it")
    return quotes + orders


def nth_visit(api):
    api.publish([{"id": "SECOND", "type": "nth_visit", "nth": 2, "percent": 20}])
    carol = f"carol-{uuid.uuid4()}"
    got = []
    for visit in range(3):
        order = order_for(api, visit, carol)
        api.post(visit + 1, f"/orders/{order['order_id']}/confirm")
        got.append(order["claims"] == ["SECOND"])
    check(got == [False, True, False], f"2nd-visit offer given on visits {got}")
    print("PASS nth visit: only the 2nd confirmed order of the month got the 2nd-visit offer")


def main():
    api = Api()
    with ThreadPoolExecutor(max_workers=24) as pool:
        quotes = atomic_publish_and_replay(api, pool)
        quotes += determinism(api, pool)
        quotes += once_per_30_days(api, pool)
    nth_visit(api)
    check(all(sum(q["line_discounts"]) == q["discount"] == q["subtotal"] - q["total"] for q in quotes),
          "some quote's line discounts do not add up")
    print(f"PASS exact sums: line discounts add up exactly on all {len(quotes)} quotes and orders")


if __name__ == "__main__":
    main()
