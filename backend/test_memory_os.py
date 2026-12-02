"""Integration coverage for the three-tier Memory OS and write contracts."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from main import app
from memory_mcp import mcp
from memory_os import SQLiteMemory


AUTH = {"Authorization": "Bearer sandbox-test-token-12345"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("KALKI_MEMORY_DB", str(tmp_path / "memory.db"))
    monkeypatch.delenv("QDRANT_URL", raising=False)
    with TestClient(app) as test_client:
        yield test_client


def test_pinned_and_rolling_tiers_persist_and_enforce_idempotency(client) -> None:
    first = client.put(
        "/api/v1/memory/pinned",
        json={"key": "user.preference", "value": "concise updates"},
        headers={**AUTH, "Idempotency-Key": "pin-request-0001"},
    )
    replay = client.put(
        "/api/v1/memory/pinned",
        json={"key": "user.preference", "value": "concise updates"},
        headers={**AUTH, "Idempotency-Key": "pin-request-0001"},
    )
    collision = client.put(
        "/api/v1/memory/pinned",
        json={"key": "user.preference", "value": "different value"},
        headers={**AUTH, "Idempotency-Key": "pin-request-0001"},
    )

    assert first.status_code == 200
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True
    assert replay.json()["updated_at"] == first.json()["updated_at"]
    assert collision.status_code == 409
    assert client.get("/api/v1/memory/pinned/user.preference", headers=AUTH).json()["value"] == "concise updates"

    summary = client.put(
        "/api/v1/memory/summary",
        json={"scope": "session-1", "summary": "Working on KALKI", "expected_revision": 0},
        headers={**AUTH, "Idempotency-Key": "summary-request-0001"},
    )
    stale = client.put(
        "/api/v1/memory/summary",
        json={"scope": "session-1", "summary": "stale overwrite", "expected_revision": 0},
        headers={**AUTH, "Idempotency-Key": "summary-request-0002"},
    )
    assert summary.status_code == 200
    assert summary.json()["revision"] == 1
    assert stale.status_code == 409


def test_chaos_execute_replays_response_and_rejects_key_reuse(client) -> None:
    body = {
        "session_id": "memory-idem-session",
        "idempotency_key": "chaos-request-0001",
        "intent_query": "Diagnose service health",
        "intent_confidence": 0.95,
    }
    first = client.post("/api/v1/chaos/execute", json=body, headers=AUTH)
    replay = client.post("/api/v1/chaos/execute", json=body, headers=AUTH)
    changed = {**body, "intent_query": "Different request with same key"}
    collision = client.post("/api/v1/chaos/execute", json=changed, headers=AUTH)

    assert first.status_code == replay.status_code == 200
    assert first.json() == replay.json()
    assert collision.status_code == 409


def test_graph_tier_fails_explicitly_when_qdrant_is_not_configured(client) -> None:
    response = client.put(
        "/api/v1/memory/graph",
        json={"memory_id": "mem-1", "text": "memory", "vector": [0.1, 0.2]},
        headers=AUTH,
    )
    assert response.status_code == 503


def test_sqlite_pinned_and_summary_survive_new_service_instance(tmp_path) -> None:
    path = tmp_path / "restart.db"
    first = SQLiteMemory(path)
    first.pin("project", "KALKI")
    first.put_summary("session", "Tier 2 summary")

    restarted = SQLiteMemory(path)
    assert restarted.get_pinned("project").value == "KALKI"
    assert restarted.get_summary("session").summary == "Tier 2 summary"


def test_mcp_server_registers_memory_tools() -> None:
    import asyncio

    registered = asyncio.run(mcp.list_tools())
    names = {tool.name for tool in registered}
    assert names == {
        "pin_memory",
        "read_pinned_memory",
        "update_rolling_summary",
        "write_graph_memory",
        "search_graph_memory",
    }
