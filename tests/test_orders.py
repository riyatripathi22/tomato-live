import os
import uuid

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test.db"

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="module")
def client():
    if os.path.exists("test.db"):
        os.remove("test.db")
    with TestClient(app) as c:
        yield c


def make_user(client, role):
    email = f"{role}-{uuid.uuid4().hex[:8]}@t.com"
    r = client.post("/api/auth/register", json={"email": email, "name": role, "password": "password123", "role": role})
    d = r.json()
    return d["user"]["id"], {"Authorization": f"Bearer {d['token']}"}


def place_order(client, cust_h, rest_id, key=None):
    body = {
        "restaurant_id": rest_id,
        "items": [{"name": "Pizza", "qty": 2, "price": 250}, {"name": "Coke", "qty": 1, "price": 50}],
        "dropoff_lat": 28.45,
        "dropoff_lng": 77.02,
    }
    return client.post("/api/orders", json=body, headers={**cust_h, "Idempotency-Key": key or uuid.uuid4().hex})


def set_status(client, headers, order_id, status):
    return client.post(f"/api/orders/{order_id}/status", json={"status": status}, headers=headers)


def test_create_order_is_idempotent(client):
    rest_id, _ = make_user(client, "restaurant")
    _, cust_h = make_user(client, "customer")
    r1 = place_order(client, cust_h, rest_id, key="abc-1")
    r2 = place_order(client, cust_h, rest_id, key="abc-1")
    assert r1.status_code == 201 and r2.status_code == 200
    assert r1.json()["id"] == r2.json()["id"]
    assert r1.json()["total"] == 550 and r1.json()["status"] == "PLACED"


def test_other_customer_cannot_read_order(client):
    rest_id, _ = make_user(client, "restaurant")
    _, cust_h = make_user(client, "customer")
    _, other_h = make_user(client, "customer")
    oid = place_order(client, cust_h, rest_id).json()["id"]
    assert client.get(f"/api/orders/{oid}", headers=cust_h).status_code == 200
    assert client.get(f"/api/orders/{oid}", headers=other_h).status_code == 403


def test_full_happy_path(client):
    rest_id, rest_h = make_user(client, "restaurant")
    _, cust_h = make_user(client, "customer")
    _, rider_h = make_user(client, "rider")
    oid = place_order(client, cust_h, rest_id).json()["id"]
    assert set_status(client, rest_h, oid, "ACCEPTED").json()["status"] == "ACCEPTED"
    assert set_status(client, rest_h, oid, "READY").json()["status"] == "READY"
    assert set_status(client, rider_h, oid, "PICKED_UP").json()["status"] == "PICKED_UP"
    assert set_status(client, rider_h, oid, "DELIVERED").json()["status"] == "DELIVERED"


def test_illegal_transitions_rejected(client):
    rest_id, rest_h = make_user(client, "restaurant")
    _, cust_h = make_user(client, "customer")
    _, rider_h = make_user(client, "rider")
    oid = place_order(client, cust_h, rest_id).json()["id"]
    r = set_status(client, rest_h, oid, "READY")  # PLACED -> READY is not allowed
    assert r.status_code == 409 and r.json()["error"]["code"] == "illegal_transition"
    assert set_status(client, rider_h, oid, "DELIVERED").status_code == 409
    assert set_status(client, cust_h, oid, "ACCEPTED").status_code == 403  # a customer cannot accept an order


def test_cancellation_rules(client):
    rest_id, rest_h = make_user(client, "restaurant")
    _, cust_h = make_user(client, "customer")
    oid = place_order(client, cust_h, rest_id).json()["id"]
    assert set_status(client, cust_h, oid, "CANCELLED").json()["status"] == "CANCELLED"
    assert set_status(client, rest_h, oid, "ACCEPTED").status_code == 409  # a cancelled order cannot move forward

    oid2 = place_order(client, cust_h, rest_id).json()["id"]
    set_status(client, rest_h, oid2, "ACCEPTED")
    set_status(client, rest_h, oid2, "READY")
    assert set_status(client, cust_h, oid2, "CANCELLED").status_code == 403 # a customer cannot cancel once the order is READY