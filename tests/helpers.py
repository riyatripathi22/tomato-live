import hashlib
import hmac
import json
import time
import uuid

WEBHOOK_SECRET = "whsec_aiopen_r2_test"


def make_user(client, role, lat=None, lng=None):
    """Register a user and return (user_id, auth_headers). Restaurants need a location."""
    email = f"{role}-{uuid.uuid4().hex[:8]}@t.com"
    payload = {"email": email, "name": role, "password": "password123", "role": role}
    if role == "restaurant":
        payload["lat"] = 28.45 if lat is None else lat
        payload["lng"] = 77.02 if lng is None else lng
    data = client.post("/api/auth/register", json=payload).json()
    return data["user"]["id"], {"Authorization": f"Bearer {data['token']}"}


def admin_headers(client):
    data = client.post("/api/auth/login", json={"email": "admin@test.com", "password": "adminpass123"}).json()
    return {"Authorization": f"Bearer {data['token']}"}


def ping(client, rider_id, headers, lat, lng):
    return client.post(f"/api/riders/{rider_id}/location", json={"lat": lat, "lng": lng}, headers=headers)


def place_order(client, cust_h, rest_id, key=None, dropoff=(28.45, 77.02)):
    body = {
        "restaurant_id": rest_id,
        "items": [{"name": "Pizza", "qty": 2, "price": 250}, {"name": "Coke", "qty": 1, "price": 50}],
        "dropoff_lat": dropoff[0],
        "dropoff_lng": dropoff[1],
    }
    return client.post("/api/orders", json=body, headers={**cust_h, "Idempotency-Key": key or uuid.uuid4().hex})


def set_status(client, headers, order_id, status):
    return client.post(f"/api/orders/{order_id}/status", json={"status": status}, headers=headers)


def sign(raw: bytes, secret: str = WEBHOOK_SECRET, t: int | None = None) -> str:
    t = int(time.time()) if t is None else t
    v1 = hmac.new(secret.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()
    return f"t={t},v1={v1}"


def send_webhook(client, order_id, amount, event_id=None, secret=WEBHOOK_SECRET, t=None):
    """Act as the payment provider: send a correctly signed payment.succeeded event."""
    body = json.dumps({
        "id": event_id or f"evt_{uuid.uuid4().hex}",
        "type": "payment.succeeded",
        "data": {"order_id": order_id, "amount": amount},
    }).encode()
    return client.post("/api/payments/webhook", content=body,
                       headers={"X-Signature": sign(body, secret, t), "Content-Type": "application/json"})


def pay_order(client, order_id, amount):
    r = send_webhook(client, order_id, amount)
    assert r.status_code == 200, r.text
    return r


def ready_order(client, cust_h, rest_id, rest_h):
    """Place an order, pay it, then the restaurant accepts and marks it ready."""
    placed = place_order(client, cust_h, rest_id).json()
    oid = placed["id"]
    pay_order(client, oid, placed["total"])
    set_status(client, rest_h, oid, "ACCEPTED")
    set_status(client, rest_h, oid, "READY")
    return oid


def offers(client, rider_id, headers):
    return client.get(f"/api/riders/{rider_id}/offers", headers=headers).json()["offers"]


def accept(client, rider_id, headers, offer_id):
    return client.post(f"/api/riders/{rider_id}/offers/{offer_id}/accept", headers=headers)


def wait_until(fn, timeout=10.0, interval=0.1):
    """Poll until fn() returns something truthy (the dispatch worker runs in the background)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("condition not met in time")