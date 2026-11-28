"""Validation and normalisation of promotion rules and carts.

Marketing publishes rules as JSON. They are validated once, at publish time, and
stored in a canonical form (every default filled in), so pricing and replay never
see a malformed or ambiguous rule. All money is integer minor units (cents/paise).
"""

ITEM_TYPES = ("percent_off", "fixed_off", "buy_x_get_y", "bundle_price")
ORDER_TYPES = ("spend_threshold",)
CONDITION_TYPES = ("once_per_30_days", "nth_visit")

# Hard limits keep the worst case of the search bounded (see DESIGN.md).
MAX_RULES = 5000
MAX_LINES = 100
MAX_UNITS = 500
MAX_SLOT_QTY = 10
MAX_BUNDLE_ITEMS = 6
MAX_MONEY = 10**12


class RuleError(ValueError):
    """The rule set is invalid; nothing is published."""


class CartError(ValueError):
    """The cart is invalid; nothing is priced."""


def _int(value, what, low, high, error):
    # type() rather than isinstance(): JSON true/false must not pass as 1/0.
    if type(value) is not int or not low <= value <= high:
        raise error(f"{what} must be an integer in [{low}, {high}], got {value!r}")
    return value


def _text(value, what, error):
    if type(value) is not str or not value:
        raise error(f"{what} must be a non-empty string, got {value!r}")
    return value


def _selector(value, what):
    """{'sku': s} or {'category': c}: which units a rule (or a rule slot) matches."""
    if not isinstance(value, dict):
        raise RuleError(f"{what} must be an object with 'sku' or 'category'")
    keys = [k for k in ("sku", "category") if k in value]
    if len(keys) != 1:
        raise RuleError(f"{what} needs exactly one of 'sku' or 'category'")
    return {keys[0]: _text(value[keys[0]], f"{what}.{keys[0]}", RuleError)}


def _slot(value, what):
    """A selector plus a quantity, e.g. {'category': 'pizza', 'qty': 2}."""
    slot = _selector(value, what)
    slot["qty"] = _int(value.get("qty", 1), f"{what}.qty", 1, MAX_SLOT_QTY, RuleError)
    return slot


def _condition(value, rid):
    if not isinstance(value, dict) or value.get("type") not in CONDITION_TYPES:
        raise RuleError(f"rule {rid}: condition.type must be one of {CONDITION_TYPES}")
    if value["type"] == "nth_visit":
        return {"type": "nth_visit", "nth": _int(value.get("nth"), f"rule {rid}: nth", 1, 1000, RuleError)}
    return {"type": "once_per_30_days"}


