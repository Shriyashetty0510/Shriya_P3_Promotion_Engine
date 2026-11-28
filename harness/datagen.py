"""Deterministic data generator for the harness: a restaurant menu, a 500-rule
promotion set and 30-line carts. Same seed, same data, so runs are comparable.

Menu: 1,000 items in 40 categories, prices 2.00..30.00 (minor units).
Rules: 500 = 250 item discounts, 60 category discounts, 40 item buy-X-get-Y,
20 category buy-2-get-1, 40 two-item bundles, 20 meal deals (three category slots),
50 spend thresholds, 15 stackable member discounts, 5 customer offers
(once per 30 days, Nth visit). About 1 in 5 non-stackable rules sits in one of
25 exclusive groups; priorities are 0..3.
"""
import random

CATEGORIES = [f"cat{i:02d}" for i in range(40)]


def menu(seed=7, size=1000):
    rnd = random.Random(seed)
    return [{"sku": f"item{i:04d}", "category": CATEGORIES[i % len(CATEGORIES)],
             "price": rnd.randrange(200, 3001, 10)} for i in range(size)]


def rules(seed=7, items=None):
    rnd = random.Random(seed)
    items = items or menu(seed)
    out = []

    def add(rule, groupable=True):
        rule.update(id=f"r{len(out):03d}", priority=rnd.randint(0, 3))
        if groupable and rnd.random() < 0.2:
            rule["exclusive_group"] = f"g{rnd.randrange(25)}"
        out.append(rule)

    def sku():
        return {"sku": rnd.choice(items)["sku"]}

    def category():
        return {"category": rnd.choice(CATEGORIES)}

    def discount(target):
        if rnd.random() < 0.5:
            return {"type": "percent_off", "target": target, "percent": rnd.choice([5, 10, 15, 20, 25, 30, 50])}
        return {"type": "fixed_off", "target": target, "amount": rnd.randrange(50, 501, 10)}

    for _ in range(250):
        add(discount(sku()))
    for _ in range(60):
        add(discount(category()))
    for _ in range(40):
        add({"type": "buy_x_get_y", "buy": {**sku(), "qty": rnd.choice([1, 2])}, "get": {**sku(), "qty": 1}})
    for _ in range(20):
        c = category()
        add({"type": "buy_x_get_y", "buy": {**c, "qty": 2}, "get": {**c, "qty": 1}})
    for _ in range(40):
        a, b = rnd.sample(items, 2)
        add({"type": "bundle_price", "items": [{"sku": a["sku"]}, {"sku": b["sku"]}],
             "price": (a["price"] + b["price"]) * rnd.choice([70, 80, 90]) // 100})
    for _ in range(20):
        add({"type": "bundle_price", "items": [{"category": c} for c in rnd.sample(CATEGORIES, 3)],
             "price": rnd.randrange(2500, 5001, 100)})
    for _ in range(50):
        reward = {"amount": rnd.randrange(200, 2001, 100)} if rnd.random() < 0.5 else {"percent": rnd.choice([5, 10, 15])}
        add({"type": "spend_threshold", "min_spend": rnd.randrange(5000, 60001, 500), **reward})
    for _ in range(15):
        add({"type": "percent_off", "target": category(), "percent": rnd.choice([5, 10]), "stackable": True},
            groupable=False)
    for i in range(5):
        offer = {"type": "once_per_30_days"} if i < 3 else {"type": "nth_visit", "nth": i}
        add({**offer, "amount": rnd.randrange(300, 1001, 100), "min_spend": 2000})
    assert len(out) == 500
    return out


def carts(seed=11, count=100, lines=30, items=None):
    rnd = random.Random(seed)
    items = items or menu()
    return [{"lines": [{**item, "qty": rnd.choices([1, 2, 3], weights=[70, 25, 5])[0]}
                       for item in rnd.sample(items, lines)]} for _ in range(count)]
