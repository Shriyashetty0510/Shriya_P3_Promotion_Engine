"""Best-price stacking for a cart (pure function, no I/O).

All money is integer minor units (e.g. cents). A cart line expands into
single units ("shirt#1", "shirt#2") because each unit may be used by at
most ONE item-level promotion.

Two kinds of rules:
  * item-level  (percent_off, fixed_off, buy_x_get_y, bundle_price): consume cart units.
  * order-level (spend_threshold): applies to the order value AFTER item-level
    promotions, consumes no units, and is spread across lines (engine.spread).

Search: quantity-compressed candidate packing, canonical remaining-capacity DP,
component decomposition and safe branch bounds. Partial applications are allowed.
Order rules use the post-item subtotal; explicit stackable rules compound in priority order.
Rule index (step 5a): `rules` may be a compiled `RuleIndex` (built once per published
rule set). Only rules that can possibly affect this cart enter the search; the rest are
traced as not_applicable / threshold_not_met without being evaluated.
Search uses conflict components and exact state memoization (step 5b).
"""

from .spread import spread_discount
from .index import RuleIndex, ORDER_LEVEL

# ---------- helpers ----------


def _expand(cart):
    units = []
    counts = {}
    for li, line in enumerate(cart["lines"]):
        for i in range(1, line["qty"] + 1):
            sku = line["sku"]
            counts[sku] = counts.get(sku, 0) + 1
            units.append(
                {
                    "id": f"{sku}#{counts[sku]}",
                    "sku": line["sku"],
                    "line": li,
                    "category": line.get("category"),
                    "price": line["price"],
                }
            )
    return units


def _matches(unit, target):
    if "sku" in target:
        return unit["sku"] == target["sku"]
    if "category" in target:
        return unit["category"] == target["category"]
    return False


