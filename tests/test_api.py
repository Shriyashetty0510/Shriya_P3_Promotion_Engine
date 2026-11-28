import importlib
import sys

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL", str(tmp_path / "api_test.db")
    )

    monkeypatch.delitem(sys.modules, "api", raising=False)
    api = importlib.import_module("api")

    with TestClient(api.app) as test_client:
        yield test_client

    sys.modules.pop("api", None)


def test_api_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_api_quote_lifecycle(client):
    rules = [
        {
            "id": "discount",
            "type": "fixed_off",
            "target": {"sku": "a"},
            "amount": 100,
        }
    ]

    response = client.post("/versions", json={"rules": rules})
    assert response.status_code == 200
    version = response.json()["version"]

    response = client.get("/versions/active")
    assert response.status_code == 200
    assert response.json()["version"] == version

    body = {
        "customer": "test-customer",
        "cart": {
            "lines": [
                {"sku": "a", "qty": 1, "price": 1000}
            ]
        },
    }

    response = client.post("/quotes", json=body)
    assert response.status_code == 200

    quote = response.json()
    assert quote["total"] == 900
    assert quote["discount"] == 100
    assert quote["version"] == version

    qid = quote["id"]

    response = client.get(f"/quotes/{qid}/replay")
    assert response.status_code == 200
    assert response.json()["matches"] is True

    response = client.post(f"/quotes/{qid}/redeem")
    assert response.status_code == 200
    oid = response.json()["order_id"]

    response = client.post(f"/orders/{oid}/confirm")
    assert response.status_code == 200

    #response = client.post(f"/quotes/{qid}/redeem")
    #assert response.status_code == 400
    response = client.post(f"/quotes/{qid}/redeem")
    assert response.status_code == 200

    repeated = response.json()
    assert repeated["order_id"] == oid
    assert repeated["total"] == 900

    final_qid = repeated["quote_id"]
    assert final_qid != qid

    response = client.post(f"/quotes/{final_qid}/redeem")
    assert response.status_code == 400


def test_api_missing_quote(client):
    response = client.get("/quotes/nonexistent/replay")
    assert response.status_code == 404


def test_api_preview(client):
    response = client.post(
        "/preview",
        json={
            "cart": {
                "lines": [
                    {"sku": "a", "qty": 1, "price": 1000}
                ]
            }
        },
    )

    assert response.status_code == 200
    assert response.json()["total"] == 1000