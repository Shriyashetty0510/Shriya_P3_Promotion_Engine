"""HTTP contract: status codes and the happy path through every endpoint (SQLite)."""
import pytest
from fastapi.testclient import TestClient

CART = {"lines": [{"sku": "shirt", "category": "tops", "price": 2000, "qty": 2},
                  {"sku": "cap", "category": "hats", "price": 1000, "qty": 1}]}
RULES = [{"id": "X", "type": "buy_x_get_y", "buy": {"sku": "shirt", "qty": 2}, "get": {"sku": "cap", "qty": 1}},
         {"id": "Y", "type": "percent_off", "target": {"sku": "shirt"}, "percent": 40}]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", str(tmp_path / "api.db"))
    from app.api import app
    with TestClient(app) as test_client:
        yield test_client


def test_full_flow(client):
    assert client.get("/health").json()["status"] == "ok"
    assert client.post("/versions", json={"rules": RULES}).json() == {"version": 1}
    quote = client.post("/quotes", json={"cart": CART, "customer": "c-1"})
    assert quote.status_code == 201 and quote.json()["total"] == 3400
    quote_id = quote.json()["quote_id"]
    assert client.get(f"/quotes/{quote_id}/replay").json()["matches"] is True
    order = client.post(f"/quotes/{quote_id}/redeem").json()
    assert order["status"] == "reserved" and order["total"] == 3400
    assert client.post(f"/orders/{order['order_id']}/confirm").json()["status"] == "confirmed"
    refund = client.post(f"/orders/{order['order_id']}/returns", json={"line": 0, "qty": 1}).json()
    assert refund["refund"] == 1200                               # one shirt: 2000 - 800
    assert [r["id"] for r in client.get("/versions/1").json()["rules"]] == ["X", "Y"]   # canonical order
    report = client.post("/simulations", json={"rules": [], "start": 0, "end": 4_000_000_000}).json()
    assert report["orders"] == 1 and report["difference"] == 1600


def test_database_outage_fails_closed_with_503(client, monkeypatch):
    import psycopg
    from app.api import app

    def down(*args, **kwargs):
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr(app.state.service.db, "query", down)
    response = client.post("/quotes", json={"cart": CART})
    assert response.status_code == 503 and "database unavailable" in response.json()["error"]


def test_errors(client):
    assert client.post("/versions", json={"rules": [{"id": "1", "type": "nope"}]}).status_code == 400
    assert client.post("/quotes", json={"cart": {"lines": [{"sku": "a", "price": -1}]}}).status_code == 400
    assert client.get("/quotes/missing/replay").status_code == 404
    assert client.post("/orders/missing/confirm").status_code == 404
    quote_id = client.post("/quotes", json={"cart": CART}).json()["quote_id"]
    order_id = client.post(f"/quotes/{quote_id}/redeem").json()["order_id"]
    client.post(f"/orders/{order_id}/confirm")
    assert client.post(f"/orders/{order_id}/cancel").status_code == 409
