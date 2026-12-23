from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_root() -> None:
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.json()["service"] == "twiggy-genie"


def test_health_connects_to_postgres() -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["db"] == "connected"
    assert isinstance(body["db_latency_ms"], float)


def test_sse_stream() -> None:
    with client.stream("GET", "/health/sse") as resp:
        assert resp.status_code == 200
        chunks = [line for line in resp.iter_lines() if line.startswith("data:")]
    assert chunks == ["data: tick 1", "data: tick 2", "data: tick 3"]