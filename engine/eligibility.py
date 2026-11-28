"""Customer-conditioned rules as a pure function of the customer's order history.

The same function serves quotes (indicative), redemption (run under a per-customer
lock, so the answer is authoritative) and the simulator (counterfactual history).

A history entry is (status, reserved_at, expires_at, claims): `claims` are the
conditioned rule ids the order used. An order counts while it is confirmed, or
reserved and not yet expired. Cancelled and expired reservations count for nothing:
that is how an abandoned order gives its once-per-30-days claim back, with no
cleanup job and no API call.
"""
from datetime import datetime, timezone

THIRTY_DAYS = 30 * 24 * 3600


def month_of(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m")


def is_live(entry, now):
    status, _, expires_at, _ = entry
    return status == "confirmed" or (status == "reserved" and expires_at > now)


def blocked_rules(conditioned_rules, customer, history, now):
    """{rule id: reason} for the conditioned rules this customer cannot use at `now`."""
    if not customer:
        return {r["id"]: "customer_not_eligible: offer needs a known customer" for r in conditioned_rules}
    live = [e for e in history if is_live(e, now)]
    # Visits are orders placed (reserved) this UTC calendar month that still count,
    # pending ones included, so two concurrent orders cannot both be "the Nth".
    visit = 1 + sum(month_of(e[1]) == month_of(now) for e in live)
    blocked = {}
    for rule in conditioned_rules:
        condition = rule["condition"]
        if condition["type"] == "once_per_30_days":
            last = max((e[1] for e in live if rule["id"] in e[3]), default=None)
            if last is not None and now - last < THIRTY_DAYS:
                blocked[rule["id"]] = f"customer_not_eligible: once_per_30_days already used at {last}"
        elif visit != condition["nth"]:
            blocked[rule["id"]] = (f"customer_not_eligible: visit {visit} this month, "
                                   f"offer is for visit {condition['nth']}")
    return blocked
