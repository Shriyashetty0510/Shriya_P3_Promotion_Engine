"""Service behaviour: versions and replay, customer limits under concurrency, reservation
expiry, returns and simulation. Two PromoService objects on one database stand in for two
replicas (each has its own connection pool and compiled-rule cache).

Runs on SQLite; set TEST_POSTGRES_URL to run every test on PostgreSQL as well (the
advisory-lock path). The PostgreSQL database is wiped by these tests: use a scratch one."""
import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.db import Database
from app.service import Conflict, NotFound, PromoService
from engine import RuleError

POSTGRES_URL = os.environ.get("TEST_POSTGRES_URL")

CART = {"lines": [{"sku": s, "category": "food", "price": 1000, "qty": 1} for s in "abc"]}
WELCOME = {"id": "WELCOME", "type": "once_per_30_days", "amount": 300}


class Clock:
    def __init__(self, now=1_790_000_000):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture(params=["sqlite", "postgres"])
def replicas(request, tmp_path):
    if request.param == "sqlite":
        url = str(tmp_path / "promo.db")
    elif POSTGRES_URL:
        import psycopg
        url = POSTGRES_URL
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute("DROP TABLE IF EXISTS rule_versions, active_version, quotes, orders, returns, returned_units")
    else:
        pytest.skip("set TEST_POSTGRES_URL to run the service tests on PostgreSQL too")
    clock, first, second = Clock(), Database(url), Database(url)
    yield clock, PromoService(first, clock), PromoService(second, clock)
    first.close()
    second.close()


def test_replay_uses_the_quote_version_after_a_new_publish(replicas):
    _, a, b = replicas
    v1 = a.publish([{"id": "T", "type": "spend_threshold", "min_spend": 0, "amount": 1000}])
    quote = a.quote(CART)
    v2 = b.publish([])
    assert quote["version"] == v1 and quote["line_discounts"] == [333, 333, 334]
    replay = b.replay(quote["quote_id"])
    assert replay["matches"] and replay["version"] == v1 and replay["total"] == 2000
    assert a.quote(CART)["version"] == v2 and b.active_version() == v2


def test_publish_mid_load_never_mixes_versions(replicas):
    _, a, b = replicas
    rules = lambda amount: [{"id": "A", "type": "fixed_off", "target": {"sku": "a"}, "amount": amount},
                            {"id": "B", "type": "fixed_off", "target": {"sku": "b"}, "amount": 300 - amount}]
    v1 = a.publish(rules(100))
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit((a if i % 2 else b).quote, CART) for i in range(200)]
        v2 = a.publish(rules(200))
        quotes = [f.result() for f in futures]
    expected = {v1: [100, 200, 0], v2: [200, 100, 0]}       # same total, version-specific split
    assert all(q["line_discounts"] == expected[q["version"]] for q in quotes)
    assert all(b.replay(q["quote_id"])["matches"] for q in quotes)


def test_failed_publish_changes_nothing(replicas):
    _, a, _ = replicas
    v = a.publish([WELCOME])
    with pytest.raises(RuleError):
        a.publish([{"id": "X", "type": "percent_off", "target": {"sku": "a"}, "percent": 250}])
    assert a.active_version() == v


def test_200_concurrent_redemptions_across_two_replicas_exactly_one_wins(replicas):
    _, a, b = replicas
    a.publish([WELCOME])
    quotes = [a.quote(CART, "alice") for _ in range(200)]
    assert all(q["discount"] == 300 for q in quotes)          # quoting claims nothing
    with ThreadPoolExecutor(max_workers=16) as pool:
        orders = list(pool.map(lambda iq: (a if iq[0] % 2 else b).redeem(iq[1]["quote_id"]), enumerate(quotes)))
    winners = [o for o in orders if o["claims"] == ["WELCOME"]]
    assert len(winners) == 1 and winners[0]["total"] == 2700
    for loser in (o for o in orders if not o["claims"]):
        assert loser["total"] == 3000
        assert any(r["rule"] == "WELCOME" and r["reason"].startswith("customer_not_eligible") for r in loser["rejected"])
    assert len({o["order_id"] for o in orders}) == 200
    assert a.quote(CART, "bob")["discount"] == 300            # other customers are unaffected


def test_redeem_is_idempotent_per_quote(replicas):
    _, a, b = replicas
    a.publish([WELCOME])
    quote = a.quote(CART, "alice")
    assert a.redeem(quote["quote_id"]) == b.redeem(quote["quote_id"])


def test_abandoned_reservation_returns_the_claim_without_any_call(replicas):
    clock, a, _ = replicas
    a.publish([WELCOME])
    order = a.redeem(a.quote(CART, "alice")["quote_id"])
    assert order["claims"] == ["WELCOME"] and a.quote(CART, "alice")["discount"] == 0
    clock.now += 300                                           # reservation TTL passes
    assert a.get_order(order["order_id"])["status"] == "expired"
    assert a.quote(CART, "alice")["discount"] == 300
    with pytest.raises(Conflict):
        a.confirm(order["order_id"])


