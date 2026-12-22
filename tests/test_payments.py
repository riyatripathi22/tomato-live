import json
import time

import pytest
from fastapi.testclient import TestClient

from app.main import app
from tests.helpers import make_user, place_order, send_webhook, set_status, sign


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def order(client):
    rest_id, rest_h = make_user(client, "restaurant")
    _, cust_h = make_user(client, "customer")
    placed = place_order(client, cust_h, rest_id).json()
    return {"id": placed["id"], "total": placed["total"], "rest_h": rest_h, "cust_h": cust_h}


def is_paid(client, order):
    return client.get(f"/api/orders/{order['id']}", headers=order["cust_h"]).json()["paid"]


def test_order_cannot_be_accepted_before_payment(client, order):
    r = set_status(client, order["rest_h"], order["id"], "ACCEPTED")
    assert r.status_code == 402 and r.json()["error"]["code"] == "payment_required"


def test_valid_webhook_marks_order_paid_and_unlocks_accept(client, order):
    r = send_webhook(client, order["id"], order["total"])
    assert r.status_code == 200 and r.json()["status"] == "processed"
    assert is_paid(client, order) is True
    assert set_status(client, order["rest_h"], order["id"], "ACCEPTED").status_code == 200


def test_forged_signature_is_rejected(client, order):
    r = send_webhook(client, order["id"], order["total"], secret="whsec_wrong_secret")
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_signature"
    assert is_paid(client, order) is False


def test_tampered_body_is_rejected(client, order):
    original = json.dumps({"id": "evt_t1", "type": "payment.succeeded", "data": {"order_id": order["id"], "amount": 1}}).encode()
    tampered = json.dumps({"id": "evt_t1", "type": "payment.succeeded", "data": {"order_id": order["id"], "amount": order["total"]}}).encode()
    r = client.post("/api/payments/webhook", content=tampered, headers={"X-Signature": sign(original)})
    assert r.status_code == 400
    assert is_paid(client, order) is False


def test_missing_or_malformed_signature_is_rejected(client, order):
    body = json.dumps({"id": "evt_m1", "type": "payment.succeeded", "data": {"order_id": order["id"], "amount": order["total"]}}).encode()
    assert client.post("/api/payments/webhook", content=body).status_code == 400
    assert client.post("/api/payments/webhook", content=body, headers={"X-Signature": "garbage"}).status_code == 400


def test_old_signed_request_is_rejected(client, order):
    r = send_webhook(client, order["id"], order["total"], t=int(time.time()) - 1000)
    assert r.status_code == 400 and r.json()["error"]["code"] == "stale_signature"
    assert is_paid(client, order) is False


def test_replayed_event_is_processed_only_once(client, order):
    first = send_webhook(client, order["id"], order["total"], event_id="evt_replay_1")
    second = send_webhook(client, order["id"], order["total"], event_id="evt_replay_1")
    assert first.json()["status"] == "processed"
    assert second.status_code == 200 and second.json()["status"] == "duplicate"
    assert is_paid(client, order) is True


def test_wrong_amount_is_rejected(client, order):
    r = send_webhook(client, order["id"], order["total"] - 1)
    assert r.status_code == 400 and r.json()["error"]["code"] == "amount_mismatch"
    assert is_paid(client, order) is False


def test_unknown_order_and_other_event_types(client, order):
    assert send_webhook(client, "does-not-exist", 10).status_code == 404
    body = json.dumps({"id": "evt_f1", "type": "payment.failed", "data": {"order_id": order["id"], "amount": order["total"]}}).encode()
    r = client.post("/api/payments/webhook", content=body, headers={"X-Signature": sign(body)})
    assert r.status_code == 200 and r.json()["status"] == "ignored"
    assert is_paid(client, order) is False