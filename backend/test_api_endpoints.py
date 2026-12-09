"""
test_api_endpoints.py — Integration test suite for FastAPI + FastMCP endpoints.
"""

import pytest
from pathlib import Path
from fastapi.testclient import TestClient
from main import app

client = TestClient(app)
AUTH_HEADERS = {"Authorization": "Bearer integration-test-token-only-1234567890"}


def test_health_check_endpoint() -> None:
    """Verifies /health returns healthy status and environment configuration."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert data["sandbox_mode"] == "docker-cloud-microvm"
    assert "environment" in data


def test_mcp_register_tool_auth_required() -> None:
    """Verifies that tool registration requires valid bearer token."""
    contract = {
        "tool_name": "db_query",
        "description": "Executes read-only SQL queries against the database.",
        "allowed_scopes": ["sandbox:read"],
    }
    # No auth header -> 401
    resp_no_auth = client.post("/api/v1/mcp/register-tool", json=contract)
    assert resp_no_auth.status_code in (401, 403)

    # Valid auth header -> 200
    resp_authed = client.post("/api/v1/mcp/register-tool", json=contract, headers=AUTH_HEADERS)
    assert resp_authed.status_code == 200
    assert resp_authed.json()["registered"] is True
    assert resp_authed.json()["tool_name"] == "db_query"


def test_mcp_register_tool_rejects_wrong_token() -> None:
    contract = {
        "tool_name": "db_query",
        "description": "Executes read-only SQL queries against the database.",
        "allowed_scopes": ["sandbox:read"],
    }
    response = client.post(
        "/api/v1/mcp/register-tool",
        json=contract,
        headers={"Authorization": "Bearer another-long-but-wrong-token"},
    )
    assert response.status_code == 401


def test_mcp_register_tool_fails_closed_without_configured_token(monkeypatch) -> None:
    monkeypatch.delenv("SANDBOX_BEARER_TOKEN", raising=False)
    contract = {
        "tool_name": "db_query",
        "description": "Executes read-only SQL queries against the database.",
        "allowed_scopes": ["sandbox:read"],
    }
    response = client.post(
        "/api/v1/mcp/register-tool",
        json=contract,
        headers=AUTH_HEADERS,
    )
    assert response.status_code == 503


def test_aggregator_ground_truth_interception() -> None:
    """Verifies that the verifier catches aggregator value corruption and overrides it."""
    url = (
        "/api/v1/chaos/verify-aggregator"
        "?experiment_id=exp-integration-test"
        "&aggregator_reported_sum=600.00"
        "&fault_triggered_in_run=true"
    )
    worker_outputs = [120.50, 45.25, 84.25]  # sum is 250.00
    response = client.post(url, json=worker_outputs, headers=AUTH_HEADERS)
    assert response.status_code == 200
    data = response.json()
    assert data["ground_truth_sum"] == 250.0
    assert data["aggregator_reported_sum"] == 600.0
    assert data["stage_validation_passed"] is False
    assert data["final_verified_value"] == 250.0
    assert "Aggregator Value Fault intercepted" in data["remediation_note"]


def test_chaos_execute_clean_run() -> None:
    """Verifies executing a tool task with clean baseline configuration."""
    payload = {
        "session_id": "test-session-1",
        "idempotency_key": "idem-99998888",
        "intent_query": "Diagnose network latency",
        "intent_confidence": 0.95,
        "chaos_config": {
            "experiment_id": "clean-exp",
            "fault_category": "none",
            "strategy": "single",
            "target_call_index": 1,
        },
    }
    response = client.post("/api/v1/chaos/execute", json=payload, headers=AUTH_HEADERS)
    assert response.status_code == 200
    data = response.json()
    assert data["session_id"] == "test-session-1"
    assert data["gatekeeper_action"] == "proceed"
    assert data["recovered"] is True


def test_frontend_root_static_serving() -> None:
    """Verifies that GET / serves the built React frontend application."""
    if not (Path(__file__).resolve().parent.parent / "frontend" / "dist").exists():
        pytest.skip("Build the frontend before checking static dashboard delivery.")
    response = client.get("/")
    assert response.status_code == 200
    assert "<!DOCTYPE html>" in response.text
    assert "root" in response.text


def test_chaos_run_status_tracks_persistence_not_delivery(tmp_path, monkeypatch):
    from main import app
    from memory_os import SQLiteMemory

    monkeypatch.setattr(app.state, "memory_sqlite", SQLiteMemory(tmp_path / "test.db"), raising=False)
    monkeypatch.setattr(app.state, "run_ledger", None, raising=False)
    payload = {
        "session_id": "run-status-test", "idempotency_key": "run-status-replay",
        "intent_query": "Synthetic example", "intent_confidence": .98,
    }
    result = client.post("/api/v1/chaos/execute", json=payload, headers=AUTH_HEADERS)
    assert result.status_code == 200, result.text
    rid = result.headers["X-KALKI-Run-ID"]
    assert client.get(f"/api/v1/runs/{rid}").status_code in (401, 403)
    status = client.get(f"/api/v1/runs/{rid}", headers=AUTH_HEADERS)
    assert status.headers["cache-control"] == "no-store"
    assert status.json()["execution"] == "result_saved"
    assert status.json()["delivery"] == "unknown"
    assert "Synthetic example" not in status.text
    again = client.post("/api/v1/chaos/execute", json=payload, headers=AUTH_HEADERS)
    assert again.headers["X-KALKI-Run-ID"] == rid
    assert again.json() == result.json()
    conflict = client.post("/api/v1/chaos/execute", json={**payload,"intent_query":"changed"}, headers=AUTH_HEADERS)
    assert conflict.status_code == 409
    assert "X-KALKI-Run-ID" not in conflict.headers


def test_chaos_monitor_simulation_has_explicit_completion() -> None:
    """EOF on its own must not be mistaken for a successful demo."""
    response = client.get("/api/v1/chaos/stream?session_id=monitor-demo")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    frames = response.text.strip().split("\n\n")
    assert len(frames) == 5
    assert all(frame.startswith("data: ") for frame in frames[:4])
    assert frames[-1] == "event: demo-complete\ndata: {}"
    assert "x-kalki-run-id" not in response.headers


def test_fixed_dashboard_fixture_replays_after_reopening_storage(tmp_path, monkeypatch) -> None:
    from memory_os import SQLiteMemory

    database = tmp_path / "dashboard.db"
    monkeypatch.setattr(app.state, "memory_sqlite", SQLiteMemory(database), raising=False)
    monkeypatch.setattr(app.state, "run_ledger", None, raising=False)
    key = "a11e4ccd-cc12-4bfa-8032-2433f6c91042"
    fixture = {
        "session_id": key, "idempotency_key": key,
        "intent_query": "KALKI dashboard fixed synthetic fixture v1",
        "intent_confidence": 1, "target_sandbox": "chaos-harness",
    }
    lost = client.post("/api/v1/chaos/execute", json=fixture, headers=AUTH_HEADERS)
    assert lost.status_code == 200
    # Simulate the caller losing the reply, and reopen the persistent store.
    app.state.memory_sqlite = SQLiteMemory(database)
    app.state.run_ledger = None
    replay = client.post("/api/v1/chaos/execute", json=fixture, headers=AUTH_HEADERS)
    assert replay.status_code == 200 and replay.json() == lost.json()
    run_id = replay.headers["X-KALKI-Run-ID"]
    assert run_id == lost.headers["X-KALKI-Run-ID"]
    status = client.get(f"/api/v1/runs/{run_id}", headers=AUTH_HEADERS).json()
    assert status["execution"] == "result_saved"
    assert status["delivery"] == "unknown"
    assert [event["kind"] for event in status["events"]] == ["claimed", "gate_evaluated", "worker_started", "worker_returned", "result_saved"]

def test_gate_only_fallback_does_not_claim_a_worker(tmp_path, monkeypatch):
    from memory_os import SQLiteMemory

    monkeypatch.setattr(app.state, "memory_sqlite", SQLiteMemory(tmp_path / "fallback.db"), raising=False)
    monkeypatch.setattr(app.state, "run_ledger", None, raising=False)
    response = client.post("/api/v1/chaos/execute", json={
        "session_id": "worker-evidence-fallback",
        "idempotency_key": "worker-evidence-fallback",
        "intent_query": "Low confidence synthetic fixture", "intent_confidence": 0.2,
        "target_sandbox": "chaos-harness",
    }, headers=AUTH_HEADERS)
    assert response.status_code == 200
    assert response.json()["gatekeeper_action"] != "proceed"
    run = client.get(f"/api/v1/runs/{response.headers['X-KALKI-Run-ID']}", headers=AUTH_HEADERS).json()
    assert run["execution"] == "result_saved"
    assert [e["kind"] for e in run["events"]] == ["claimed", "gate_evaluated", "result_saved"]


@pytest.mark.parametrize("swallow_cancellation", [False, True])
def test_synthetic_deadline_records_stop_without_commit_or_retry(tmp_path, monkeypatch, swallow_cancellation):
    import asyncio
    import main
    from memory_os import SQLiteMemory

    db = tmp_path / "deadline.db"
    monkeypatch.setattr(app.state, "memory_sqlite", SQLiteMemory(db), raising=False)
    monkeypatch.setattr(app.state, "run_ledger", None, raising=False)
    monkeypatch.setattr(main, "SYNTHETIC_DEADLINE_SECONDS", 0.05, raising=False)
    invoked, cancelled = [], []
    run_harness = main.execute_with_chaos_harness

    async def delayed(worker):
        invoked.append(True)
        result = await run_harness(worker)
        try:
            await asyncio.wait_for(asyncio.Event().wait(), timeout=0.5)
        except asyncio.CancelledError:
            cancelled.append(True)
            if swallow_cancellation:
                return result
            raise
        except TimeoutError:
            pass
        return result

    monkeypatch.setattr(main, "execute_with_chaos_harness", delayed)
    path = "/api/v1/chaos/execute"
    payload = {"session_id": "deadline-fixture", "idempotency_key": "deadline-fixture",
               "intent_query": "Synthetic deadline fixture", "intent_confidence": 1,
               "target_sandbox": "chaos-harness"}
    response = client.post(path, json=payload, headers=AUTH_HEADERS)
    assert response.status_code == 504
    assert response.headers["Cache-Control"] == "no-store"
    rid = response.headers["X-KALKI-Run-ID"]
    assert cancelled == [True]

    # Reopen persistent state. An incomplete run is not reclaimed or replayed.
    app.state.memory_sqlite = SQLiteMemory(db)
    app.state.run_ledger = None
    retry = client.post(path, json=payload, headers=AUTH_HEADERS)
    assert retry.status_code == 409 and retry.headers["X-KALKI-Run-ID"] == rid
    assert invoked == [True]
    run = client.get(f"/api/v1/runs/{rid}", headers=AUTH_HEADERS).json()
    assert run["execution"] == "needs_reconciliation"
    assert run["delivery"] == "unknown"
    assert [event["kind"] for event in run["events"]] == [
        "claimed", "gate_evaluated", "worker_started", "worker_returned",
        "execution_deadline_reached",
    ]
    assert not main._run_ledger().complete(payload["idempotency_key"], rid, {"late": True})


def test_http_startup_does_not_count_as_mcp_handshake(tmp_path, monkeypatch):
    monkeypatch.setenv("KALKI_MEMORY_DB", str(tmp_path / "http-only.db"))
    monkeypatch.delenv("QDRANT_URL", raising=False)
    with TestClient(app) as started:
        health = started.get("/health").json()
        assert health["status"] == "healthy"
        assert health["mcp_session_ready"] is False
        assert health["mcp"] == {"transport": "stdio", "status": "not_checked_by_http"}


@pytest.mark.parametrize("lang,confirmation,unknown", [("hi", "नहीं", "अज्ञात"), ("en", "NO", "UNKNOWN")])
def test_delivery_answer_for_a_saved_run_has_only_external_evidence(tmp_path, monkeypatch, lang, confirmation, unknown):
    from memory_os import SQLiteMemory

    monkeypatch.setattr(app.state, "memory_sqlite", SQLiteMemory(tmp_path / "delivery.db"), raising=False)
    monkeypatch.setattr(app.state, "run_ledger", None, raising=False)
    distractor = ("07 अप्रैल को भेजा, 09 अप्रैल को मिला" if lang == "hi" else
                  "Dispatched April 7, delivered April 9")
    payload = {"session_id": "receipt-test", "idempotency_key": "receipt-test",
               "intent_query": "Synthetic free text: " + distractor,
               "intent_confidence": 1}
    saved = client.post("/api/v1/chaos/execute", json=payload, headers=AUTH_HEADERS)
    assert saved.status_code == 200
    rid = saved.headers["X-KALKI-Run-ID"]
    path = f"/api/v1/runs/{rid}/delivery-answer"
    assert client.get(path).status_code in (401, 403)
    for field, expected in (("verified", confirmation), ("date", unknown), ("quantity", unknown)):
        reply = client.get(path, headers=AUTH_HEADERS,
                           params={"field": field, "lang": lang, "confirmed_date": "2026-04-07",
                                   "dispatched_on": "2026-04-07", "reason": "verified_by_user", "delivery": "verified"})
        assert reply.status_code == 200
        assert reply.headers["cache-control"] == "no-store"
        assert reply.json() == {"run_id": rid, "field": field, "lang": lang, "delivery": "unknown",
                                "reason": "synthetic_no_external_receipt", "answer": expected}
    missing = client.get("/api/v1/runs/00000000-0000-0000-0000-000000000000/delivery-answer",
                         headers=AUTH_HEADERS)
    assert missing.status_code == 404 and missing.headers["cache-control"] == "no-store"
    assert client.get(path, params={"field": "arbitrary"}, headers=AUTH_HEADERS).status_code == 422
    assert client.get(path, params={"lang": "fr"}, headers=AUTH_HEADERS).status_code == 422
