"""Step 5 (first half): compile rules once, evaluate only the relevant ones.

`RuleIndex(rules, version)` is built when a rule set is published (not per quote)
and is immutable afterwards, so replicas can share it safely and pricing never
touches the database.

For one cart, `select(cart)` returns the rules that COULD change the price:
  * item rules  -> inverted index on the sku / category they need, plus a
                   minimum-quantity check (buy 2 get 1 needs 3 units, a bundle
                   needs every item in its quantity);
  * order rules -> `spend_threshold` is dropped when min_spend > cart subtotal
                   (item promotions can only lower the value, never raise it).
Every filter is a NECESSARY condition, so pruning never changes the answer.
The selection keeps the global order (priority desc, rule id asc), so the
deterministic tie-break is unchanged. With prune=False everything is selected
(used by tests as the reference).
"""
from bisect import bisect_right

ORDER_LEVEL = ("spend_threshold",)
ITEM_TYPES = ("percent_off", "fixed_off", "buy_x_get_y", "bundle_price")


def _requirements(rule):
    """{('sku'|'cat', name): min units} the cart must hold for the rule to do anything,
    or None if it can never match (target without sku/category)."""
    t = rule["type"]
    if t in ("percent_off", "fixed_off"):
        tg = rule["target"]
        if "sku" in tg:
            return {("sku", tg["sku"]): 1}
        if "category" in tg:
            return {("cat", tg["category"]): 1}
        return None
    if t == "buy_x_get_y":
        bs, bq = rule["buy"]["sku"], rule["buy"]["qty"]
        gs, gq = rule["get"]["sku"], rule["get"]["qty"]
        if bs == gs:
            return {("sku", bs): bq + gq}
        return {("sku", bs): bq, ("sku", gs): gq}
    if t == "bundle_price":
        items = rule["items"]
        if len({i["sku"] for i in items}) != len(items) or rule["price"] < 0:
            raise ValueError(f'bad bundle rule {rule["id"]}')
        return {("sku", i["sku"]): i["qty"] for i in items}
    raise ValueError(f"unknown rule type: {t}")


class RuleIndex:
    def __init__(self, rules, version=1, prune=True):
        ids = [r["id"] for r in rules]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate rule id")
        self.version = version
        self.prune = prune
        # global deterministic order: higher priority first, then lower id
        self.rules = sorted(rules, key=lambda r: (-r.get("priority", 0), r["id"]))
        self.pos = {r["id"]: i for i, r in enumerate(self.rules)}
        self._req = {}                  # rule id -> requirements (item rules)
        self._inv = {}                  # key -> [rule position]
        self._order = []                # (min_spend, position) for order rules, sorted
        for i, r in enumerate(self.rules):
            if r["type"] in ORDER_LEVEL:
                if r["type"] != "spend_threshold":
                    raise ValueError(f'unknown order rule type: {r["type"]}')
                self._order.append((r["min_spend"], i))
                continue
            req = _requirements(r)
            self._req[i] = req
            for key in (req or {}):
                self._inv.setdefault(key, []).append(i)
        self._order.sort()
        self._order_min = [m for m, _ in self._order]

    def __len__(self):
        return len(self.rules)

    def select(self, cart):
        """Return (item_rules, order_rules, relevant_ids) for this cart, in global order."""
        if not self.prune:
            item = [r for r in self.rules if r["type"] not in ORDER_LEVEL]
            order = [r for r in self.rules if r["type"] in ORDER_LEVEL]
            return item, order, {r["id"] for r in self.rules}
        qty_sku, qty_cat, subtotal = {}, {}, 0
        for line in cart["lines"]:
            qty_sku[line["sku"]] = qty_sku.get(line["sku"], 0) + line["qty"]
            if line.get("category") is not None:
                qty_cat[line["category"]] = qty_cat.get(line["category"], 0) + line["qty"]
            subtotal += line["price"] * line["qty"]
        have = {("sku", s): q for s, q in qty_sku.items()}
        have.update({("cat", c): q for c, q in qty_cat.items()})
        cand = set()
        for key in have:
            cand.update(self._inv.get(key, ()))
        item_pos = sorted(i for i in cand
                          if all(have.get(k, 0) >= q for k, q in self._req[i].items()))
        k = bisect_right(self._order_min, subtotal)
        order_pos = sorted(i for _, i in self._order[:k])
        item = [self.rules[i] for i in item_pos]
        order = [self.rules[i] for i in order_pos]
        return item, order, {r["id"] for r in item} | {r["id"] for r in order}


def compile_rules(rules, version=1, prune=True):
    return RuleIndex(rules, version, prune)
