"""price_cart: the one public pricing function. Pure: no I/O, no clock, no randomness.

  1. Validate the cart; select the relevant rules through the compiled index;
     drop rules this customer may not use (once per 30 days, Nth visit).
  2. Build unit classes, stackable effects and patterns (engine/candidates.py).
  3. Search (engine/search.py): the best item-level selection with no order
     discount; then, for every order-level rule the cart can reach, the best item
     selection that still qualifies for it (item savings capped so its spend
     threshold holds, its exclusive group left to it). Keep the lowest total; ties
     go to the better tie-break vector (more uses of higher-priority rules).
  4. Assign concrete units, apply stackable rules, spread the order discount over
     lines (largest remainder, exact), and explain every rule in the trace.

Policy (see DESIGN.md): a unit carries at most one non-stackable item promotion;
stackable item rules apply on top of it. Order-level promotions apply to the value left after item
promotions: at most one non-stackable one (the best), plus any stackable ones (one per exclusive group),
each checked against that value and applied in canonical rule order, each on what the earlier ones left.
"""
import itertools

from .candidates import (MAX_FILLS_PER_RULE, PATTERN_WORK, ByPrice, Stacking, build_classes, rule_bound, rule_patterns,
                         selector_index, stack_discounts)
from .index import RuleIndex
from .rules import normalize_cart
from .search import Budget, BudgetExceeded, Search, add_count, better
from .spread import spread_discount

ENGINE_VERSION = "2.1"
MAX_GROUP_COMBOS = 512       # combinations of exclusive-group choices tried among stackable order rules
RANK_BY_BOUND = True          # spend the pattern budget best-first (False: rule-priority order)


def order_saving(rule, remaining):
    """What an order-level rule takes off `remaining` (percent of it, or the fixed amount, never more)."""
    saving = remaining * rule["percent"] // 100 if "percent" in rule else rule["amount"]
    return min(saving, remaining)


def order_reward(rule, base):
    """Saving of an order-level rule alone on an order worth `base` (0 below its threshold)."""
    return 0 if base < rule["min_spend"] else order_saving(rule, base)


def price_cart(cart, rules, blocked=None, *, full_trace=False, budget=None):
    """Price `cart` under `rules` (a compiled RuleIndex, or a list of rule dicts).

    blocked: {rule id: reason} for conditioned rules this customer may not use, as
             computed by engine.eligibility.blocked_rules. None means "no customer
             context", so every conditioned rule is blocked (fail safe).
    full_trace: also list rules that matched nothing in the cart (normally only
             counted, so a 500-rule version gives a short trace).
    """
    index = rules if isinstance(rules, RuleIndex) else RuleIndex(rules)
    if blocked is None:
        blocked = {r["id"]: "customer_not_eligible: no customer on the quote" for r in index.conditioned}
    lines = normalize_cart(cart)
    subtotal = sum(line["price"] * line["qty"] for line in lines)
    classes = build_classes(lines)

    relevant = [pos for pos in index.select(lines) if index.rules[pos]["id"] not in blocked]
    stacking = Stacking(classes, [index.rules[pos] for pos in relevant if index.rules[pos]["stackable"]])
    by_selector = selector_index(classes)
    pool, by_price = by_selector, ByPrice(by_selector)
    patterns, complete, fills_left = [], True, PATTERN_WORK
    item_rules = [pos for pos in relevant if not index.rules[pos]["stackable"]]
    # Percent/fixed rules build at most one pattern per class: always cheap, never counted.
    # Bundles and buy-X-get-Y enumerate combinations and share the work budget; the budget goes
    # first to the rules that can save the most on this cart (best-first), ties by rule position,
    # so a low-value rule early in priority order cannot starve a valuable one.
    cheap = [pos for pos in item_rules if index.rules[pos]["type"] in ("percent_off", "fixed_off")]
    heavy = [pos for pos in item_rules if index.rules[pos]["type"] not in ("percent_off", "fixed_off")]
    if RANK_BY_BOUND:
        heavy.sort(key=lambda pos: (-rule_bound(index.rules[pos], by_selector), pos))
    for pos in cheap + heavy:
        found, ok, used = rule_patterns(index.rules[pos], pos, classes, pool, stacking,
                                        min(MAX_FILLS_PER_RULE, fills_left),
                                        None if pool is by_price else by_price)
        patterns += found
        complete = complete and ok
        fills_left -= used
        if not ok:
            pool = by_price
    patterns.sort(key=lambda p: p.rule_pos)         # canonical order, whatever order they were built in

    option, optimal = _best_option(index, patterns, classes, stacking, subtotal, blocked, Budget(budget))
    result = _build_result(index, lines, classes, stacking, option, subtotal)
    result["rejected"], result["not_applicable_count"] = _rejections(
        index, result["applied"], relevant, {p.rule_id for p in patterns}, blocked, subtotal, full_trace)
    result["optimal"] = complete and optimal
    return result


