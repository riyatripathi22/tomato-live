import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.main import app
from tests.helpers import accept, make_user, offers, pay_order, ping, place_order, set_status, wait_until


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def parse_sse(text):
    """Turn an SSE body into a list of (event_name, data_dict)."""
    events = []
    for block in text.strip().split("\n\n"):
        name, data = None, None
        for line in block.splitlines():
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data = json.loads(line[5:].strip())
        if name and data:
            events.append((name, data))
    return events


def test_customer_follows_order_live_with_updating_eta(client):
    # Restaurant at lat 16.00; the customer is about 5.5 km north of it.
    rest_id, rest_h = make_user(client, "restaurant", lat=16.0, lng=77.0)
    cust_id, cust_h = make_user(client, "customer")
    rider_id, rider_h = make_user(client, "rider")
    ping(client, rider_id, rider_h, 16.0300, 77.0)  # rider is about 3.3 km from the restaurant

    placed = place_order(client, cust_h, rest_id, dropoff=(16.05, 77.0)).json()
    oid = placed["id"]
    pay_order(client, oid, placed["total"])
    set_status(client, rest_h, oid, "ACCEPTED")

    # The customer opens the live stream. TestClient only returns once the stream has ended,
    # so the stream is read in a background thread while this test drives the order.
    result = {}

    def listen():
        result["response"] = client.get(f"/api/orders/{oid}/track", headers=cust_h)

    listener = threading.Thread(target=listen)
    listener.start()
    time.sleep(1.5)  # let the subscription start

    set_status(client, rest_h, oid, "READY")
    offer = wait_until(lambda: offers(client, rider_id, rider_h))[0]
    assert accept(client, rider_id, rider_h, offer["offer_id"]).status_code == 200

    ping(client, rider_id, rider_h, 16.0100, 77.0)  # rider gets closer to the restaurant
    set_status(client, rider_h, oid, "PICKED_UP")
    ping(client, rider_id, rider_h, 16.0450, 77.0)  # rider is almost at the customer
    set_status(client, rider_h, oid, "DELIVERED")

    listener.join(timeout=20)
    assert not listener.is_alive(), "the stream should end when the order is delivered"
    response = result["response"]
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")

    events = parse_sse(response.text)
    assert events[0][0] == "snapshot" and events[0][1]["status"] == "ACCEPTED"
    assert events[0][1]["rider"] is None and events[0][1]["eta_seconds"] is None

    statuses = [d["status"] for _, d in events]
    for expected in ["READY", "PICKED_UP", "DELIVERED"]:
        assert expected in statuses
    assert statuses.index("READY") < statuses.index("PICKED_UP") < statuses.index("DELIVERED")

    locations = [d for name, d in events if name == "location"]
    assert len(locations) == 2
    first_eta, second_eta = locations[0]["eta_seconds"], locations[1]["eta_seconds"]
    assert first_eta is not None and second_eta is not None
    assert second_eta < first_eta  # the ETA shrinks as the rider gets closer
    assert 300 < first_eta < 3000  # about 3.3 km to the restaurant, then 5.5 km to the customer
    assert locations[0]["rider"]["id"] == rider_id

    last = events[-1][1]
    assert last["status"] == "DELIVERED" and last["eta_seconds"] == 0

    # Opening the stream of a finished order returns one snapshot and closes. A token in the
    # query string works for browsers, whose EventSource cannot set headers.
    token = cust_h["Authorization"].split()[1]
    again = client.get(f"/api/orders/{oid}/track", params={"token": token})
    assert again.status_code == 200 and [n for n, _ in parse_sse(again.text)] == ["snapshot"]


def test_only_allowed_users_can_follow_an_order(client):
    rest_id, _ = make_user(client, "restaurant")
    _, cust_h = make_user(client, "customer")
    _, other_h = make_user(client, "customer")
    oid = place_order(client, cust_h, rest_id).json()["id"]
    assert client.get(f"/api/orders/{oid}/track", headers=other_h).status_code == 403
    assert client.get(f"/api/orders/{oid}/track").status_code == 401
    assert client.get("/api/orders/nope/track", headers=cust_h).status_code == 404