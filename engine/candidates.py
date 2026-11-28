"""Turn a cart and its relevant rules into the packing problem the search solves.

Unit classes: units with the same (sku, category, price) are interchangeable for
pricing, so the search counts units per class instead of tracking each unit
("quantity compression"). 30 x "coffee" is one class with 30 units, not 30 items.

Patterns: one way to apply one non-stackable item rule ONCE: how many units of
each class it consumes and the base discount each consumed unit gets. A unit can
be in at most one pattern; the search chooses a multiset of patterns.

Stackable rules are not choices: they apply to every unit they match, on top of
the unit's non-stackable promotion (if any), compounding on what is left of the
unit price, in canonical rule order. Their effect on a unit depends only on that
unit's own base discount, so it is folded into each pattern's `gain` and the
search stays an exact packing problem.
"""
from dataclasses import dataclass

from .spread import spread_discount

MAX_FILLS_PER_RULE = 300      # pattern candidates built per rule; exceeding it is reported, never silent
PATTERN_WORK = 800           # pattern candidates built for all rules of one cart (shared best-first, see pricing.py)


@dataclass(frozen=True)
class UnitClass:
    index: int
    sku: str
    category: object      # str or None
    price: int
    unit_ids: tuple       # ("shirt#1", "shirt#2", ...) in cart line order
    unit_lines: tuple     # cart line index of each unit

    def matches(self, selector):
        if "sku" in selector:
            return self.sku == selector["sku"]
        return self.category == selector["category"]


@dataclass(frozen=True, eq=False)      # identity hashing: patterns are unique objects
class Pattern:
    rule_pos: int         # rule position in canonical order (priority desc, id asc)
    rule_id: str
    group: object         # exclusive group or None
    use: tuple            # ((class index, units), ...) ascending class index
    discounts: tuple      # ((class index, (base discount per unit, largest first)), ...)
    gain: int             # saving this application adds, stackable effects included
    units: int            # units consumed
    shares: tuple         # ((class index, credit per unit), ...): credits sum to >= gain (search bound)


def build_classes(lines):
    """Group cart units into classes, sorted by (sku, category, price) so the result
    does not depend on line order. Unit ids number each sku across the cart."""
    members, per_sku = {}, {}
    for line_no, line in enumerate(lines):
        key = (line["sku"], line["category"] or "", line["price"])
        units = members.setdefault(key, (line["category"], []))[1]
        for _ in range(line["qty"]):
            per_sku[line["sku"]] = per_sku.get(line["sku"], 0) + 1
            units.append((f'{line["sku"]}#{per_sku[line["sku"]]}', line_no))
    classes = []
    for index, key in enumerate(sorted(members)):
        category, units = members[key]
        classes.append(UnitClass(index, key[0], category, key[2],
                                 tuple(u for u, _ in units), tuple(n for _, n in units)))
    return classes


def selector_index(classes):
    """{("sku", s) or ("category", c): [classes]}: a rule finds its classes without a scan."""
    index = {}
    for cls in classes:
        index.setdefault(("sku", cls.sku), []).append(cls)
        if cls.category is not None:
            index.setdefault(("category", cls.category), []).append(cls)
    return index


class ByPrice:
    def __init__(self, by_selector):
        self.source = by_selector
        self.cache = {}

    def get(self, key, default=()):
        if key not in self.cache:
            found = self.source.get(key, default)
            self.cache[key] = sorted(found, key=lambda c: (-c.price, c.index))
        return self.cache[key]


def _matching(by_selector, selector):
    key = ("sku", selector["sku"]) if "sku" in selector else ("category", selector["category"])
    return by_selector.get(key, ())


def stack_discounts(price, base, overlays):
    """Discount of each stackable rule on one unit, after a base discount, compounding."""
    remaining, out = price - base, []
    for rule in overlays:
        if rule["type"] == "percent_off":
            discount = remaining * rule["percent"] // 100
        else:
            discount = min(rule["amount"], remaining)
        out.append(discount)
        remaining -= discount
    return out


def _stacked_total(price, base, overlays):
    """sum(stack_discounts(...)) without building the list (the hot path of pattern generation)."""
    remaining = price - base
    for rule in overlays:
        if rule["type"] == "percent_off":
            remaining -= remaining * rule["percent"] // 100
        else:
            remaining -= min(rule["amount"], remaining)
    return price - base - remaining


