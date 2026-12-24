from app import activity


def test_worker_only_polls_the_database_while_the_api_is_in_use(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("app.activity.time.monotonic", lambda: clock[0])
    activity.touch()
    assert activity.is_recent() is True
    clock[0] += activity.ACTIVE_WINDOW_SECONDS - 1
    assert activity.is_recent() is True
    clock[0] += 2  # five minutes without any API call
    assert activity.is_recent() is False
    activity.touch()  # a new request wakes the worker up again
    assert activity.is_recent() is True


def test_health_checks_do_not_count_as_activity(monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:
        monkeypatch.setattr(activity, "_last_activity", -10_000.0)
        assert client.get("/health").status_code == 200
        assert activity.is_recent() is False  # an uptime monitor must not keep the database awake
        client.get("/api/auth/me")
        assert activity.is_recent() is True