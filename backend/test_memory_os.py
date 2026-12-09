"""Integration coverage for the three-tier Memory OS and write contracts."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from main import app
import memory_mcp
from memory_mcp import mcp
from memory_os import MemoryCoordinator, QdrantGraphMemory, SQLiteMemory
from knowledge_index import LocalKnowledgeIndex


AUTH = {"Authorization": "Bearer integration-test-token-only-1234567890"}
APPROVAL = {"X-KALKI-Approval-Token": "integration-approval-token-only-1234567890", "X-KALKI-Approver": "test-operator"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("KALKI_MEMORY_DB", str(tmp_path / "memory.db"))
    monkeypatch.setenv("QDRANT_URL", "memory://")
    monkeypatch.setenv("QDRANT_VECTOR_SIZE", "3")
    with TestClient(app) as test_client:
        yield test_client


def test_pinned_and_rolling_tiers_persist_and_enforce_idempotency(client) -> None:
    unapproved = client.put(
        "/api/v1/memory/pinned",
        json={"key": "user.preference", "value": "unauthorized write"},
        headers={**AUTH, "Idempotency-Key": "pin-no-approval-01"},
    )
    assert unapproved.status_code == 403
    first = client.put(
        "/api/v1/memory/pinned",
        json={"key": "user.preference", "value": "concise updates"},
        headers={**AUTH, **APPROVAL, "Idempotency-Key": "pin-request-0001"},
    )
    replay = client.put(
        "/api/v1/memory/pinned",
        json={"key": "user.preference", "value": "concise updates"},
        headers={**AUTH, **APPROVAL, "Idempotency-Key": "pin-request-0001"},
    )
    collision = client.put(
        "/api/v1/memory/pinned",
        json={"key": "user.preference", "value": "different value"},
        headers={**AUTH, **APPROVAL, "Idempotency-Key": "pin-request-0001"},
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
    client.app.state.memory_graph = None
    response = client.put(
        "/api/v1/memory/graph",
        json={"memory_id": "mem-1", "text": "memory", "vector": [0.1, 0.2]},
        headers=AUTH,
    )
    assert response.status_code == 503


def test_graph_memory_api_contract_round_trips_through_qdrant(client) -> None:
    stored = client.put(
        "/api/v1/memory/graph",
        json={
            "memory_id": "api-memory-1",
            "text": "FastAPI and MCP share memory contracts",
            "vector": [1.0, 0.0, 0.0],
            "entities": ["FastAPI", "MCP"],
            "relations": [{"source": "FastAPI", "relation": "shares", "target": "MCP"}],
        },
        headers=AUTH,
    )
    results = client.post(
        "/api/v1/memory/graph/search",
        json={"vector": [1.0, 0.0, 0.0], "limit": 1},
        headers=AUTH,
    )
    assert stored.status_code == 202
    assert stored.json()["stored"] is True
    assert results.status_code == 200
    assert results.json()[0]["id"] == "api-memory-1"


def test_recall_assembles_all_three_memory_tiers(client) -> None:
    pinned = client.put(
        "/api/v1/memory/pinned",
        json={"key": "project.name", "value": "KALKI"},
        headers={**AUTH, **APPROVAL, "Idempotency-Key": "recall-pin-request-001"},
    )
    summary = client.put(
        "/api/v1/memory/summary",
        json={"scope": "project-kalki", "summary": "Build a governed Super-Agent OS."},
        headers={**AUTH, "Idempotency-Key": "recall-summary-request-01"},
    )
    graph = client.put(
        "/api/v1/memory/graph",
        json={
            "memory_id": "recall-graph-1",
            "text": "Memory tiers share a context assembly contract.",
            "vector": [1.0, 0.0, 0.0],
            "entities": ["KALKI", "Memory OS"],
        },
        headers=AUTH,
    )
    recalled = client.post(
        "/api/v1/memory/recall",
        json={"scope": "project-kalki", "query_vector": [1.0, 0.0, 0.0]},
        headers=AUTH,
    )

    assert pinned.status_code == summary.status_code == 200
    assert graph.status_code == 202
    assert recalled.status_code == 200
    context = recalled.json()
    assert context["pinned_state"][0]["value"] == "KALKI"
    assert context["rolling_summary"]["summary"] == "Build a governed Super-Agent OS."
    assert context["graph_memories"][0]["id"] == "recall-graph-1"
    assert context["graph_status"] == "searched"


def test_sqlite_pinned_and_summary_survive_new_service_instance(tmp_path) -> None:
    path = tmp_path / "restart.db"
    first = SQLiteMemory(path)
    first.pin("project", "KALKI")
    first.put_summary("session", "Tier 2 summary")

    restarted = SQLiteMemory(path)
    assert restarted.get_pinned("project").value == "KALKI"
    assert restarted.get_summary("session").summary == "Tier 2 summary"


def test_default_mcp_server_registers_only_read_tools() -> None:
    import asyncio

    registered = asyncio.run(mcp.list_tools())
    names = {tool.name for tool in registered}
    assert names == {"read_pinned_memory", "recall_memory", "search_graph_memory", "search_documents"}


def test_mcp_recall_tool_assembles_pinned_and_rolling_tiers(tmp_path, monkeypatch) -> None:
    store = SQLiteMemory(tmp_path / "mcp-memory.db")
    monkeypatch.setattr(memory_mcp, "memory", store)
    monkeypatch.setattr(memory_mcp, "memory_os", MemoryCoordinator(store))
    proposal = memory_mcp.propose_pinned_memory("project.name", "KALKI", "mcp-pin-request-0001")
    assert store.get_pinned("project.name") is None
    assert proposal["status"] == "pending"
    store.resolve_pin_proposal(proposal["proposal_id"], approver="test-operator", approve=True)
    memory_mcp.update_rolling_summary(
        "project-kalki", "A governed Super-Agent OS.", "mcp-summary-request-01"
    )

    context = memory_mcp.recall_memory("project-kalki")
    assert context["pinned_state"][0]["value"] == "KALKI"
    assert context["rolling_summary"]["summary"] == "A governed Super-Agent OS."
    assert context["graph_status"] == "not_requested"


def test_qdrant_graph_tier_upserts_and_searches_relationship_payloads() -> None:
    client = QdrantClient(":memory:")
    graph = QdrantGraphMemory(client, collection="memory-test", vector_size=3)
    graph.ensure_collection()
    graph.upsert(
        memory_id="mem-kalki-1",
        text="KALKI connects the memory tiers",
        vector=[1.0, 0.0, 0.0],
        entities=["KALKI", "Memory OS"],
        relations=[{"source": "KALKI", "relation": "uses", "target": "Memory OS"}],
        metadata={"tier": 3},
    )
    graph.upsert(
        memory_id="mem-kalki-2",
        text="The same KALKI entity links this note",
        vector=[0.0, 1.0, 0.0],
        relations=[{"source": "KALKI", "relation": "references", "target": "a second note"}],
    )

    hits = graph.search(vector=[1.0, 0.0, 0.0], limit=1)
    assert hits[0]["id"] == "mem-kalki-1"
    assert hits[0]["entities"] == ["KALKI", "Memory OS"]
    assert hits[0]["relations"][0]["target"] == "Memory OS"
    expanded = graph.search(vector=[1.0, 0.0, 0.0], limit=2)
    assert expanded[1]["id"] == "mem-kalki-2"
    assert expanded[1]["retrieval_path"] == "entity_graph"
    assert expanded[1]["matched_entities"] == ["KALKI"]
    with pytest.raises(ValueError, match="dimension"):
        graph.search(vector=[1.0, 0.0])
    client.close()


def test_document_index_http_contract_and_auth(client) -> None:
    payload = {"document_id": "doc-1", "source_uri": "file://doc-1", "content": "SQLite FTS5 provenance test"}
    assert client.put("/api/v1/memory/documents", json=payload).status_code == 403
    indexed = client.put("/api/v1/memory/documents", json=payload, headers=AUTH)
    replay = client.put("/api/v1/memory/documents", json=payload, headers=AUTH)
    found = client.post("/api/v1/memory/documents/search", json={"query": "FTS5 provenance"}, headers=AUTH)
    assert indexed.status_code == 200 and indexed.json()["changed"] is True
    assert replay.json()["changed"] is False
    assert found.status_code == 200
    assert found.json()[0]["document_id"] == "doc-1"
    assert found.json()[0]["content_hash"] == indexed.json()["content_hash"]
    assert found.json()[0]["source_uri"] == payload["source_uri"]


def test_document_index_fastapi_and_mcp_share_contract_and_storage(client, monkeypatch) -> None:
    shared_index = LocalKnowledgeIndex(client.app.state.memory_sqlite.database_path)
    monkeypatch.setattr(memory_mcp, "knowledge", shared_index)
    from_http = {"document_id": "http-source", "source_uri": "fixture://http", "content": "Shared SQLite FTS evidence from FastAPI", "metadata": {"claim_class": "SOURCE_REPORTED", "rights_status": "citation_only", "source_system": "drive", "namespace": "parampara_content"}}
    indexed = client.put("/api/v1/memory/documents", json=from_http, headers=AUTH)
    assert indexed.status_code == 200
    assert client.post("/api/v1/memory/documents/search", json={"query": "FastAPI evidence"}, headers=AUTH).json() == []
    mcp_http_result = memory_mcp.search_documents("FastAPI evidence", namespace="parampara_content")[0]
    assert mcp_http_result["content_hash"] == indexed.json()["content_hash"]
    assert mcp_http_result["metadata"] == indexed.json()["metadata"]

    via_mcp = memory_mcp.index_document("mcp-source", "fixture://mcp", "Shared SQLite FTS evidence from stdio MCP", {"claim_class": "OPEN", "rights_status": "unknown", "namespace": "kalki_core"})
    http_results = client.post("/api/v1/memory/documents/search", json={"query": "stdio MCP", "namespace": "kalki_core"}, headers=AUTH)
    assert http_results.status_code == 200
    assert http_results.json()[0]["document_id"] == "mcp-source"
    assert http_results.json()[0]["content_hash"] == via_mcp["content_hash"]
    assert http_results.json()[0]["metadata"] == via_mcp["metadata"]
    assert memory_mcp.delete_document("mcp-source")["deleted"] is True
    assert client.post("/api/v1/memory/documents/search", json={"query": "stdio MCP", "namespace": "kalki_core"}, headers=AUTH).json() == []


def test_pinned_proposal_requires_separate_approval_and_is_audited(client) -> None:
    proposed = client.post(
        "/api/v1/memory/pinned/proposals",
        json={"key": "user.preference", "value": "use concise summaries"},
        headers={**AUTH, "Idempotency-Key": "proposal-request-01"},
    )
    assert proposed.status_code == 202
    proposal = proposed.json()
    assert proposal["status"] == "pending"
    assert client.get("/api/v1/memory/pinned/proposals", headers=AUTH).json()[0]["proposal_id"] == proposal["proposal_id"]
    assert client.get("/api/v1/memory/pinned/user.preference", headers=AUTH).status_code == 404
    denied = client.post(f"/api/v1/memory/pinned/proposals/{proposal['proposal_id']}/approve", headers=AUTH)
    approved = client.post(f"/api/v1/memory/pinned/proposals/{proposal['proposal_id']}/approve", headers={**AUTH, **APPROVAL})
    replay = client.post(f"/api/v1/memory/pinned/proposals/{proposal['proposal_id']}/approve", headers={**AUTH, **APPROVAL})
    assert denied.status_code == 403
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert client.get("/api/v1/memory/pinned/user.preference", headers=AUTH).json()["value"] == "use concise summaries"


def test_pinned_direct_write_fails_closed_without_distinct_approval_credential(client, monkeypatch) -> None:
    monkeypatch.setenv("KALKI_MEMORY_APPROVAL_TOKEN", AUTH["Authorization"].removeprefix("Bearer "))
    response = client.put(
        "/api/v1/memory/pinned",
        json={"key": "security", "value": "same token is not a second factor"},
        headers={**AUTH, **APPROVAL, "Idempotency-Key": "pin-same-token-001"},
    )
    assert response.status_code == 503


def test_compact_search_preserves_scope_and_provenance_without_metadata(client, monkeypatch):
    index = LocalKnowledgeIndex(client.app.state.memory_sqlite.database_path)
    monkeypatch.setattr(memory_mcp, "knowledge", index)
    index.index("core", "fixture://core", "shared lookup public example")
    index.index(
        "story", "fixture://story", "shared lookup story example",
        {"namespace": "story", "drive_path": "fixture-folder-marker", "rights_status": "licensed"},
    )
    endpoint = "/api/v1/memory/documents/search"
    scoped = {"query": "shared", "namespace": "story"}
    full = client.post(endpoint, json=scoped, headers=AUTH)
    assert full.status_code == 200
    (detailed,) = full.json()
    assert detailed["document_id"] == "story"
    assert detailed["metadata"]["drive_path"] == "fixture-folder-marker"
    expected = {key: value for key, value in detailed.items() if key != "metadata"}

    compact = client.post(endpoint, json={**scoped, "include_metadata": False}, headers=AUTH)
    assert compact.status_code == 200 and compact.json() == [expected]
    assert memory_mcp.search_documents(**scoped, include_metadata=False) == [expected]
    assert memory_mcp.search_documents(**scoped) == [detailed]
    assert "fixture-folder-marker" not in compact.text
    assert client.post(endpoint, json={**scoped, "include_metadata": False}).status_code == 403
    empty = client.post(endpoint, json={**scoped, "namespace": "empty", "include_metadata": False}, headers=AUTH)
    assert empty.status_code == 200 and empty.json() == []
