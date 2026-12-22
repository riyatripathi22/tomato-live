import time
import uuid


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


def ready_order(client, cust_h, rest_id, rest_h):
    """Place an order and move it to READY (the restaurant accepts, then marks it ready)."""
    oid = place_order(client, cust_h, rest_id).json()["id"]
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