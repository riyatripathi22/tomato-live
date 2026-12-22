import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def make_rider(client):
    email = f"rider-{uuid.uuid4().hex[:8]}@t.com"
    d = client.post("/api/auth/register", json={"email": email, "name": "R", "password": "password123", "role": "rider"}).json()
    return d["user"]["id"], {"Authorization": f"Bearer {d['token']}"}


def admin_headers(client):
    d = client.post("/api/auth/login", json={"email": "admin@test.com", "password": "adminpass123"}).json()
    return {"Authorization": f"Bearer {d['token']}"}


def ping(client, rider_id, headers, lat, lng):
    return client.post(f"/api/riders/{rider_id}/location", json={"lat": lat, "lng": lng}, headers=headers)


def test_ping_and_read_back(client):
    rid, h = make_rider(client)
    r = ping(client, rid, h, 28.4595, 77.0266)
    assert r.status_code == 200 and r.json()["online"] is True
    loc = client.get(f"/api/riders/{rid}/location", headers=h).json()
    assert abs(loc["lat"] - 28.4595) < 0.001 and abs(loc["lng"] - 77.0266) < 0.001


def test_rider_cannot_update_someone_elses_location(client):
    _, h1 = make_rider(client)
    rid2, _ = make_rider(client)
    assert ping(client, rid2, h1, 28.4, 77.0).status_code == 403


def test_invalid_coordinates_rejected(client):
    rid, h = make_rider(client)
    r = ping(client, rid, h, 123.0, 77.0)
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"


def test_nearest_riders_sorted_by_distance(client):
    admin = admin_headers(client)
    near_id, near_h = make_rider(client)
    mid_id, mid_h = make_rider(client)
    far_id, far_h = make_rider(client)
    # Around lat 19.0 so other tests' riders are not in range (0.01 degree of latitude is about 1.1 km)
    ping(client, far_id, far_h, 19.0400, 72.8777)   # about 4.4 km away
    ping(client, near_id, near_h, 19.0010, 72.8777)  # about 0.1 km away
    ping(client, mid_id, mid_h, 19.0090, 72.8777)   # about 1.0 km away
    r = client.get("/api/riders/nearby", params={"lat": 19.0, "lng": 72.8777, "radius_km": 10}, headers=admin)
    assert [x["rider_id"] for x in r.json()] == [near_id, mid_id, far_id]
    small = client.get("/api/riders/nearby", params={"lat": 19.0, "lng": 72.8777, "radius_km": 0.5}, headers=admin).json()
    assert [x["rider_id"] for x in small] == [near_id]


def test_nearby_is_admin_only(client):
    _, h = make_rider(client)
    assert client.get("/api/riders/nearby", params={"lat": 1, "lng": 1}, headers=h).status_code == 403


def test_silent_rider_goes_offline_after_60_seconds(client, monkeypatch):
    # The background worker also removes silent riders (sweep). Pause it here, because this test
    # moves the clock forward and must not race with that clean-up.
    monkeypatch.setattr("app.dispatch.SWEEP_EVERY_SECONDS", 10**9)
    admin = admin_headers(client)
    a_id, a_h = make_rider(client)
    b_id, b_h = make_rider(client)
    monkeypatch.setattr("app.locations._now", lambda: 1000.0)
    ping(client, a_id, a_h, 10.0, 10.0)
    monkeypatch.setattr("app.locations._now", lambda: 1030.0)
    ping(client, b_id, b_h, 10.0, 10.0)
    monkeypatch.setattr("app.locations._now", lambda: 1070.0)  # A silent 70 s, B silent 40 s
    online = [x["rider_id"] for x in client.get("/api/riders/nearby", params={"lat": 10, "lng": 10}, headers=admin).json()]
    assert b_id in online and a_id not in online
    assert client.get(f"/api/riders/{a_id}/location", headers=a_h).json()["online"] is False