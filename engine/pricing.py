"""Step 1: best-price stacking for a cart (pure function, no I/O).

All money is integer minor units (e.g. cents). A cart line expands into
single units ("shirt#1", "shirt#2") because each unit may be used by at
most ONE promotion.

Search: rules are tried in every possible order (DFS), each rule used at
most once, each applying to the units still free. The order that gives
the lowest total wins. This is exact, and it beats greedy because
"apply the biggest saving first" can consume units another rule needed.
Exclusivity: rules sharing an "exclusive_group" can never both be applied.
Cost: O(n!) in the number of *matching* rules -> fine for step 1, to be
replaced by pruning / branch-and-bound in a later step.
"""

# ---------- helpers ----------

def _expand(cart):
    units = []
    for line in cart["lines"]:
        for i in range(1, line["qty"] + 1):
            units.append({"id": f'{line["sku"]}#{i}', "sku": line["sku"],
                          "category": line.get("category"), "price": line["price"]})
    return units


def _matches(unit, target):
    if "sku" in target:
        return unit["sku"] == target["sku"]
    if "category" in target:
        return unit["category"] == target["category"]
    return False


def _apply_rule(rule, free):
    """Return (saving, {unit_id: discount}) or None if the rule does nothing."""
    t = rule["type"]
    disc = {}
    if t in ("percent_off", "fixed_off"):
        for u in free:
            if _matches(u, rule["target"]):
                d = u["price"] * rule["percent"] // 100 if t == "percent_off" \
                    else min(rule["amount"], u["price"])
                if d > 0:
                    disc[u["id"]] = d
    elif t == "buy_x_get_y":
        bs, bq = rule["buy"]["sku"], rule["buy"]["qty"]
        gs, gq = rule["get"]["sku"], rule["get"]["qty"]
        pct = rule.get("get_percent", 100)
        key = lambda u: (u["price"], u["id"])
        if bs == gs:                      # e.g. buy 2 get 1 of the same item
            pool = sorted((u for u in free if u["sku"] == bs), key=key)
            groups = len(pool) // (bq + gq)
            gets = pool[: groups * gq]                      # cheapest are free
            buys = pool[groups * gq: groups * (gq + bq)]
        else:
            buy_pool = sorted((u for u in free if u["sku"] == bs), key=key)
            get_pool = sorted((u for u in free if u["sku"] == gs), key=key)
            groups = min(len(buy_pool) // bq, len(get_pool) // gq)
            gets, buys = get_pool[: groups * gq], buy_pool[: groups * bq]
        if groups == 0:
            return None
        used = {u["id"]: 0 for u in buys}               # buy units consumed
        for u in gets:
            used[u["id"]] = u["price"] * pct // 100
        saving = sum(used.values())
        return (saving, used) if saving > 0 else None
    else:
        raise ValueError(f"unknown rule type: {t}")
    return (sum(disc.values()), disc) if disc else None


# ---------- the one public function ----------

def price_cart(cart, rules, version=1):
    units = _expand(cart)
    subtotal = sum(u["price"] for u in units)
    # deterministic rule order: higher priority first, then lower id
    ordered = sorted(rules, key=lambda r: (-r.get("priority", 0), r["id"]))

    best = {"saving": 0, "seq": []}
    seen = set()

    group_of = {r["id"]: r.get("exclusive_group") for r in rules}

    def dfs(free, used_rules, seq, saving):
        state = (frozenset(u["id"] for u in free), used_rules, saving)
        if state in seen:
            return
        seen.add(state)
        if saving > best["saving"]:          # strict ">" => first found wins ties
            best["saving"], best["seq"] = saving, list(seq)
        for r in ordered:
            if r["id"] in used_rules:
                continue
            g = r.get("exclusive_group")        # one rule per exclusivity group
            if g is not None and any(group_of[u] == g for u in used_rules):
                continue
            res = _apply_rule(r, free)
            if res is None:
                continue
            gain, used = res
            rest = [u for u in free if u["id"] not in used]
            seq.append({"rule": r["id"], "units": sorted(used), "saving": gain})
            dfs(rest, used_rules | {r["id"]}, seq, saving + gain)
            seq.pop()

    dfs(units, frozenset(), [], 0)

    applied_ids = {a["rule"] for a in best["seq"]}
    rejected = []
    for r in ordered:
        if r["id"] in applied_ids:
            continue
        g = r.get("exclusive_group")
        winner = next((a["rule"] for a in best["seq"]
                       if g is not None and group_of[a["rule"]] == g), None)
        if _apply_rule(r, units) is None:
            reason = "not_applicable"
        elif winner is not None:
            reason = f"exclusive_with {winner}"
        else:
            reason = "worse_total"
        rejected.append({"rule": r["id"], "reason": reason})

    return {"version": version, "subtotal": subtotal, "discount": best["saving"],
            "total": subtotal - best["saving"],
            "applied": best["seq"], "rejected": rejected}