def normalize_rule(raw):
    """Return the canonical form of one rule, or raise RuleError."""
    if not isinstance(raw, dict):
        raise RuleError("each rule must be a JSON object")
    rid = _text(raw.get("id"), "rule id", RuleError)
    kind = raw.get("type")
    condition = raw.get("condition")
    if kind in CONDITION_TYPES:
        # Shorthand: {"type": "once_per_30_days", "amount": 500} is an order-level
        # discount (optional min_spend) that carries the customer condition.
        condition = {"type": kind, "nth": raw.get("nth")}
        raw = {**raw, "min_spend": raw.get("min_spend", 0)}
        kind = "spend_threshold"

    rule = {"id": rid, "type": kind,
            "priority": _int(raw.get("priority", 0), f"rule {rid}: priority", -10**6, 10**6, RuleError),
            "exclusive_group": None, "stackable": False, "condition": None}
    if raw.get("exclusive_group") is not None:
        rule["exclusive_group"] = _text(raw["exclusive_group"], f"rule {rid}: exclusive_group", RuleError)
    if type(raw.get("stackable", False)) is not bool:
        raise RuleError(f"rule {rid}: stackable must be true or false")
    rule["stackable"] = raw.get("stackable", False)
    if condition is not None:
        rule["condition"] = _condition(condition, rid)

    if kind in ("percent_off", "fixed_off"):
        rule["target"] = _selector(raw.get("target"), f"rule {rid}: target")
        if kind == "percent_off":
            rule["percent"] = _int(raw.get("percent"), f"rule {rid}: percent", 0, 100, RuleError)
        else:
            rule["amount"] = _int(raw.get("amount"), f"rule {rid}: amount", 0, MAX_MONEY, RuleError)
    elif kind == "buy_x_get_y":
        rule["buy"] = _slot(raw.get("buy"), f"rule {rid}: buy")
        rule["get"] = _slot(raw.get("get"), f"rule {rid}: get")
        rule["get_percent"] = _int(raw.get("get_percent", 100), f"rule {rid}: get_percent", 1, 100, RuleError)
    elif kind == "bundle_price":
        items = raw.get("items")
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_BUNDLE_ITEMS:
            raise RuleError(f"rule {rid}: items must be a list of 1..{MAX_BUNDLE_ITEMS} slots")
        rule["items"] = [_slot(item, f"rule {rid}: items[{i}]") for i, item in enumerate(items)]
        rule["price"] = _int(raw.get("price"), f"rule {rid}: price", 0, MAX_MONEY, RuleError)
    elif kind == "spend_threshold":
        rule["min_spend"] = _int(raw.get("min_spend"), f"rule {rid}: min_spend", 0, MAX_MONEY, RuleError)
        if ("amount" in raw) == ("percent" in raw):
            raise RuleError(f"rule {rid}: give exactly one of 'amount' or 'percent'")
        if "amount" in raw:
            rule["amount"] = _int(raw["amount"], f"rule {rid}: amount", 0, MAX_MONEY, RuleError)
        else:
            rule["percent"] = _int(raw["percent"], f"rule {rid}: percent", 0, 100, RuleError)
    else:
        raise RuleError(f"rule {rid}: unknown type {kind!r}")

    if rule["stackable"]:
        if kind == "spend_threshold":
            # A stackable order-level rule applies on top of the one non-stackable order promotion and of
            # other stackable ones; an exclusive_group still lets only one rule of that group apply.
            return rule
        # Stackable item rules apply on top of everything, so they must be simple per-unit
        # discounts and cannot also be "exclusive" (see DESIGN.md, stacking policy).
        if kind not in ("percent_off", "fixed_off"):
            raise RuleError(f"rule {rid}: only percent_off, fixed_off and spend_threshold can be stackable")
        if rule["exclusive_group"] is not None:
            raise RuleError(f"rule {rid}: a stackable item rule cannot have an exclusive_group")
    return rule


def normalize_rules(raw_rules):
    """Validate a whole rule set. Rule ids must be unique."""
    if not isinstance(raw_rules, list) or len(raw_rules) > MAX_RULES:
        raise RuleError(f"rules must be a list of at most {MAX_RULES} rules")
    rules = [normalize_rule(r) for r in raw_rules]
    ids = [r["id"] for r in rules]
    if len(set(ids)) != len(ids):
        raise RuleError("rule ids must be unique within a rule set")
    return rules


def normalize_cart(cart):
    """Validate a cart and return its lines as {sku, category, price, qty}."""
    if not isinstance(cart, dict) or not isinstance(cart.get("lines"), list):
        raise CartError("cart must be an object with a 'lines' list")
    if len(cart["lines"]) > MAX_LINES:
        raise CartError(f"a cart may have at most {MAX_LINES} lines")
    lines, units = [], 0
    for i, line in enumerate(cart["lines"]):
        if not isinstance(line, dict):
            raise CartError(f"line {i} must be an object")
        sku, category = line.get("sku"), line.get("category")
        price, qty = line.get("price"), line.get("qty", 1)
        # Fast path for the valid case; the helpers (with their messages) only on a bad field.
        if not (type(sku) is str and sku and (category is None or type(category) is str and category)
                and type(price) is int and 0 <= price <= MAX_MONEY and type(qty) is int and 1 <= qty <= MAX_UNITS):
            _text(sku, f"line {i}: sku", CartError)
            if category is not None:
                _text(category, f"line {i}: category", CartError)
            _int(price, f"line {i}: price", 0, MAX_MONEY, CartError)
            _int(qty, f"line {i}: qty", 1, MAX_UNITS, CartError)
        lines.append({"sku": sku, "category": category, "price": price, "qty": qty})
        units += qty
    if units > MAX_UNITS:
        raise CartError(f"a cart may have at most {MAX_UNITS} units")
    return lines
