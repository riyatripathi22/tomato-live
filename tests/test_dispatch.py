import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.db import SessionLocal
from app.main import app
from app.models import Offer
from tests.helpers import accept, admin_headers, make_user, offers, ping, ready_order, set_status, wait_until


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_nearest_rider_gets_the_offer_first(client):
    rest_id, rest_h = make_user(client, "restaurant", lat=12.0, lng=77.0)
    _, cust_h = make_user(client, "customer")
    near_id, near_h = make_user(client, "rider")
    far_id, far_h = make_user(client, "rider")
    ping(client, far_id, far_h, 12.0090, 77.0)   # about 1.0 km from the restaurant
    ping(client, near_id, near_h, 12.0010, 77.0)  # about 0.1 km from the restaurant

    oid = ready_order(client, cust_h, rest_id, rest_h)

    offer = wait_until(lambda: offers(client, near_id, near_h))[0]
    assert offer["order_id"] == oid
    assert offers(client, far_id, far_h) == []  # only one rider is offered the order at a time

    assert accept(client, near_id, near_h, offer["offer_id"]).status_code == 200
    order = client.get(f"/api/orders/{oid}", headers=admin_headers(client)).json()
    assert order["rider_id"] == near_id
    time.sleep(1.5)
    assert offers(client, far_id, far_h) == []  # an assigned order is never offered again


def test_offer_moves_to_next_rider_after_30s_and_late_accept_is_rejected(client, monkeypatch):
    offset = [0.0]
    clock = lambda: time.time() + offset[0]  # noqa: E731
    monkeypatch.setattr("app.dispatch._now", clock)
    monkeypatch.setattr("app.locations._now", clock)

    rest_id, rest_h = make_user(client, "restaurant", lat=14.0, lng=77.0)
    _, cust_h = make_user(client, "customer")
    a_id, a_h = make_user(client, "rider")
    b_id, b_h = make_user(client, "rider")
    ping(client, a_id, a_h, 14.0010, 77.0)  # nearest
    ping(client, b_id, b_h, 14.0090, 77.0)

    oid = ready_order(client, cust_h, rest_id, rest_h)
    offer_a = wait_until(lambda: offers(client, a_id, a_h))[0]

    offset[0] = 31.0  # 31 seconds pass and rider A does nothing
    offer_b = wait_until(lambda: offers(client, b_id, b_h))[0]
    assert offer_b["order_id"] == oid

    late = accept(client, a_id, a_h, offer_a["offer_id"])  # A accepts too late
    assert late.status_code == 409 and late.json()["error"]["code"] == "offer_expired"
    assert accept(client, b_id, b_h, offer_b["offer_id"]).status_code == 200
    assert client.get(f"/api/orders/{oid}", headers=admin_headers(client)).json()["rider_id"] == b_id


def test_capacity_is_never_exceeded(client):
    rest_id, rest_h = make_user(client, "restaurant", lat=20.0, lng=77.0)
    _, cust_h = make_user(client, "customer")
    rider_id, rider_h = make_user(client, "rider")  # default capacity is 2
    ping(client, rider_id, rider_h, 20.001, 77.0)

    oids = [ready_order(client, cust_h, rest_id, rest_h) for _ in range(4)]

    # Only 2 offers are made, even though 4 orders are waiting.
    first_two = wait_until(lambda: len(offers(client, rider_id, rider_h)) == 2 and offers(client, rider_id, rider_h))
    time.sleep(2.5)
    assert len(offers(client, rider_id, rider_h)) == 2
    for o in first_two:
        assert accept(client, rider_id, rider_h, o["offer_id"]).status_code == 200

    time.sleep(2.5)
    assert offers(client, rider_id, rider_h) == []  # at capacity: no new offers

    # Deliver one order: a slot frees up and a third order is offered.
    done = first_two[0]["order_id"]
    assert set_status(client, rider_h, done, "PICKED_UP").status_code == 200
    assert set_status(client, rider_h, done, "DELIVERED").status_code == 200
    third = wait_until(lambda: offers(client, rider_id, rider_h))[0]
    assert third["order_id"] in oids and third["order_id"] not in [o["order_id"] for o in first_two]


def test_parallel_accepts_cannot_exceed_capacity(client):
    """Race test: 4 accepts at the same moment for a rider with capacity 2."""
    rest_id, rest_h = make_user(client, "restaurant", lat=40.0, lng=77.0)  # no riders online here
    _, cust_h = make_user(client, "customer")
    rider_id, rider_h = make_user(client, "rider")
    oids = [ready_order(client, cust_h, rest_id, rest_h) for _ in range(4)]

    # Insert 4 pending offers directly, bypassing the dispatcher's own capacity check.
    async def insert_offers():
        async with SessionLocal() as db:
            rows = [Offer(order_id=o, rider_id=rider_id, status="PENDING", expires_at=time.time() + 1000,
                          created_at=time.time()) for o in oids]
            db.add_all(rows)
            await db.commit()
            return [r.id for r in rows]

    offer_ids = client.portal.call(insert_offers)  # run inside the app's own event loop

    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = sorted(pool.map(lambda offer_id: accept(client, rider_id, rider_h, offer_id).status_code, offer_ids))
    assert codes == [200, 200, 409, 409]

    admin = admin_headers(client)
    assigned = [o for o in oids if client.get(f"/api/orders/{o}", headers=admin).json()["rider_id"] == rider_id]
    assert len(assigned) == 2