def _best_option(index, patterns, classes, stacking, subtotal, blocked, budget):
    """Choose the item selection and the order-level rules. Returns
    ((total saving, tie-break vector, order plan, selection), optimal), where the order plan is
    [(rule position, rule, saving)] in canonical order."""
    searches = {}

    def search(excluded_group):
        if excluded_group not in searches:
            kept = [p for p in patterns if excluded_group is None or p.group != excluded_group]
            searches[excluded_group] = Search(classes, kept, budget)
        return searches[excluded_group]

    rules = index.rules
    item_groups = {p.group for p in patterns if p.group is not None}
    extras = [pos for pos in index.order_rules
              if rules[pos]["stackable"] and rules[pos]["id"] not in blocked]    # stackable order rules, canonical
    singles = [pos for pos in index.order_rules
               if not rules[pos]["stackable"] and rules[pos]["id"] not in blocked]   # at most one of these applies

    def order_plan(driver, base):
        """The order-level rules that apply on an order worth `base`: the driver (a rule the item search was
        capped or restricted for, or None) plus every stackable rule that qualifies. A stackable rule whose
        exclusive group an item rule could use stays out unless it is the driver (that case gets its own
        search); of one group only the largest saving applies. Each takes its share of what the rules before
        it left, in canonical order. Returns [(position, rule, saving)]."""
        taken = {rules[driver]["exclusive_group"]} - {None} if driver is not None else set()
        free, grouped = [], {}
        for pos in extras:
            rule, group = rules[pos], rules[pos]["exclusive_group"]
            if pos == driver or base < rule["min_spend"] or group in taken or group in item_groups and group is not None:
                continue
            if group is None:
                free.append(pos)
            elif order_saving(rule, base) > 0:
                grouped.setdefault(group, []).append(pos)
        # Which rule of a group is best depends on what the rules before it left (a percent rule shrinks
        # after a big discount, a fixed one does not), so try every combination, at most MAX_GROUP_COMBOS
        # (then each group keeps its largest standalone saving).
        options = [grouped[g] + [None] for g in sorted(grouped)]      # None: leave the group to the non-stackable rule
        combos = 1
        for o in options:
            combos *= len(o)
        if combos > MAX_GROUP_COMBOS:
            options = [[max(o[:-1], key=lambda pos: (order_saving(rules[pos], base), -pos))] for o in options]
        # The one non-stackable order rule: the driver if it is one, else (when the driver is a stackable rule
        # or none) the best of those that qualify, tried one by one.
        if driver is not None and not rules[driver]["stackable"]:
            single_choices = [driver]
        else:
            single_choices = [None] + [pos for pos in (singles if extras else ()) if pos != driver and base >= rules[pos]["min_spend"]
                                       and rules[pos]["exclusive_group"] not in taken
                                       and (rules[pos]["exclusive_group"] is None or rules[pos]["exclusive_group"] not in item_groups)]
        best_plan, best_total = [], -1
        for single, pick in itertools.product(single_choices, itertools.product(*options)):
            group = rules[single]["exclusive_group"] if single is not None else None
            pick = [pos for pos in pick if pos is not None]
            if group is not None and any(rules[pos]["exclusive_group"] == group for pos in pick):
                continue                                   # one rule per exclusive group
            members = sorted(free + list(pick) + ([driver] if driver is not None else [])
                             + ([single] if single is not None and single != driver else []))
            plan, remaining = [], base
            for pos in members:
                rule = rules[pos]
                saving = order_saving(rule, remaining) if base >= rule["min_spend"] else 0
                if saving > 0:
                    plan.append((pos, rule, saving))
                    remaining -= saving
            if base - remaining > best_total:         # equal: the first combination, i.e. the earlier rules
                best_plan, best_total = plan, base - remaining
        return best_plan

    candidates = []     # (total saving, driver position or None, build() -> item Selection, order plan)

    def offer(driver, item_saving, build):
        plan = order_plan(driver, subtotal - stacking.baseline - item_saving)
        if driver is None or any(pos == driver for pos, _, _ in plan):
            candidates.append((stacking.baseline + item_saving + sum(s for _, _, s in plan), driver, build, plan))

    plain = search(None).best()
    optimal = plain.optimal
    offer(None, plain.saving, lambda: plain)
    # Most an order-level rule other than the driver can add (an upper bound used only to skip options).
    room = subtotal - stacking.baseline
    top_in_group, extra_bound = {}, 0
    for pos in extras:
        rule = rules[pos]
        if rule["min_spend"] <= room:
            reward = order_saving(rule, room)
            if rule["exclusive_group"] is None:
                extra_bound += reward
            else:
                top_in_group[rule["exclusive_group"]] = max(top_in_group.get(rule["exclusive_group"], 0), reward)
    extra_bound += sum(top_in_group.values())
    if extras:      # a capped option driven by a stackable rule can also carry one non-stackable rule
        extra_bound += max((order_reward(rules[pos], room) for pos in singles), default=0)

    binding = {}                    # excluded group -> [(position, rule, cap)] needing a capped search
    without = {}                    # group -> best item selection that leaves the group to an order rule
    for pos in index.order_rules:
        rule = rules[pos]
        cap = subtotal - rule["min_spend"] - stacking.baseline   # most item saving that keeps it
        if rule["id"] in blocked or cap < 0:
            continue
        group = rule["exclusive_group"]
        selection = plain
        if group is not None and plain.uses_group(group):
            if group not in without:                             # only the components using it change
                without[group] = search(None).best_excluding(group)
            selection = without[group]
            optimal = optimal and selection.optimal
        if selection.saving <= cap:
            offer(pos, selection.saving, lambda s=selection: s)
        else:
            binding.setdefault(group, []).append((pos, rule, cap))
    # A capped option can total at most baseline + cap + its reward at exactly min_spend (+ what the other
    # order rules can add): the total only grows with the item saving, which the cap bounds. Options whose
    # bound cannot even tie the best total already known are skipped without searching. Exact.
    known = max(c[0] for c in candidates)
    for group, wanted in binding.items():                        # give up item savings to qualify
        wanted = [(pos, rule, cap) for pos, rule, cap in wanted
                  if stacking.baseline + cap + order_reward(rule, rule["min_spend"]) + extra_bound >= known]
        if not wanted:
            continue
        capped = search(group)
        try:
            savings = capped.savings_under([cap for _, _, cap in wanted])
            builders = [lambda t=t, capped=capped: capped.selection_under(t) for t in savings]   # bind: `capped` changes per group
        except BudgetExceeded:
            fallbacks = [capped.fallback_under(cap) for _, _, cap in wanted]
            savings, builders = [f.saving for f in fallbacks], [lambda f=f: f for f in fallbacks]
            optimal = optimal and all(f.optimal for f in fallbacks)
        for (pos, rule, _), saving, build in zip(wanted, savings, builders):
            offer(pos, saving, build)

    # Lowest total wins; equal totals go to the better tie-break vector. Selections are
    # only built for these finalists (rebuilding a capped selection costs a walk).
    top = max(c[0] for c in candidates)
    best = None
    for total, driver, build, plan in candidates:
        if total == top:
            selection = build()
            vector = selection.vector
            for pos, _, _ in plan:
                vector = add_count(vector, pos, 1)
            if best is None or better(vector, best[1]):  # pylint: disable=unsubscriptable-object
                best = (total, vector, plan, selection)
    return best, optimal


