"""A compiled, immutable rule set: one per published version, built once per process.

`select(lines)` returns only the item rules that can possibly change the price of a
cart, using an inverted index on sku/category plus a minimum-quantity check, so a
500-rule version prices a 30-line cart by looking at a handful of rules. Every
filter is a necessary condition for a rule to apply, so the index changes the
amount of work, never the answer (tests/test_engine_properties.py checks this).
"""
from .rules import ORDER_TYPES, normalize_rules


def canonical_order(rule):
    """Global rule order: higher priority first, then lower rule id. Used for every tie-break."""
    return (-rule["priority"], rule["id"])


def selector_key(selector):
    return ("sku", selector["sku"]) if "sku" in selector else ("category", selector["category"])


def requirements(rule):
    """{(kind, value): units} the cart must hold before an item rule can do anything."""
    if rule["type"] in ("percent_off", "fixed_off"):
        slots = [{**rule["target"], "qty": 1}]
    elif rule["type"] == "buy_x_get_y":
        slots = [rule["buy"], rule["get"]]
    else:
        slots = rule["items"]
    need = {}
    for slot in slots:
        key = selector_key(slot)
        need[key] = need.get(key, 0) + slot["qty"]
    return need


class RuleIndex:
    def __init__(self, rules, version=1):
        self.version = version
        self.rules = sorted(normalize_rules(rules), key=canonical_order)
        self.position = {rule["id"]: pos for pos, rule in enumerate(self.rules)}
        self.order_rules = [pos for pos, r in enumerate(self.rules) if r["type"] in ORDER_TYPES]
        self.conditioned = [r for r in self.rules if r["condition"] is not None]
        self._need = {}      # item rule position -> requirements
        self._by_key = {}    # ("sku"|"category", value) -> item rule positions
        for pos, rule in enumerate(self.rules):
            if rule["type"] in ORDER_TYPES:
                continue
            self._need[pos] = requirements(rule)
            for key in self._need[pos]:
                self._by_key.setdefault(key, []).append(pos)

    def select(self, lines):
        """Positions (canonical order) of the item rules that might apply to these lines."""
        have = {}
        for line in lines:
            for key in (("sku", line["sku"]), ("category", line["category"])):
                if key[1] is not None:
                    have[key] = have.get(key, 0) + line["qty"]
        candidates = set()
        for key in have:
            candidates.update(self._by_key.get(key, ()))
        return sorted(pos for pos in candidates
                      if all(have.get(key, 0) >= qty for key, qty in self._need[pos].items()))
