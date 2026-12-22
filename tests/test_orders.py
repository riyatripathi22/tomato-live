import pytest
from fastapi.testclient import TestClient

from app.main import app
from tests.helpers import (accept, make_user, offers, pay_order, ping, place_order, ready_order,
                           set_status, wait_until)


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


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
    rest_id, rest_h = make_user(client, "restaurant", lat=28.45, lng=77.02)
    _, cust_h = make_user(client, "customer")
    rider_id, rider_h = make_user(client, "rider")
    ping(client, rider_id, rider_h, 28.4505, 77.0205)

    placed = place_order(client, cust_h, rest_id).json()
    oid = placed["id"]
    pay_order(client, oid, placed["total"])
    assert set_status(client, rest_h, oid, "ACCEPTED").json()["status"] == "ACCEPTED"
    assert set_status(client, rest_h, oid, "READY").json()["status"] == "READY"

    # The dispatch worker offers the order to the rider; the rider accepts it.
    offer = wait_until(lambda: offers(client, rider_id, rider_h))[0]
    assert offer["order_id"] == oid
    assert accept(client, rider_id, rider_h, offer["offer_id"]).status_code == 200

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
    oid2 = ready_order(client, cust_h, rest_id, rest_h)
    assert set_status(client, cust_h, oid2, "CANCELLED").status_code == 403  # a customer cannot cancel once the order is READY


def test_unassigned_rider_cannot_pick_up(client):
    rest_id, rest_h = make_user(client, "restaurant")
    _, cust_h = make_user(client, "customer")
    _, rider_h = make_user(client, "rider")
    oid = ready_order(client, cust_h, rest_id, rest_h)
    assert set_status(client, rider_h, oid, "PICKED_UP").status_code == 403