def _build_result(index, lines, classes, stacking, option, subtotal):
    _, _, plan, selection = option
    # Concrete units for each base application: patterns in canonical order take the
    # next free units of each class (all units of a class have the same price).
    base, next_free = {}, [0] * len(classes)
    for pattern, times in selection.applications:
        for _ in range(times):
            for c, discounts in pattern.discounts:
                for d in discounts:
                    base[classes[c].unit_ids[next_free[c]]] = (pattern.rule_id, d)
                    next_free[c] += 1

    entries, line_item = {}, [0] * len(lines)

    def record(rule_id, unit, discount):
        entry = entries.setdefault(rule_id, {"rule": rule_id, "level": "item", "units": [],
                                             "saving": 0, "unit_savings": {}})
        entry["units"].append(unit)
        entry["saving"] += discount
        entry["unit_savings"][unit] = discount

    for cls in classes:
        overlays = stacking.by_class[cls.index]
        for unit, line_no in zip(cls.unit_ids, cls.unit_lines):
            rule_id, d = base.get(unit, (None, 0))
            if rule_id is not None:
                record(rule_id, unit, d)
            extra = stack_discounts(cls.price, d, overlays)
            for overlay, e in zip(overlays, extra):
                if e > 0:
                    record(overlay["id"], unit, e)
            line_item[line_no] += d + sum(extra)

    def order(rule_id):   # base promotions, then stackable ones, each in canonical order
        pos = index.position[rule_id]
        return (index.rules[pos]["stackable"], pos)

    applied = [entries[r] for r in sorted(entries, key=order)]
    line_discounts = list(line_item)
    net = [line["price"] * line["qty"] - d for line, d in zip(lines, line_item)]
    for pos, rule, saving in plan:           # each order rule is spread over what the lines still cost
        shares = spread_discount(saving, net)
        net = [n - share for n, share in zip(net, shares)]
        line_discounts = [a + b for a, b in zip(line_discounts, shares)]
        applied.append({"rule": rule["id"], "level": "order", "saving": saving, "line_shares": shares})
    discount = sum(line_discounts)
    return {"version": index.version, "engine": ENGINE_VERSION, "subtotal": subtotal,
            "discount": discount, "total": subtotal - discount,
            "line_discounts": line_discounts, "applied": applied}


