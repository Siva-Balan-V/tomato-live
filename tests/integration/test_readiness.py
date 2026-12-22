from fastapi.testclient import TestClient

from app.main import app


def test_ready_returns_healthy_when_dependencies_available(monkeypatch) -> None:
    monkeypatch.setattr("app.main.check_postgresql", lambda: True)
    monkeypatch.setattr("app.main.check_redis", lambda: True)
    client = TestClient(app)

    response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "services": {"postgresql": "healthy", "redis": "healthy"},
    }


def test_ready_returns_503_when_postgresql_unavailable(monkeypatch) -> None:
    monkeypatch.setattr("app.main.check_postgresql", lambda: False)
    monkeypatch.setattr("app.main.check_redis", lambda: True)
    client = TestClient(app)

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "services": {"postgresql": "unhealthy", "redis": "healthy"},
    }


def test_ready_returns_503_when_redis_unavailable(monkeypatch) -> None:
    monkeypatch.setattr("app.main.check_postgresql", lambda: True)
    monkeypatch.setattr("app.main.check_redis", lambda: False)
    client = TestClient(app)

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "services": {"postgresql": "healthy", "redis": "unhealthy"},
    }


def test_ready_returns_503_when_both_unavailable(monkeypatch) -> None:
    monkeypatch.setattr("app.main.check_postgresql", lambda: False)
    monkeypatch.setattr("app.main.check_redis", lambda: False)
    client = TestClient(app)

    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "services": {"postgresql": "unhealthy", "redis": "unhealthy"},
    }
