"""Brute-force reference pricer for tiny carts. Shares no search code with the engine.

It works on individual units (no classes, no patterns, no DP): it lists every way to
apply every non-stackable rule once, tries every set of disjoint applications that
respects exclusive groups, applies stackable rules unit by unit, tries every
order-level rule, and returns the best total saving. Exponential by design, so it is
only used on carts of a few units, where it is obviously correct.
"""
from itertools import combinations

from engine.spread import spread_discount


def _matches(unit, selector):
    if "sku" in selector:
        return unit["sku"] == selector["sku"]
    return unit["category"] == selector["category"]


def _units(cart):
    return [{"sku": line["sku"], "category": line.get("category"), "price": line["price"]}
            for line in cart["lines"] for _ in range(line.get("qty", 1))]


def _applications(rule, units):
    """Every single application of `rule`: {unit index: base discount}."""
    kind, n = rule["type"], len(units)
    if kind in ("percent_off", "fixed_off"):
        return [{i: (u["price"] * rule["percent"] // 100 if kind == "percent_off"
                     else min(rule["amount"], u["price"]))}
                for i, u in enumerate(units) if _matches(u, rule["target"])]
    if kind == "buy_x_get_y":
        buy, get, pct = rule["buy"], rule["get"], rule.get("get_percent", 100)
        out = []
        if {k: v for k, v in buy.items() if k != "qty"} == {k: v for k, v in get.items() if k != "qty"}:
            for group in combinations(range(n), buy.get("qty", 1) + get.get("qty", 1)):
                if all(_matches(units[i], buy) for i in group):
                    g = get.get("qty", 1)
                    cutoff = sorted(units[i]["price"] for i in group)[g - 1]
                    cheaper = [i for i in group if units[i]["price"] < cutoff]
                    tied = [i for i in group if units[i]["price"] == cutoff]
                    for pick in combinations(tied, g - len(cheaper)):
                        free = set(cheaper) | set(pick)
                        out.append({i: units[i]["price"] * pct // 100 if i in free else 0 for i in group})
            return out
        for buys in combinations(range(n), buy.get("qty", 1)):
            if all(_matches(units[i], buy) for i in buys):
                rest = [i for i in range(n) if i not in buys]
                for gets in combinations(rest, get.get("qty", 1)):
                    if all(_matches(units[i], get) for i in gets):
                        out.append({**{i: 0 for i in buys}, **{i: units[i]["price"] * pct // 100 for i in gets}})
        return out
    # bundle_price: fill every slot with distinct matching units
    out = []

    def fill(slot, used):
        if slot == len(rule["items"]):
            chosen = sorted(used, key=lambda i: (units[i]["sku"], units[i]["category"] or "", units[i]["price"]))
            prices = [units[i]["price"] for i in chosen]
            if sum(prices) > rule["price"]:
                out.append(dict(zip(chosen, spread_discount(sum(prices) - rule["price"], prices))))
            return
        item = rule["items"][slot]
        free = [i for i in range(n) if i not in used and _matches(units[i], item)]
        for combo in combinations(free, item.get("qty", 1)):
            fill(slot + 1, used | set(combo))

    fill(0, frozenset())
    return out


def greedy_saving(cart, rules):
    """The naive baseline: keep taking the single application with the largest saving
    that still fits, then add the best order rule that still qualifies. Used to show
    which golden carts defeat greedy."""
    units = _units(cart)
    value = sum(u["price"] for u in units)
    apps = [(r, a) for r in rules if r["type"] != "spend_threshold" for a in _applications(r, units)]
    used, owners = set(), {}
    while True:
        fits = [(sum(a.values()), r, a) for r, a in apps if used.isdisjoint(a) and sum(a.values()) > 0
                and owners.get(r.get("exclusive_group"), r["id"]) == r["id"]]
        if not fits:
            break
        saving, rule, app = max(fits, key=lambda x: x[0])
        used |= set(app)
        if rule.get("exclusive_group"):
            owners[rule["exclusive_group"]] = rule["id"]
        value -= saving
    order = [min(value * r["percent"] // 100 if "percent" in r else r["amount"], value) for r in rules
             if r["type"] == "spend_threshold" and value >= r["min_spend"] and r.get("exclusive_group") not in owners]
    return sum(u["price"] for u in units) - value + max(order, default=0)


def best_saving(cart, rules):
    """The largest total saving any valid combination of promotions can give."""
    units = _units(cart)
    subtotal = sum(u["price"] for u in units)
    overlays = sorted((r for r in rules if r.get("stackable")), key=lambda r: (-r.get("priority", 0), r["id"]))
    orders = [r for r in rules if r["type"] == "spend_threshold"]
    apps = [(r, a) for r in rules if r["type"] != "spend_threshold" and not r.get("stackable")
            for a in _applications(r, units)]

    def unit_saving(i, base):
        remaining, total = units[i]["price"] - base, base
        for o in overlays:
            if _matches(units[i], o["target"]):
                d = remaining * o["percent"] // 100 if o["type"] == "percent_off" else min(o["amount"], remaining)
                total, remaining = total + d, remaining - d
        return total

    best = 0

    def search(k, used, owners, base):
        nonlocal best
        if k == len(apps):
            items = sum(unit_saving(i, base.get(i, 0)) for i in range(len(units)))
            best = max(best, items)
            for r in orders:
                value = subtotal - items
                if r.get("exclusive_group") in owners or value < r["min_spend"]:
                    continue
                reward = value * r["percent"] // 100 if "percent" in r else r["amount"]
                best = max(best, items + min(reward, value))
            return
        search(k + 1, used, owners, base)                       # application k not used
        rule, app = apps[k]
        group = rule.get("exclusive_group")
        if used.isdisjoint(app) and (group is None or owners.get(group, rule["id"]) == rule["id"]):
            search(k + 1, used | set(app), {**owners, **({group: rule["id"]} if group else {})},
                   {**base, **app})

    search(0, frozenset(), {}, {})
    return best