def _rejections(index, applied, relevant, with_patterns, blocked, subtotal, full_trace):
    """Why each rule that did not apply was rejected. Returns (rejected, not_applicable_count)."""
    applied_ids = {a["rule"] for a in applied}
    owner = {}
    for a in applied:
        group = index.rules[index.position[a["rule"]]]["exclusive_group"]
        if group is not None:
            owner[group] = a["rule"]
    relevant_ids = {index.rules[pos]["id"] for pos in relevant}
    if full_trace:
        listed = range(len(index.rules))
    else:   # item rules that matched nothing in the cart are counted, not listed
        listed = sorted(set(relevant) | set(index.order_rules)
                        | {index.position[r] for r in blocked if r in index.position})
    rejected = []
    for pos in listed:
        rule = index.rules[pos]
        rid, group = rule["id"], rule["exclusive_group"]
        if rid in applied_ids:
            continue
        if rid in blocked:
            reason = blocked[rid]
        elif rule["type"] == "spend_threshold":
            reason = ("threshold_not_met" if rule["min_spend"] > subtotal
                      else f"exclusive_with {owner[group]}" if group in owner else "worse_total")
        elif rid not in relevant_ids or rule["stackable"] or rid not in with_patterns:
            reason = "not_applicable"
        elif group in owner:
            reason = f"exclusive_with {owner[group]}"
        else:
            reason = "worse_total"
        rejected.append({"rule": rid, "reason": reason})
    return rejected, len(index.rules) - len(applied_ids) - len(rejected)
