"""Quantity-compressed exact packing of independent promotion applications.
BOGO cheapest is evaluated within each selected qualifying set. Order discounts may explicitly opt into canonical sequential stacking.
"""

from collections import defaultdict
from functools import lru_cache
from itertools import product
from .spread import spread_discount


def selections(cap, n):
    if not cap:
        if n == 0:
            yield ()
        return
    for k in range(max(0, n - sum(cap[1:])), min(cap[0], n) + 1):
        for tail in selections(cap[1:], n - k):
            yield (k,) + tail


def solve_components(units, rules, orders, subtotal, apply, order_saving, positions):
    if any(r.get("stackable") for r in rules):
        from .stacking import solve_stacking

        return solve_stacking(units, rules, orders, subtotal, order_saving, positions)
    pools = defaultdict(list)
    for u in units:
        pools[u["sku"], u["category"], u["price"]].append(u)
    keys = list(pools)
    buckets = list(pools.values())
    caps = tuple(map(len, buckets))
    m = len(keys)
    # Exact direct assignment when all discounts are independent and no
    # global threshold or exclusivity can reward a smaller local saving.
    if not orders and all(
        r["type"] in ("percent_off", "fixed_off") and not r.get("exclusive_group")
        for r in rules
    ):
        best = [None] * m
        applicable = set()
        by_sku, by_cat = defaultdict(list), defaultdict(list)
        for i, (sku, cat, price) in enumerate(keys):
            by_sku[sku].append(i)
            by_cat[cat].append(i)
        for r in rules:
            target = r["target"]
            rid = r["id"]
            ix = (
                by_sku.get(target["sku"], ())
                if "sku" in target
                else by_cat.get(target.get("category"), ())
            )
            for i in ix:
                p = keys[i][2]
                d = (
                    p * r["percent"] // 100
                    if r["type"] == "percent_off"
                    else min(p, r["amount"])
                )
                if d <= 0:
                    continue
                applicable.add(rid)
                if best[i] is None or d > best[i][0]:
                    best[i] = (d, rid)
        entries = {}
        for i, pick in enumerate(best):
            if pick is None:
                continue
            d, rid = pick
            e = entries.setdefault(rid, {"rule": rid, "saving": 0, "unit_savings": {}})
            for u in buckets[i]:
                e["unit_savings"][u["id"]] = d
                e["saving"] += d
        seq = sorted(entries.values(), key=lambda e: positions[e["rule"]])
        for e in seq:
            e["units"] = sorted(e["unit_savings"])
            e["unit_savings"] = dict(sorted(e["unit_savings"].items()))
        return {
            "saving": sum(e["saving"] for e in seq),
            "seq": seq,
            "order": (),
            "applicable": applicable,
        }
    candidates = []

    def add(r, counts, discounts):
        gain = sum(sum(x) for x in discounts)
        if gain > 0:
            candidates.append(
                (
                    r["id"],
                    r.get("exclusive_group"),
                    tuple(counts),
                    tuple(tuple(x) for x in discounts),
                    gain,
                )
            )

    for r in rules:
        t = r["type"]
        if t in ("percent_off", "fixed_off"):
            for i, (sku, cat, p) in enumerate(keys):
                target = r["target"]
                if not (
                    sku == target["sku"]
                    if "sku" in target
                    else cat == target.get("category")
                ):
                    continue
                d = (
                    p * r["percent"] // 100
                    if t == "percent_off"
                    else min(p, r["amount"])
                )
                counts = [0] * m
                counts[i] = 1
                ds = [[] for _ in keys]
                ds[i] = [d]
                add(r, counts, ds)
            continue
        if t == "bundle_price":
            req = {x["sku"]: x["qty"] for x in r["items"]}
        else:
            bs = r["buy"]["sku"]
            gs = r["get"]["sku"]
            bq = r["buy"]["qty"]
            gq = r["get"]["qty"]
            req = {bs: bq}
            req[gs] = req.get(gs, 0) + gq
        choices = []
        for sku, n in req.items():
            ix = [i for i, k in enumerate(keys) if k[0] == sku]
            choices.append([(ix, v) for v in selections(tuple(caps[i] for i in ix), n)])
        for combo in product(*choices):
            counts = [0] * m
            for ix, v in combo:
                for i, q in zip(ix, v):
                    counts[i] = q
            ds = [[0] * q for q in counts]
            if t == "bundle_price":
                ix = [
                    i
                    for sku in req
                    for i, k in enumerate(keys)
                    if k[0] == sku
                    for _ in range(counts[i])
                ]
                prices = [keys[i][2] for i in ix]
                gain = sum(prices) - r["price"]
                if gain <= 0:
                    continue
                ds = [[] for _ in keys]
                for i, d in zip(ix, spread_discount(gain, prices)):
                    ds[i].append(d)
            else:
                left = gq
                for i in sorted(range(m), key=lambda i: (keys[i][2], i)):
                    if keys[i][0] != gs:
                        continue
                    n = min(left, counts[i])
                    left -= n
                    ds[i][:n] = [keys[i][2] * r.get("get_percent", 100) // 100] * n
            add(r, counts, ds)
    applicable = {c[0] for c in candidates}
    # Identical resource use and group: only strictly superior savings dominate
    # when no threshold can reward a lower saving. Equal gains use priority.
    reduced = {}
    for c in candidates:
        rid, g, counts, ds, gain = c
        # grouped rules retain identity because repeat applications are compatible only with themselves
        key = (g, rid if g is not None else None, counts, gain if orders else None)
        old = reduced.get(key)
        if old is None or (-gain, positions[rid], ds) < (
            -old[4],
            positions[old[0]],
            old[3],
        ):
            reduced[key] = c
    candidates = sorted(reduced.values(), key=lambda c: (positions[c[0]], c[2], c[3]))
    parent = list(range(m))

    def root(i):
        while parent[i] != i:
            i = parent[i]
        return i

    owners = {}
    for rid, g, counts, ds, gain in candidates:
        ix = [i for i, q in enumerate(counts) if q]
        a = ix[0]
        if g is not None:
            if g in owners:
                ix.append(owners[g])
            else:
                owners[g] = a
        for i in ix:
            parent[root(i)] = root(a)
    components = defaultdict(list)
    for j, c in enumerate(candidates):
        components[root(next(i for i, q in enumerate(c[2]) if q))].append(j)
    order_groups = {r.get("exclusive_group") for r in orders} - {None}

    def rank(seq):
        # Additive lexicographic application counts make DP tie choices composable.
        counts = [0] * len(positions)
        for j in seq:
            counts[positions[candidates[j][0]]] -= 1
        return tuple(counts), tuple(sorted(seq))

    def keep(table, key, seq):
        if key not in table or rank(seq) < rank(table[key]):
            table[key] = seq

    combined = {(0, frozenset()): ()}
    for js in components.values():
        ix = sorted({i for j in js for i, q in enumerate(candidates[j][2]) if q})
        local = tuple(caps[i] for i in ix)
        use = {j: tuple(candidates[j][2][i] for i in ix) for j in js}
        by = [
            sorted([j for j in js if use[j][k]], key=lambda j: (-candidates[j][4], j))
            for k in range(len(ix))
        ]
        # Simple independent discounts: direct assignment, no search.
        if not orders and all(
            sum(use[j]) == 1 and candidates[j][1] is None for j in js
        ):
            seq = tuple(
                j
                for k, opts in enumerate(by)
                for j in [opts[0]]
                for _ in range(local[k])
            )
            options = {(sum(candidates[j][4] for j in seq), frozenset()): seq}
        else:
            # Optimistic per-unit bound: each consumed unit can contribute at most
            # the rounded-up average saving of a candidate touching it. Safe: summing
            # over all units of a candidate covers its entire saving.
            ceiling = [
                max((candidates[j][4] + sum(use[j]) - 1) // sum(use[j]) for j in opts)
                for opts in by
            ]

            @lru_cache(None)
            def dp(rem, owners):
                if not any(rem):
                    return {
                        (0, frozenset(g for g, r in owners if g in order_groups)): ()
                    }
                k = next(i for i, q in enumerate(rem) if q)
                own = dict(owners)
                options = {}
                moves = []
                for j in by[k]:
                    rid, g, _, _, gain = candidates[j]
                    v = use[j]
                    if g in own and own[g] != rid or any(a > b for a, b in zip(v, rem)):
                        continue
                    new = tuple(a - b for a, b in zip(rem, v))
                    ng = (
                        tuple(sorted({**own, g: rid}.items()))
                        if g is not None
                        else owners
                    )
                    moves.append((j, gain, new, ng))
                new = list(rem)
                new[k] -= 1
                moves.append((None, 0, tuple(new), owners))
                for j, gain, new, ng in moves:
                    if (
                        not orders
                        and options
                        and gain + sum(a * b for a, b in zip(new, ceiling))
                        < max(s for s, g in options)
                    ):
                        continue
                    for (s, g), seq in dp(new, ng).items():
                        keep(options, (s + gain, g), seq + (() if j is None else (j,)))
                if not orders:
                    best = max(s for s, g in options)
                    options = {k: v for k, v in options.items() if k[0] == best}
                return options

            options = dp(local, ())
        nxt = {}
        for (a, ga), sa in combined.items():
            for (b, gb), sb in options.items():
                keep(nxt, (a + b, ga | gb), sa + sb)
        combined = nxt
    best = None
    for (s, blocked), seq in combined.items():
        pick = best_orders(orders, subtotal - s, blocked, order_saving)
        total = s + sum(gain for rid, gain in pick)
        key = (-total, rank(seq), tuple(positions[rid] for rid, gain in pick))
        if best is None or key < best[0]:
            best = (key, total, seq, pick)
    _, total, seq, pick = best
    offsets = [0] * m
    entries = {}
    for j in sorted(seq):
        rid, g, counts, ds, gain = candidates[j]
        entry = entries.setdefault(rid, {"rule": rid, "saving": 0, "unit_savings": {}})
        entry["saving"] += gain
        for i, q in enumerate(counts):
            for u, d in zip(buckets[i][offsets[i] : offsets[i] + q], ds[i]):
                entry["unit_savings"][u["id"]] = d
            offsets[i] += q
    for entry in entries.values():
        entry["units"] = sorted(entry["unit_savings"])
        entry["unit_savings"] = dict(sorted(entry["unit_savings"].items()))
    return {
        "saving": total,
        "seq": list(entries.values()),
        "order": pick,
        "applicable": applicable,
    }


def best_orders(orders, base, blocked, saving):
    """Explicit stackable order rules compound in canonical priority order.
    Unmarked rules retain legacy single-order-discount policy.
    """
    if not any(r.get("stackable", False) for r in orders):
        best = ()
        maximum = 0
        for r in orders:
            if r.get("exclusive_group") in blocked:
                continue
            d = saving(r, base)
            if d > maximum:
                best = ((r["id"], d),)
                maximum = d
        return best

    @lru_cache(None)
    def dp(i, net, groups, used, solo):
        if i == len(orders) or net == 0:
            return (0, ())
        r = orders[i]
        g = r.get("exclusive_group")
        stack = r.get("stackable", False)
        best = dp(i + 1, net, groups, used, solo)
        d = saving(r, net)
        if d and g not in groups and not solo and (stack or not used):
            tail, seq = dp(
                i + 1,
                net - d,
                groups | ({g} if g is not None else set()),
                True,
                not stack,
            )
            alt = (d + tail, ((r["id"], d),) + seq)
            if alt[0] >= best[0]:
                best = alt
        return best

    return dp(0, base, frozenset(blocked), False, False)[1]
