"""Exact fallback for explicitly stackable simple item discounts.
Policy: one ordinary promotion per unit, then optional simple overlays in
priority order on remaining unit price. Group ownership is global. No greedy
fallback. Intended for small mixed carts; exponential worst case.
"""

from itertools import combinations, product
from functools import lru_cache
from .spread import spread_discount
from .optimizer import best_orders


def solve_stacking(units, rules, orders, subtotal, order_saving, positions):
    n = len(units)
    overlays = [r for r in rules if r.get("stackable")]
    ordinary = [r for r in rules if not r.get("stackable")]

    def matches(u, r):
        t = r["target"]
        return (
            u["sku"] == t["sku"] if "sku" in t else u["category"] == t.get("category")
        )

    def discount(r, p):
        return (
            p * r["percent"] // 100
            if r["type"] == "percent_off"
            else min(p, r["amount"])
        )

    # All discount transforms are monotone in the remaining price. Without
    # thresholds or group constraints, the best base and every positive overlay
    # are optimal independently for each unit.
    if (
        not ordinary
        and not orders
        and all(
            r["type"] in ("percent_off", "fixed_off") and not r.get("exclusive_group")
            for r in rules
        )
    ):
        out = {}
        applicable = set()

        def record(r, u, d):
            e = out.setdefault(
                r["id"], {"rule": r["id"], "saving": 0, "unit_savings": {}}
            )
            e["saving"] += d
            e["unit_savings"][u["id"]] = d

        for u in units:
            p = u["price"]
            best = None
            gain = 0
            for r in ordinary:
                if matches(u, r):
                    d = discount(r, p)
                    if d > 0:
                        applicable.add(r["id"])
                    if d > gain:
                        best = r
                        gain = d
            if best is not None:
                record(best, u, gain)
                p -= gain
            for r in overlays:
                if matches(u, r):
                    if discount(r, u["price"]) > 0:
                        applicable.add(r["id"])
                    d = discount(r, p)
                    if d > 0:
                        record(r, u, d)
                        p -= d
        seq = sorted(
            out.values(),
            key=lambda e: (
                next(r.get("stackable", False) for r in rules if r["id"] == e["rule"]),
                positions[e["rule"]],
            ),
        )
        for e in seq:
            e["units"] = sorted(e["unit_savings"])
            e["unit_savings"] = dict(sorted(e["unit_savings"].items()))
        return {
            "saving": sum(e["saving"] for e in seq),
            "seq": seq,
            "order": (),
            "applicable": applicable,
        }

    def claim(groups, r):
        g = r.get("exclusive_group")
        d = dict(groups)
        if g is None:
            return groups
        if g in d and d[g] != r["id"]:
            return None
        d[g] = r["id"]
        return tuple(sorted(d.items()))

    candidates = [[] for _ in units]
    applicable = set()

    def add(r, ix, ds):
        if sum(ds) <= 0:
            return
        ix = tuple(ix)
        ds = tuple(ds)
        applicable.add(r["id"])
        candidates[min(ix)].append((r, ix, ds))

    for r in ordinary:
        t = r["type"]
        if t in ("percent_off", "fixed_off"):
            for i, u in enumerate(units):
                if matches(u, r):
                    add(r, (i,), (discount(r, u["price"]),))
            continue
        if t == "bundle_price":
            req = {x["sku"]: x["qty"] for x in r["items"]}
        else:
            bs = r["buy"]["sku"]
            gs = r["get"]["sku"]
            req = {bs: r["buy"]["qty"]}
            req[gs] = req.get(gs, 0) + r["get"]["qty"]
        for parts in product(
            *(
                combinations([i for i, u in enumerate(units) if u["sku"] == sku], q)
                for sku, q in req.items()
            )
        ):
            ix = tuple(i for part in parts for i in part)
            prices = [units[i]["price"] for i in ix]
            if t == "bundle_price":
                gain = sum(prices) - r["price"]
                if gain > 0:
                    add(r, ix, spread_discount(gain, prices))
            else:
                gets = sorted(
                    (i for i in ix if units[i]["sku"] == gs),
                    key=lambda i: (units[i]["price"], units[i]["id"]),
                )[: r["get"]["qty"]]
                add(
                    r,
                    ix,
                    [
                        (
                            units[i]["price"] * r.get("get_percent", 100) // 100
                            if i in gets
                            else 0
                        )
                        for i in ix
                    ],
                )

    def rank(result):
        gain, entries, order = result
        counts = [0] * len(positions)
        for rid, i, d in entries:
            counts[positions[rid]] -= 1
        for rid, d in order:
            counts[positions[rid]] -= 1
        return (-gain, tuple(counts), tuple(sorted(entries)), order)

    complex_overlays = [
        r for r in overlays if r["type"] in ("bundle_price", "buy_x_get_y")
    ]
    if complex_overlays:
        return solve_mixed(
            units,
            ordinary,
            overlays,
            orders,
            positions,
            order_saving,
            candidates,
            applicable,
            claim,
            matches,
            discount,
            rank,
        )
    for r in overlays:
        if any(matches(u, r) and discount(r, u["price"]) > 0 for u in units):
            applicable.add(r["id"])

    @lru_cache(None)
    def overlay(i, j, prices, groups):
        if i == n:
            order = best_orders(
                orders, sum(prices), frozenset(g for g, r in groups), order_saving
            )
            return sum(d for r, d in order), (), order
        if j == len(overlays):
            return overlay(i + 1, 0, prices, groups)
        r = overlays[j]
        best = overlay(i, j + 1, prices, groups)
        ng = claim(groups, r)
        d = discount(r, prices[i]) if matches(units[i], r) else 0
        if d and ng is not None:
            p = list(prices)
            p[i] -= d
            gain, entries, order = overlay(i, j + 1, tuple(p), ng)
            alt = (gain + d, ((r["id"], i, d),) + entries, order)
            if rank(alt) < rank(best):
                best = alt
        return best

    @lru_cache(None)
    def base(mask, prices, groups):
        if mask == (1 << n) - 1:
            return overlay(0, 0, prices, groups)
        i = next(i for i in range(n) if not mask >> i & 1)
        best = base(mask | 1 << i, prices, groups)
        for r, ix, ds in candidates[i]:
            bits = sum(1 << k for k in ix)
            ng = claim(groups, r)
            if mask & bits or ng is None:
                continue
            p = list(prices)
            for k, d in zip(ix, ds):
                p[k] -= d
            gain, entries, order = base(mask | bits, tuple(p), ng)
            alt = (
                gain + sum(ds),
                tuple((r["id"], k, d) for k, d in zip(ix, ds)) + entries,
                order,
            )
            if rank(alt) < rank(best):
                best = alt
        return best

    gain, entries, order = base(0, tuple(u["price"] for u in units), ())
    out = {}
    for rid, i, d in entries:
        e = out.setdefault(rid, {"rule": rid, "saving": 0, "unit_savings": {}})
        e["saving"] += d
        e["unit_savings"][units[i]["id"]] = d
    seq = sorted(
        out.values(),
        key=lambda e: (
            next(r.get("stackable", False) for r in rules if r["id"] == e["rule"]),
            positions[e["rule"]],
        ),
    )
    for e in seq:
        e["units"] = sorted(e["unit_savings"])
        e["unit_savings"] = dict(sorted(e["unit_savings"].items()))
    return {"saving": gain, "seq": seq, "order": order, "applicable": applicable}


