import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from tests.helpers import accept, offers, pay_order, place_order, set_status, wait_until


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def bearer(actor):
    return {"Authorization": f"Bearer {actor['token']}"}


def test_actors_have_the_documented_shape(client):
    r = client.post("/api/eval/actors", json={
        "riders": 3, "restaurants": 2, "customers": 4, "near": {"lat": 33.0, "lng": 77.0}, "rider_capacity": 3})
    assert r.status_code == 200
    data = r.json()
    assert len(data["riders"]) == 3 and len(data["restaurants"]) == 2 and len(data["customers"]) == 4
    assert set(data["riders"][0]) == {"id", "token", "capacity"} and data["riders"][0]["capacity"] == 3
    assert set(data["restaurants"][0]) == {"id", "token"} and set(data["customers"][0]) == {"id", "token"}


def test_actors_can_run_a_whole_order(client):
    data = client.post("/api/eval/actors", json={
        "riders": 2, "restaurants": 1, "customers": 1, "near": {"lat": 34.0, "lng": 77.0}}).json()
    rider, restaurant, customer = data["riders"][0], data["restaurants"][0], data["customers"][0]
    placed = place_order(client, bearer(customer), restaurant["id"]).json()
    pay_order(client, placed["id"], placed["total"])
    assert set_status(client, bearer(restaurant), placed["id"], "ACCEPTED").status_code == 200
    assert set_status(client, bearer(restaurant), placed["id"], "READY").status_code == 200

    # The riders were placed near the restaurant and are already online, so one of them is offered the order.
    def offered():
        for r in data["riders"]:
            found = offers(client, r["id"], bearer(r))
            if found:
                return r, found[0]

    who, offer = wait_until(offered)
    assert offer["order_id"] == placed["id"]
    assert accept(client, who["id"], bearer(who), offer["offer_id"]).status_code == 200


def test_limits_and_the_env_flag(client, monkeypatch):
    assert client.post("/api/eval/actors", json={"riders": 501}).status_code == 422
    assert client.post("/api/eval/actors", json={"rider_capacity": 0}).status_code == 422
    monkeypatch.setattr(settings, "enable_eval", False)
    assert client.post("/api/eval/actors", json={"riders": 1}).status_code == 404