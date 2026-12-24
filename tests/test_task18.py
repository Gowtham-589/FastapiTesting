import time

import pytest
from fastapi.testclient import TestClient

import Task18 as relay


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(relay, "DB", tmp_path / "task18-test.sqlite3")
    with TestClient(relay.app) as test_client:
        yield test_client, {"x-api-key": relay.KEY}


def test_demo_home_and_config(client):
    test_client, _ = client
    home = test_client.get("/")
    config = test_client.get("/config")

    assert home.status_code == 200
    assert "Relay Chat" in home.text
    assert config.json() == {"live": False, "key": relay.KEY}


def test_chat_stream_is_persisted_with_usage(client, monkeypatch):
    test_client, headers = client

    async def fake_provider(contents):
        assert contents[-1]["parts"][0]["text"] == "Hi"
        yield "Hello"
        yield " there"
        yield (4, 2)

    monkeypatch.setattr(relay, "provider", fake_provider)
    session_id = test_client.post("/sessions", headers=headers).json()["id"]
    response = test_client.post(
        f"/sessions/{session_id}/chat", headers=headers, json={"content": "Hi"}
    )

    assert response.status_code == 200
    assert response.text == "Hello there"
    messages = test_client.get(
        f"/sessions/{session_id}/messages", headers=headers
    ).json()
    assert [(item["role"], item["content"]) for item in messages] == [
        ("user", "Hi"),
        ("assistant", "Hello there"),
    ]
    usage = test_client.get(
        f"/sessions/{session_id}/usage", headers=headers
    ).json()
    assert usage == {
        "input_tokens": 4,
        "output_tokens": 2,
        "total_tokens": 6,
        "estimated_cost_usd": 0,
    }


def test_invalid_key_is_rejected(client):
    test_client, _ = client
    response = test_client.get("/sessions", headers={"x-api-key": "wrong"})

    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid API key"}


def test_delete_session_removes_its_history(client, monkeypatch):
    test_client, headers = client

    async def fake_provider(contents):
        yield "Hello"
        yield (1, 1)

    monkeypatch.setattr(relay, "provider", fake_provider)
    session_id = test_client.post("/sessions", headers=headers).json()["id"]
    test_client.post(
        f"/sessions/{session_id}/chat", headers=headers, json={"content": "Hi"}
    )

    deleted = test_client.delete(f"/sessions/{session_id}", headers=headers)

    assert deleted.status_code == 204
    assert test_client.get(
        f"/sessions/{session_id}/messages", headers=headers
    ).status_code == 404


def test_twenty_first_live_request_returns_429(client, monkeypatch):
    test_client, headers = client
    monkeypatch.setattr(relay, "LIMIT", 20)
    monkeypatch.setattr(relay, "WINDOW", 3600)
    session_id = test_client.post("/sessions", headers=headers).json()["id"]
    with relay.db() as conn:
        conn.executemany("INSERT INTO requests VALUES (?)", [(time.time(),)] * 20)

    response = test_client.post(
        f"/sessions/{session_id}/chat", headers=headers, json={"content": "Hi"}
    )

    assert response.status_code == 429
    assert response.json() == {"detail": "Rate limit exceeded"}
    assert response.headers["Retry-After"].isdigit()