def test_cancel_releases_and_confirm_keeps_the_claim_for_30_days(replicas):
    clock, a, _ = replicas
    a.publish([WELCOME])
    first = a.redeem(a.quote(CART, "alice")["quote_id"])
    a.cancel(first["order_id"])
    second = a.redeem(a.quote(CART, "alice")["quote_id"])
    assert second["claims"] == ["WELCOME"]
    assert a.confirm(second["order_id"])["status"] == "confirmed"
    assert a.confirm(second["order_id"])["status"] == "confirmed"      # idempotent
    with pytest.raises(Conflict):
        a.cancel(second["order_id"])
    clock.now += 30 * 24 * 3600 - 1
    assert a.quote(CART, "alice")["discount"] == 0
    clock.now += 1
    assert a.quote(CART, "alice")["discount"] == 300


def test_nth_visit(replicas):
    clock, a, _ = replicas
    a.publish([{"id": "THIRD", "type": "nth_visit", "nth": 3, "percent": 50}])
    for _ in range(2):
        order = a.redeem(a.quote(CART, "carol")["quote_id"])
        assert order["discount"] == 0
        a.confirm(order["order_id"])
        clock.now += 60
    third = a.redeem(a.quote(CART, "carol")["quote_id"])
    assert third["discount"] == 1500 and third["claims"] == ["THIRD"]


def test_stale_quotes_cannot_be_redeemed(replicas):
    clock, a, _ = replicas
    quote = a.quote(CART)
    clock.now += 901
    with pytest.raises(Conflict):
        a.redeem(quote["quote_id"])


def test_partial_return_refunds_the_discounted_price(replicas):
    _, a, _ = replicas
    a.publish([{"id": "T", "type": "spend_threshold", "min_spend": 0, "amount": 1000}])
    order = a.confirm(a.redeem(a.quote(CART)["quote_id"])["order_id"])
    assert order["line_discounts"] == [333, 333, 334]
    assert a.return_items(order["order_id"], 2, 1)["refund"] == 666
    with pytest.raises(ValueError):
        a.return_items(order["order_id"], 2, 1)                 # already fully returned


def test_simulation_reprices_confirmed_orders_under_a_draft(replicas):
    clock, a, _ = replicas
    a.publish([])
    start = clock.now
    for customer in ("x", "y"):
        a.confirm(a.redeem(a.quote(CART, customer)["quote_id"])["order_id"])
    a.redeem(a.quote(CART, "z")["quote_id"])                    # reserved only: not counted
    report = a.simulate([WELCOME, {"id": "P", "type": "percent_off", "target": {"sku": "a"}, "percent": 10}],
                        start, clock.now + 1)
    assert report["orders"] == 2 and report["actual_total"] == 6000
    assert report["draft_total"] == 2 * (3000 - 100 - 300) and report["difference"] == -800


def test_unknown_ids_are_not_found(replicas):
    _, a, _ = replicas
    for call in (lambda: a.replay("nope"), lambda: a.redeem("nope"), lambda: a.confirm("nope"), lambda: a.index(99)):
        with pytest.raises(NotFound):
            call()


def test_return_by_unit_refunds_what_was_paid_and_claws_back_a_lost_threshold(replicas):
    _, a, _ = replicas
    a.publish([{"id": "T", "type": "spend_threshold", "min_spend": 3000, "amount": 300}])
    order = a.confirm(a.redeem(a.quote(CART)["quote_id"])["order_id"])
    assert order["total"] == 2700
    first = a.return_items(order["order_id"], units=["a#1"])
    assert first["refund"] == 700 and first["clawback"] == 200          # 2000 left < 3000: the 300 discount is lost
    second = a.return_items(order["order_id"], 1, 1)                    # by line and qty: line 1 is unit b#1
    assert second["returned_units"] == ["b#1"] and second["refund"] == 1000
    assert a.return_items(order["order_id"], units=["c#1"])["refunded_total"] == 2700
    with pytest.raises(ValueError):
        a.return_items(order["order_id"], units=["a#1"])                # already returned
    with pytest.raises(ValueError):
        a.return_items(order["order_id"], units=["zzz#9"])


def test_return_by_line_and_qty_takes_the_next_units_of_that_line(replicas):
    _, a, _ = replicas
    a.publish([{"id": "B", "type": "buy_x_get_y", "buy": {"sku": "p", "qty": 2}, "get": {"sku": "p"}}])
    cart = {"lines": [{"sku": "p", "category": "f", "price": 1000, "qty": 3}]}
    order = a.confirm(a.redeem(a.quote(cart)["quote_id"])["order_id"])
    refunds = [a.return_items(order["order_id"], 0, 1)["refund"] for _ in range(3)]
    assert sum(refunds) == order["total"] == 2000
    with pytest.raises(ValueError):
        a.return_items(order["order_id"], 0, 1)