def _bundle(rule, free):
    """bundle_price: N units for a fixed price. Uses the most expensive free units
    of each sku first (largest saving); stops when a further bundle would not save."""
    items = rule["items"]
    if len({i["sku"] for i in items}) != len(items) or rule["price"] < 0:
        raise ValueError(f'bad bundle rule {rule["id"]}')
    pools = [
        sorted(
            (u for u in free if u["sku"] == i["sku"]),
            key=lambda u: (-u["price"], u["id"]),
        )
        for i in items
    ]
    n = min(len(p) // i["qty"] for p, i in zip(pools, items))
    used = {}
    for k in range(n):
        group = []
        for p, i in zip(pools, items):
            group += p[k * i["qty"] : (k + 1) * i["qty"]]
        saving = sum(u["price"] for u in group) - rule["price"]
        if saving <= 0:
            break
        # spread the bundle saving over its units without losing a cent
        for u, d in zip(group, spread_discount(saving, [u["price"] for u in group])):
            used[u["id"]] = d
    return (sum(used.values()), used) if sum(used.values()) > 0 else None


def _apply_rule(rule, free):
    """Item-level rule. Return (saving, {unit_id: discount}) or None if it does nothing."""
    t = rule["type"]
    disc = {}
    if t in ("percent_off", "fixed_off"):
        for u in free:
            if _matches(u, rule["target"]):
                d = (
                    u["price"] * rule["percent"] // 100
                    if t == "percent_off"
                    else min(rule["amount"], u["price"])
                )
                if d > 0:
                    disc[u["id"]] = d
    elif t == "buy_x_get_y":
        bs, bq = rule["buy"]["sku"], rule["buy"]["qty"]
        gs, gq = rule["get"]["sku"], rule["get"]["qty"]
        pct = rule.get("get_percent", 100)
        key = lambda u: (u["price"], u["id"])
        if bs == gs:  # e.g. buy 2 get 1 of the same item
            pool = sorted((u for u in free if u["sku"] == bs), key=key)
            groups = len(pool) // (bq + gq)
            gets = pool[: groups * gq]  # cheapest are free
            buys = pool[groups * gq : groups * (gq + bq)]
        else:
            buy_pool = sorted((u for u in free if u["sku"] == bs), key=key)
            get_pool = sorted((u for u in free if u["sku"] == gs), key=key)
            groups = min(len(buy_pool) // bq, len(get_pool) // gq)
            gets, buys = get_pool[: groups * gq], buy_pool[: groups * bq]
        if groups == 0:
            return None
        used = {u["id"]: 0 for u in buys}  # buy units consumed
        for u in gets:
            used[u["id"]] = u["price"] * pct // 100
        saving = sum(used.values())
        return (saving, used) if saving > 0 else None
    elif t == "bundle_price":
        return _bundle(rule, free)
    else:
        raise ValueError(f"unknown rule type: {t}")
    return (sum(disc.values()), disc) if disc else None


def _order_saving(rule, base):
    """Order-level rule on the post-item-promotion order value `base`. 0 if not eligible."""
    if rule["type"] != "spend_threshold":
        raise ValueError(f'unknown order rule type: {rule["type"]}')
    if base < rule["min_spend"]:
        return 0
    s = base * rule["percent"] // 100 if "percent" in rule else rule["amount"]
    return max(0, min(s, base))


# ---------- the one public function ----------


def price_cart(cart, rules, version=None, trace_irrelevant=True):
    """`rules`: a list of rule dicts or a compiled RuleIndex. `version` defaults to the
    index's version (1 for a plain list). trace_irrelevant=False leaves rules the index
    ruled out of `rejected` (shorter trace at 500 rules)."""
    idx = rules if isinstance(rules, RuleIndex) else RuleIndex(rules)
    if version is None:
        version = idx.version if isinstance(rules, RuleIndex) else 1
    units = _expand(cart)
    subtotal = sum(u["price"] for u in units)
    ordered = idx.rules  # deterministic: priority desc, then rule id
    item_rules, order_rules, relevant = idx.select(cart)
    group_of = {r["id"]: r.get("exclusive_group") for r in ordered}

    # Partition rules by all potentially affected units and exclusivity groups.
    # Independent components commute; retain each attainable saving because a
    # spend threshold can make a smaller item saving preferable.
    from .optimizer import solve_components

    best = solve_components(
        units, item_rules, order_rules, subtotal, _apply_rule, _order_saving, idx.pos
    )

    # ---- per-line discounts: item savings, then the order-level discount spread ----
    line_of = {u["id"]: u["line"] for u in units}
    n_lines = len(cart["lines"])
    line_item = [0] * n_lines
    for a in best["seq"]:
        for uid, d in a["unit_savings"].items():
            line_item[line_of[uid]] += d
    line_net = [
        l["price"] * l["qty"] - line_item[i] for i, l in enumerate(cart["lines"])
    ]
    applied = list(best["seq"])
    line_discounts = list(line_item)
    for rid, osave in best["order"]:
        shares = spread_discount(osave, line_net)
        applied.append(
            {
                "rule": rid,
                "units": [],
                "saving": osave,
                "level": "order",
                "line_shares": shares,
            }
        )
        line_discounts = [a + b for a, b in zip(line_discounts, shares)]
        line_net = [a - b for a, b in zip(line_net, shares)]

    applied_ids = {a["rule"] for a in applied}
    final_base = subtotal - sum(a["saving"] for a in best["seq"])
    rejected = []
    for r in ordered:
        if r["id"] in applied_ids:
            continue
        if r["id"] not in relevant:  # ruled out by the index: same reason as before
            if trace_irrelevant:
                rejected.append(
                    {
                        "rule": r["id"],
                        "reason": (
                            "threshold_not_met"
                            if r["type"] in ORDER_LEVEL
                            else "not_applicable"
                        ),
                    }
                )
            continue
        g = r.get("exclusive_group")
        winner = next(
            (a["rule"] for a in applied if g is not None and group_of[a["rule"]] == g),
            None,
        )
        if r["type"] in ORDER_LEVEL:
            if _order_saving(r, subtotal) == 0:
                reason = "threshold_not_met"
            elif winner is not None:
                reason = f"exclusive_with {winner}"
            elif _order_saving(r, final_base) == 0:
                reason = "threshold_not_met"
            else:
                reason = "worse_total"
        elif r["id"] not in best["applicable"]:
            reason = "not_applicable"
        elif winner is not None:
            reason = f"exclusive_with {winner}"
        else:
            reason = "worse_total"
        rejected.append({"rule": r["id"], "reason": reason})

    return {
        "version": version,
        "subtotal": subtotal,
        "discount": best["saving"],
        "total": subtotal - best["saving"],
        "applied": applied,
        "line_discounts": line_discounts,
        "rejected": rejected,
    }
