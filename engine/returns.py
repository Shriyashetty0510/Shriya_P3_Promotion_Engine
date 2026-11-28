"""Per-unit net prices of a priced order, and what a partial return refunds.

The stored quote already says everything needed (the cart, each item promotion's per-unit
saving, each order-level rule's per-line share), so this is a pure function of the quote:
no change to the pricing result, and old quotes keep replaying identically.

  unit price paid = unit price - its item promotions - its share of every order-level rule
  (an order-level share of a line is spread over that line's units in proportion to what
  they still cost after item promotions, largest remainder, ties to the last unit, so the
  unit nets of a line add up exactly to the line's net).

Claw-back policy: an order-level rule that had a spend threshold is only kept if the units
that stay still reach `min_spend` after item promotions. If a return drops the order below it,
the WHOLE order-level discount of that rule is lost: the customer's refund is reduced by the
share the remaining units had been given. Refunds are cumulative, so the total refunded for an
order is always (what was paid) - (what the remaining units now cost), however the returns
are split, and a fully returned order refunds exactly what was paid.
"""
from .spread import spread_discount


def unit_table(lines, result):
    """One dict per unit in cart order: id, line, price, item discount and {order rule: share}."""
    per_sku, units, by_id = {}, [], {}
    for line_no, line in enumerate(lines):
        for _ in range(line["qty"]):
            per_sku[line["sku"]] = per_sku.get(line["sku"], 0) + 1
            unit = {"id": f'{line["sku"]}#{per_sku[line["sku"]]}', "line": line_no,
                    "price": line["price"], "item": 0, "shares": {}}
            units.append(unit)
            by_id[unit["id"]] = unit
    for entry in result["applied"]:
        if entry["level"] == "item":
            for unit_id, saving in entry["unit_savings"].items():
                by_id[unit_id]["item"] += saving
    by_line = {}
    for unit in units:
        by_line.setdefault(unit["line"], []).append(unit)
    running = {u["id"]: u["price"] - u["item"] for u in units}      # what each unit still costs
    for entry in result["applied"]:
        if entry["level"] != "order":
            continue
        for line_no, line_share in enumerate(entry["line_shares"]):
            members = by_line.get(line_no, [])
            if not members or line_share == 0:
                continue
            for unit, share in zip(members, spread_discount(line_share, [running[u["id"]] for u in members])):
                unit["shares"][entry["rule"]] = share
                running[unit["id"]] -= share
    for unit in units:
        unit["net"] = unit["price"] - unit["item"] - sum(unit["shares"].values())
    return units


def refund_entitlement(units, result, thresholds, returned):
    """Total to refund so far when the units in `returned` (a set of ids) have come back.

    `thresholds` maps each order-level rule id to its min_spend. Returns
    (what was paid) - (what the remaining units cost now)."""
    paid = sum(u["net"] for u in units)
    if not returned:
        return 0
    remaining = [u for u in units if u["id"] not in returned]
    base = sum(u["price"] - u["item"] for u in remaining)                 # value after item promotions
    kept = {rule for rule, min_spend in thresholds.items() if base >= min_spend}
    cost = sum(u["price"] - u["item"] - sum(s for r, s in u["shares"].items() if r in kept)
               for u in remaining)
    return paid - cost
