import os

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


def test_register_login_me(client):
    r = client.post("/api/auth/register", json={"email": "a@b.com", "name": "A", "password": "password123", "role": "customer"})
    assert r.status_code == 201
    token = r.json()["token"]
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).json()["role"] == "customer"
    assert client.post("/api/auth/login", json={"email": "a@b.com", "password": "password123"}).status_code == 200


def test_duplicate_and_validation_use_same_error_format(client):
    dup = client.post("/api/auth/register", json={"email": "a@b.com", "name": "A", "password": "password123", "role": "customer"})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "email_taken"
    bad = client.post("/api/auth/register", json={"email": "nope", "name": "", "password": "x", "role": "admin"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "validation_error"


def test_no_token_and_wrong_password(client):
    assert client.get("/api/auth/me").status_code == 401
    assert client.post("/api/auth/login", json={"email": "a@b.com", "password": "wrongpass1"}).status_code == 401