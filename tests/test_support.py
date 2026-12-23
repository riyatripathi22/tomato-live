import json
import re

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.routers.support import get_llm
from tests.helpers import admin_headers, make_user, pay_order, place_order, set_status


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


class FakeLLM:
    """Stands in for the real model. It speaks the same message format as the Anthropic API."""

    def __init__(self, mode):
        self.mode = mode

    async def complete(self, system, messages, tools):
        if self.mode == "error":
            raise RuntimeError("model is down")
        if self.mode == "no_tools_lie":  # answers without calling any tool
            return {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Your order has been delivered!"}]}
        last = messages[-1]
        if isinstance(last["content"], str):  # first turn: ask for the order details
            order_id = re.search(r"Order id: (\w+)", last["content"]).group(1)
            return {"stop_reason": "tool_use", "content": [
                {"type": "tool_use", "id": "t1", "name": "get_order_details", "input": {"order_id": order_id}}]}
        result = json.loads(last["content"][0]["content"])  # second turn: answer from the tool result
        text = f"Your order is {result['status']}." if self.mode == "grounded" else "Your order has been delivered."
        return {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}


@pytest.fixture()
def use_llm():
    def install(mode):
        app.dependency_overrides[get_llm] = lambda: FakeLLM(mode)
    yield install
    app.dependency_overrides.pop(get_llm, None)


def new_order(client, paid=False, accepted=False, ready=False):
    rest_id, rest_h = make_user(client, "restaurant", lat=50.0, lng=77.0)  # no riders online here
    _, cust_h = make_user(client, "customer")
    placed = place_order(client, cust_h, rest_id).json()
    if paid or accepted or ready:
        pay_order(client, placed["id"], placed["total"])
    if accepted or ready:
        set_status(client, rest_h, placed["id"], "ACCEPTED")
    if ready:
        set_status(client, rest_h, placed["id"], "READY")
    return {"id": placed["id"], "cust_h": cust_h, "rest_h": rest_h}


def ask(client, o, question="Where is my order?", order_id=True):
    body = {"question": question}
    if order_id:
        body["order_id"] = o["id"]
    return client.post("/api/support/ask", json=body, headers=o["cust_h"])


def test_answers_state_the_real_status(client):
    cases = [
        (new_order(client), "PLACED", "waiting for your payment"),
        (new_order(client, paid=True), "PLACED", "waiting for the restaurant"),
        (new_order(client, accepted=True), "ACCEPTED", "preparing"),
        (new_order(client, ready=True), "READY", "finding a rider"),
    ]
    for o, status, phrase in cases:
        r = ask(client, o)
        assert r.status_code == 200
        data = r.json()
        assert data["status"] == status and f"currently {status}" in data["answer"]
        assert phrase in data["answer"] and data["source"] == "rules"
        assert "delivered" not in data["answer"].lower()


def test_cancelled_order(client):
    o = new_order(client)
    set_status(client, o["cust_h"], o["id"], "CANCELLED")
    data = ask(client, o).json()
    assert data["status"] == "CANCELLED" and "cancelled" in data["answer"].lower()


def test_defaults_to_latest_order_and_handles_no_orders(client):
    o = new_order(client)
    assert ask(client, o, order_id=False).json()["order_id"] == o["id"]
    _, fresh_h = make_user(client, "customer")
    r = client.post("/api/support/ask", json={"question": "Where is my order?"}, headers=fresh_h)
    assert r.status_code == 200 and r.json()["order_id"] is None and "do not have any orders" in r.json()["answer"]


def test_cannot_ask_about_someone_elses_order(client):
    o = new_order(client)
    _, other_h = make_user(client, "customer")
    r = client.post("/api/support/ask", json={"question": "Where is it?", "order_id": o["id"]}, headers=other_h)
    assert r.status_code == 404
    assert client.post("/api/support/ask", json={"question": "hi"}).status_code == 401
    assert client.post("/api/support/ask", json={"question": ""}, headers=o["cust_h"]).status_code == 422


def test_why_is_it_late_uses_real_delay_reasons(client, monkeypatch):
    unpaid, accepted, ready = new_order(client), new_order(client, accepted=True), new_order(client, ready=True)
    on_time = ask(client, accepted, "Why is it late?").json()
    assert on_time["delay"]["is_delayed"] is False and "not delayed" in on_time["answer"]

    real_now = __import__("time").time
    monkeypatch.setattr("app.support.delays._now", lambda: real_now() + 1500)  # 25 minutes later
    for o, code in [(unpaid, "PAYMENT_PENDING"), (accepted, "RESTAURANT_PREPARING_SLOW"), (ready, "NO_RIDER_AVAILABLE")]:
        data = ask(client, o, "Why is it late?").json()
        assert data["delay"]["is_delayed"] is True and data["delay"]["reason_code"] == code
        assert "running late" in data["answer"]

    ops = client.get("/api/ops/delays", headers=admin_headers(client)).json()
    assert ops["counts_by_reason"]["PAYMENT_PENDING"] >= 1 and ops["counts_by_reason"]["NO_RIDER_AVAILABLE"] >= 1
    assert {d["order_id"] for d in ops["delayed"]} >= {unpaid["id"], accepted["id"], ready["id"]}


def test_ops_delays_is_admin_only(client):
    o = new_order(client)
    assert client.get("/api/ops/delays", headers=o["cust_h"]).status_code == 403


def test_llm_answer_is_used_when_grounded(client, use_llm):
    use_llm("grounded")
    o = new_order(client, accepted=True)
    data = ask(client, o).json()
    assert data["source"] == "llm" and data["answer"] == "Your order is ACCEPTED."
    assert data["tool_calls"][0]["name"] == "get_order_details"


def test_invented_status_is_rejected(client, use_llm):
    for mode in ["no_tools_lie", "tools_then_lie"]:
        use_llm(mode)
        o = new_order(client, accepted=True)
        data = ask(client, o).json()
        assert data["source"] == "rules" and data["status"] == "ACCEPTED"
        assert "currently ACCEPTED" in data["answer"] and "delivered" not in data["answer"].lower()


def test_llm_failure_falls_back_to_real_data(client, use_llm):
    use_llm("error")
    o = new_order(client, paid=True)
    r = ask(client, o)
    assert r.status_code == 200 and r.json()["source"] == "rules" and "currently PLACED" in r.json()["answer"]


def test_tools_cannot_read_other_peoples_orders(client, use_llm):
    o = new_order(client)
    _, other_h = make_user(client, "customer")
    r = client.post("/api/support/ask", json={"question": "status?", "order_id": o["id"]}, headers=other_h)
    assert r.status_code == 404 and "PLACED" not in r.text