def solve_mixed(
    units,
    ordinary,
    overlays,
    orders,
    positions,
    order_saving,
    candidates,
    applicable,
    claim,
    matches,
    discount,
    rank,
):
    """One use per unit per overlay rule; distinct overlay rules may reuse units.
    Base promotions precede overlays in priority order; cheapest uses net prices.
    Exhaustive canonical packing for each overlay, memoized across stages.
    """
    n = len(units)
    full = (1 << n) - 1
    pools = {}
    for i, u in enumerate(units):
        pools.setdefault(u["sku"], []).append(i)

    def groups_for(r):
        t = r["type"]
        if t in ("percent_off", "fixed_off"):
            return [(i,) for i, u in enumerate(units) if matches(u, r)]
        if t == "bundle_price":
            req = {x["sku"]: x["qty"] for x in r["items"]}
        else:
            bs = r["buy"]["sku"]
            gs = r["get"]["sku"]
            req = {bs: r["buy"]["qty"]}
            req[gs] = req.get(gs, 0) + r["get"]["qty"]
        return [
            tuple(sorted(i for part in parts for i in part))
            for parts in product(
                *(combinations(pools.get(sku, ()), q) for sku, q in req.items())
            )
        ]

    def amounts(r, ix, prices):
        t = r["type"]
        if t in ("percent_off", "fixed_off"):
            return (discount(r, prices[ix[0]]),)
        if t == "bundle_price":
            ps = [prices[i] for i in ix]
            return tuple(spread_discount(max(0, sum(ps) - r["price"]), ps))
        gs = r["get"]["sku"]
        gets = set(
            sorted(
                (i for i in ix if units[i]["sku"] == gs),
                key=lambda i: (prices[i], units[i]["id"]),
            )[: r["get"]["qty"]]
        )
        return tuple(
            prices[i] * r.get("get_percent", 100) // 100 if i in gets else 0 for i in ix
        )

    original = tuple(u["price"] for u in units)
    choices = []
    for r in overlays:
        by = [[] for _ in units]
        for ix in groups_for(r):
            by[ix[0]].append(ix)
            if sum(amounts(r, ix, original)):
                applicable.add(r["id"])
        choices.append(by)

    @lru_cache(None)
    def stage(j, mask, prices, groups):
        if j == len(overlays):
            order = best_orders(
                orders, sum(prices), frozenset(g for g, r in groups), order_saving
            )
            return sum(d for r, d in order), (), order
        if mask == full:
            return stage(j + 1, 0, prices, groups)
        i = next(i for i in range(n) if not mask >> i & 1)
        r = overlays[j]
        best = stage(j, mask | 1 << i, prices, groups)
        ng = claim(groups, r)
        if ng is None:
            return best
        for ix in choices[j][i]:
            bits = sum(1 << k for k in ix)
            if bits & mask:
                continue
            ds = amounts(r, ix, prices)
            if not sum(ds):
                continue
            p = list(prices)
            for k, d in zip(ix, ds):
                p[k] -= d
            gain, entries, order = stage(j, mask | bits, tuple(p), ng)
            alt = (
                gain + sum(ds),
                tuple((r["id"], k, d) for k, d in zip(ix, ds)) + entries,
                order,
            )
            if rank(alt) < rank(best):
                best = alt
        return best

    @lru_cache(None)
    def base(mask, prices, groups):
        if mask == full:
            return stage(0, 0, prices, groups)
        i = next(i for i in range(n) if not mask >> i & 1)
        best = base(mask | 1 << i, prices, groups)
        for r, ix, ds in candidates[i]:
            bits = sum(1 << k for k in ix)
            ng = claim(groups, r)
            if mask & bits or ng is None:
                continue
            p = list(prices)
            for k, d in zip(ix, ds):
                p[k] -= d
            gain, entries, order = base(mask | bits, tuple(p), ng)
            alt = (
                gain + sum(ds),
                tuple((r["id"], k, d) for k, d in zip(ix, ds)) + entries,
                order,
            )
            if rank(alt) < rank(best):
                best = alt
        return best

    gain, entries, order = base(0, original, ())
    out = {}
    for rid, i, d in entries:
        e = out.setdefault(rid, {"rule": rid, "saving": 0, "unit_savings": {}})
        e["saving"] += d
        e["unit_savings"][units[i]["id"]] = d
    seq = sorted(
        out.values(),
        key=lambda e: (e["rule"] in {r["id"] for r in overlays}, positions[e["rule"]]),
    )
    for e in seq:
        e["units"] = sorted(e["unit_savings"])
        e["unit_savings"] = dict(sorted(e["unit_savings"].items()))
    return {"saving": gain, "seq": seq, "order": order, "applicable": applicable}