class Stacking:
    """The stackable rules that touch each class, and what a base discount is worth with them."""

    def __init__(self, classes, overlays):
        self.by_class = [[r for r in overlays if c.matches(r["target"])] for c in classes]
        self._gain = {}
        # What the stackable rules save on one unit of each class with no base promotion.
        self._zero = [_stacked_total(c.price, 0, self.by_class[c.index]) for c in classes]
        # Saving the stackable rules give even if no unit gets a base promotion.
        self.baseline = sum(len(c.unit_ids) * self._zero[c.index] for c in classes)

    def _extra(self, cls, base):
        return _stacked_total(cls.price, base, self.by_class[cls.index])

    def gain(self, cls, base):
        """Extra saving on one unit of `cls` when it gets base discount `base`.

        Never negative: each stackable step is monotone in the remaining price, so a
        larger base discount never lowers the unit's total saving."""
        if not self.by_class[cls.index]:
            return base                         # no stackable rule on this class: the common case
        key = (cls.index, base)
        if key not in self._gain:
            self._gain[key] = base + _stacked_total(cls.price, base, self.by_class[cls.index]) - self._zero[cls.index]
        return self._gain[key]


def _choose(class_ids, room, size):
    """Every way to take `size` units from `class_ids` (at most room[c] from class c).
    Yields ((class, count), ...) with count > 0; larger counts of earlier classes first."""
    if size == 0:
        yield ()
        return
    if not class_ids:
        return
    first, rest = class_ids[0], class_ids[1:]
    rest_room = sum(room[c] for c in rest)
    for k in range(min(room[first], size), max(0, size - rest_room) - 1, -1):
        for tail in _choose(rest, room, size - k):
            yield (((first, k),) if k else ()) + tail


def _fills(slots, by_selector, room):
    """Every way to fill all (selector, qty) slots at once with distinct units.
    `room` is decremented while a slot is filled and restored before moving on."""
    if not slots:
        yield ()
        return
    selector, qty = slots[0]
    ids = [c.index for c in _matching(by_selector, selector) if room[c.index]]
    for take in _choose(ids, room, qty):
        for c, k in take:
            room[c] -= k
        for rest in _fills(slots[1:], by_selector, room):
            yield (take,) + rest
        for c, k in take:
            room[c] += k


def _discounted_choices(taken, classes, qty):
    prices = sorted(classes[c].price for c, k in taken for _ in range(k))
    cutoff = prices[qty - 1]
    cheaper = {c: k for c, k in taken if classes[c].price < cutoff}
    tied = {c: k for c, k in taken if classes[c].price == cutoff}
    for pick in _choose(sorted(tied), tied, qty - sum(cheaper.values())):
        yield {**cheaper, **dict(pick)}


def _same_pool(buy, get):
    return {k: v for k, v in buy.items() if k != "qty"} == {k: v for k, v in get.items() if k != "qty"}


def _top_prices(classes_matching, qty):
    """The `qty` highest unit prices among the matching classes (fewer if the cart has fewer units)."""
    prices = []
    for c in classes_matching:                       # already sorted by price, highest first
        prices += [c.price] * min(len(c.unit_ids), qty - len(prices))
        if len(prices) >= qty:
            break
    return prices


def rule_bound(rule, by_selector):
    """Cheap upper estimate of what ONE application of a bundle or buy-X-get-Y rule can save
    on this cart (0 if the cart cannot fill it). It only ranks rules, to decide who gets the
    pattern budget first; it never changes what a pattern is worth. Deterministic, no search."""
    if rule["type"] == "buy_x_get_y":
        buy, get = rule["buy"], rule["get"]
        got = _top_prices(sorted(_matching(by_selector, get), key=lambda c: -c.price), get["qty"])
        have = sum(len(c.unit_ids) for c in _matching(by_selector, buy))
        if len(got) < get["qty"] or have < buy["qty"] + (get["qty"] if _same_pool(buy, get) else 0):
            return 0
        return sum(got) * rule["get_percent"] // 100
    total = 0
    for item in rule["items"]:
        prices = _top_prices(sorted(_matching(by_selector, item), key=lambda c: -c.price), item["qty"])
        if len(prices) < item["qty"]:
            return 0
        total += sum(prices)
    return max(0, total - rule["price"])


def rule_patterns(rule, pos, classes, by_selector, stacking, fill_limit=MAX_FILLS_PER_RULE, by_price=None):
    """All distinct patterns of one non-stackable item rule, building at most about `fill_limit`
    candidates. Returns (patterns, complete, candidates built)."""
    found = {}

    def add_single(c, d):
        """One unit of class c at base discount d (the common case, kept cheap)."""
        gain = stacking.gain(classes[c], d)
        if gain > 0:
            found[c] = Pattern(pos, rule["id"], rule["exclusive_group"], use=((c, 1),), discounts=((c, (d,)),),
                               gain=gain, units=1, shares=((c, gain),))

    work = [0]
    plain = [not rules_on for rules_on in stacking.by_class]     # class has no stackable rule: gain == base discount
    prices = [c.price for c in classes]

    def add(units):
        """units: [(class index, base discount)] consumed by one application."""
        work[0] += 1
        # One sort groups the units by class (ascending) with discounts ascending inside a class.
        ordered = sorted(units)
        use, discounts, totals = [], [], {}
        i, n = 0, len(ordered)
        while i < n:
            c = ordered[i][0]
            j = i
            while j < n and ordered[j][0] == c:
                j += 1
            ds = [d for _, d in ordered[i:j]]
            ds.reverse()
            use.append((c, j - i))
            discounts.append((c, tuple(ds)))
            i = j
        use, discounts = tuple(use), tuple(discounts)
        key = (use, discounts)
        if key in found:
            return
        gain = 0
        for c, ds in discounts:
            if plain[c]:
                gain += sum(ds)
            else:
                cls = classes[c]
                for d in ds:
                    gain += stacking.gain(cls, d)
        if gain > 0:
            # Credit for the search's optimistic bound: each unit is worth its price minus an
            # equal share of what the group still pays (rounded up, so credits sum to >= gain).
            # A cheap item in a meal deal then earns little, however rich its partners are.
            paid_share = (sum(prices[c] * len(ds) for c, ds in discounts) - gain) // len(units)
            shares = tuple((c, prices[c] - paid_share) for c in dict.fromkeys(c for c, _ in units))
            found[key] = Pattern(pos, rule["id"], rule["exclusive_group"], use, discounts, gain, len(units), shares)

    kind = rule["type"]
    if kind in ("percent_off", "fixed_off"):
        for c in _matching(by_selector, rule["target"]):
            if kind == "percent_off":
                add_single(c.index, c.price * rule["percent"] // 100)
            else:
                add_single(c.index, min(rule["amount"], c.price))
        return list(found.values()), True, 0

    if kind == "buy_x_get_y":
        buy, get = rule["buy"], rule["get"]
        same = _same_pool(buy, get)
        slots = [(buy, buy["qty"] + get["qty"])] if same else [(buy, buy["qty"]), (get, get["qty"])]
    else:
        slots = [(item, item["qty"]) for item in rule["items"]]

    def enumerate_fills(pool, limit):
        room = [len(c.unit_ids) for c in classes]
        work[0] = 0
        for fill in _fills(slots, pool, room):
            if work[0] >= limit:
                return False, work[0]
            if kind == "buy_x_get_y" and same:
                for chosen in _discounted_choices(fill[0], classes, get["qty"]):
                    units = []
                    for c, k in fill[0]:
                        free = chosen.get(c, 0)
                        units += [(c, classes[c].price * rule["get_percent"] // 100)] * free
                        units += [(c, 0)] * (k - free)
                    add(units)
            elif kind == "buy_x_get_y":
                add([(c, 0) for c, k in fill[0] for _ in range(k)] +
                    [(c, classes[c].price * rule["get_percent"] // 100) for c, k in fill[1] for _ in range(k)])
            else:
                units = sorted(c for take in fill for c, k in take for _ in range(k))
                prices = [classes[c].price for c in units]
                saving = sum(prices) - rule["price"]
                if saving > 0:
                    add(list(zip(units, spread_discount(saving, prices))))
        return True, work[0]

    complete, used = enumerate_fills(by_selector, fill_limit)
    if not complete and by_price is not None:
        found.clear()
        complete, again = enumerate_fills(by_price, fill_limit)
        used += again
    return list(found.values()), complete, used
