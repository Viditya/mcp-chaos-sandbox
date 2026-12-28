"""Spec R4 & Gate G5 tests: bounded ingress, pre-start deadline expiry, and retry-storm guard."""
from __future__ import annotations

import random
import sqlite3
import time
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

import backend.main as main
from backend.admission import AdmissionController
from backend.memory_os import SQLiteMemory
from backend.run_ledger import RunLane, RunLedger, WorkerEvent
from backend.schemas import SandboxTaskRequest


TOKEN = "spec-r4-test-token-1234567890-abcdef"


def _setup_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, admission: AdmissionController | None = None):
    db_path = tmp_path / "r4.db"
    monkeypatch.setenv("SANDBOX_BEARER_TOKEN", TOKEN)
    monkeypatch.setenv("KALKI_MEMORY_DB", str(db_path))
    monkeypatch.setattr(main.app.state, "memory_sqlite", SQLiteMemory(str(db_path)), raising=False)
    monkeypatch.setattr(main.app.state, "run_ledger", RunLedger(str(db_path)), raising=False)
    monkeypatch.setattr(
        main.app.state,
        "admission_controller",
        admission if admission is not None else AdmissionController(rng=random.Random(7)),
        raising=False,
    )
    return db_path, {"Authorization": f"Bearer {TOKEN}"}


def test_immutable_deadline_and_lane_plus_legacy_migration(tmp_path: Path):
    db_path = tmp_path / "legacy.db"
    SQLiteMemory(str(db_path))
    with sqlite3.connect(db_path) as db:
        db.executescript("""
          CREATE TABLE chaos_runs (
            run_id TEXT PRIMARY KEY,
            request_key TEXT NOT NULL UNIQUE,
            lease_until REAL NOT NULL
          );
          CREATE TABLE chaos_run_events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL REFERENCES chaos_runs(run_id),
            kind TEXT NOT NULL,
            at REAL NOT NULL,
            UNIQUE(run_id, kind)
          );
        """)
        db.execute(
            "INSERT INTO idempotency_records (operation,idempotency_key,request_hash,response_json,status,created_at) "
            "VALUES ('chaos_execute','old-key','old-hash','{}','processing',10)"
        )
        db.execute("INSERT INTO chaos_runs (run_id,request_key,lease_until) VALUES ('old-run','old-key',20)")
        db.execute("INSERT INTO chaos_run_events (run_id,kind,at) VALUES ('old-run','claimed',10)")

    now = 100.0
    ledger = RunLedger(str(db_path), lambda: now)
    legacy = ledger.status("old-run")
    assert legacy["lane"] == "interactive"
    assert legacy["deadline_at"] is None

    claimed = ledger.claim("async-job", "hash-1", lane=RunLane.ASYNC, deadline_at=125.0)
    assert claimed.status == "claimed"
    status = ledger.status(claimed.run_id)
    assert status["lane"] == "async"
    assert status["deadline_at"] == 125.0

    with sqlite3.connect(db_path) as db:
        col_names = [row[1] for row in db.execute("PRAGMA table_info(chaos_runs)")]
        assert col_names == ["run_id", "request_key", "lease_until"]
        # Pre-Spec-R4 / pre-Stop rollback binaries insert positionally into 3-column chaos_runs.
        db.execute(
            "INSERT INTO idempotency_records (operation,idempotency_key,request_hash,response_json,status,created_at) "
            "VALUES ('chaos_execute','rollback-key','rollback-hash','{}','processing',15)"
        )
        db.execute("INSERT INTO chaos_runs VALUES ('rollback-run','rollback-key',25)")
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("UPDATE chaos_run_options SET deadline_at=999 WHERE run_id=?", (claimed.run_id,))
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("UPDATE chaos_run_options SET lane='interactive' WHERE run_id=?", (claimed.run_id,))

    assert ledger.status("rollback-run")["lane"] == "interactive"
    assert ledger.status("rollback-run")["deadline_at"] is None

    with pytest.raises(ValueError, match="interactive"):
        ledger.claim("bad-lane", "hash-2", lane="batch")


def test_g5_pre_start_deadline_short_circuits_with_zero_execution(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _, headers = _setup_app(tmp_path, monkeypatch)
    client = TestClient(main.app)

    gate_calls = 0
    worker_calls = 0

    def spy_gate(req):
        nonlocal gate_calls
        gate_calls += 1
        return ("proceed", "ok")

    async def spy_worker(fn):
        nonlocal worker_calls
        worker_calls += 1
        return await fn()

    monkeypatch.setattr(main.gatekeeper, "evaluate", spy_gate)
    monkeypatch.setattr(main, "execute_with_chaos_harness", spy_worker)

    past_deadline = time.time() - 5.0
    body = {
        "session_id": "g5-expired",
        "idempotency_key": "g5-expired-key",
        "intent_query": "Should expire before starting",
        "intent_confidence": 0.99,
        "lane": "async",
        "deadline_at": past_deadline,
    }
    resp = client.post("/api/v1/chaos/execute", json=body, headers=headers)
    assert resp.status_code == 504
    assert resp.headers.get("Cache-Control") == "no-store"
    run_id = resp.headers["X-KALKI-Run-ID"]

    assert gate_calls == 0
    assert worker_calls == 0

    status = client.get(f"/api/v1/runs/{run_id}", headers=headers)
    assert status.status_code == 200
    data = status.json()
    assert data["execution"] == "expired_before_start"
    assert data["delivery"] == "unknown"
    assert data["lane"] == "async"
    assert data["deadline_at"] == pytest.approx(past_deadline)
    assert data["lease_until"] == 0
    assert [e["kind"] for e in data["events"]] == ["claimed", "expired_before_start"]

    # Subsequent retry or Stop must never execute or overwrite expired_before_start.
    ledger = main.app.state.run_ledger
    assert not ledger.record_gate_evaluated(body["idempotency_key"], run_id)
    assert not ledger.record_worker_event(body["idempotency_key"], run_id, WorkerEvent.STARTED)
    assert not ledger.record_deadline(body["idempotency_key"], run_id)
    assert not ledger.complete(body["idempotency_key"], run_id, {"late": True})
    ledger.stop(run_id)
    assert ledger.status(run_id) == data


def test_g5_ingress_saturation_sheds_fast_with_503_and_retry_after(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    admission = AdmissionController(
        max_in_flight=1,
        max_retries_per_fingerprint=2,
        base_backoff_seconds=0.5,
        max_backoff_seconds=2.0,
        rng=random.Random(1),
    )
    _, headers = _setup_app(tmp_path, monkeypatch, admission=admission)
    # Occupy the single WIP slot directly to simulate saturated ingress (C > R).
    acquired, _ = admission.try_acquire()
    assert acquired
    assert admission.in_flight == 1

    client = TestClient(main.app)
    for i in range(5):
        resp = client.post(
            "/api/v1/chaos/execute",
            json={
                "session_id": f"g5-shed-{i}",
                "idempotency_key": f"g5-shed-key-{i}",
                "intent_query": "Should be shed immediately",
                "intent_confidence": 0.99,
            },
            headers=headers,
        )
        assert resp.status_code == 503
        assert resp.headers.get("Cache-Control") == "no-store"
        assert int(resp.headers["Retry-After"]) >= 1
        assert "X-KALKI-Run-ID" not in resp.headers

    assert admission.in_flight == 1
    assert admission.shed_total == 5
    admission.release()
    assert admission.in_flight == 0


def test_g5_retry_storm_dedupe_budget_and_full_jitter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    clock = [100.0]
    admission = AdmissionController(
        max_in_flight=4,
        max_retries_per_fingerprint=2,
        base_backoff_seconds=0.5,
        max_backoff_seconds=4.0,
        retry_window_seconds=30.0,
        max_tracked_fingerprints=3,
        clock=lambda: clock[0],
        rng=random.Random(42),
    )
    _, headers = _setup_app(tmp_path, monkeypatch, admission=admission)
    client = TestClient(main.app)

    # Seed an active open lease with the same fingerprint as the incoming flood.
    body = {
        "session_id": "g5-storm",
        "idempotency_key": "g5-storm-key",
        "intent_query": "Simulated timeout retry storm",
        "intent_confidence": 0.99,
    }
    req = SandboxTaskRequest(**body)
    request_hash = main._canonical_request_hash(req)
    claimed = main.app.state.run_ledger.claim(body["idempotency_key"], request_hash)
    assert claimed.status == "claimed"

    statuses = []
    retry_afters = []
    for _ in range(6):
        resp = client.post("/api/v1/chaos/execute", json=body, headers=headers)
        statuses.append(resp.status_code)
        retry_afters.append(int(resp.headers["Retry-After"]))
        assert resp.headers["X-KALKI-Run-ID"] == claimed.run_id

    # First 2 duplicate retries return 409; next 4 are throttled with 429.
    assert statuses == [409, 409, 429, 429, 429, 429]
    assert all(val >= 1 for val in retry_afters)
    assert admission.retry_limited_total == 4
    assert admission.in_flight == 0

    # Window reset frees budget again; memory tracking stays bounded.
    clock[0] += 31.0
    after_window = client.post("/api/v1/chaos/execute", json=body, headers=headers)
    assert after_window.status_code == 409

    for i in range(10):
        admission.record_duplicate_retry(f"fp-{i}")
    assert admission.tracked_fingerprints <= 3

    # Full-jitter backoff stays strictly inside [0, min(cap, base * 2^(attempt-1))].
    for attempt in range(1, 8):
        ceiling = min(4.0, 0.5 * (2 ** (attempt - 1)))
        sample = admission.full_jitter_backoff(attempt)
        assert 0.0 <= sample <= ceiling


def test_canonical_hash_matches_pre_spec_r4_when_optional_fields_omitted():
    import hashlib
    import json

    legacy_body = {
        "session_id": "legacy-s1",
        "idempotency_key": "legacy-k1",
        "intent_query": "Legacy payload hash parity",
        "intent_confidence": 0.9,
        "target_sandbox": "mcp-core",
        "chaos_config": None,
    }
    legacy_canonical = json.dumps(legacy_body, sort_keys=True, separators=(",", ":"))
    legacy_hash = hashlib.sha256(legacy_canonical.encode()).hexdigest()

    parsed = SandboxTaskRequest(**{k: v for k, v in legacy_body.items() if v is not None})
    assert main._canonical_request_hash(parsed) == legacy_hash

    explicit_interactive = SandboxTaskRequest(
        **{k: v for k, v in legacy_body.items() if v is not None}, lane="interactive"
    )
    assert main._canonical_request_hash(explicit_interactive) == legacy_hash

    async_parsed = SandboxTaskRequest(**{k: v for k, v in legacy_body.items() if v is not None}, lane="async")
    assert main._canonical_request_hash(async_parsed) != legacy_hash


def test_atomic_claim_expiry_and_terminal_409_omits_retry_after(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _, headers = _setup_app(tmp_path, monkeypatch)
    client = TestClient(main.app)

    body = {
        "session_id": "g5-atomic",
        "idempotency_key": "g5-atomic-key-1",
        "intent_query": "Should expire atomically at claim",
        "intent_confidence": 0.99,
        "deadline_at": time.time() - 2.0,
    }
    first = client.post("/api/v1/chaos/execute", json=body, headers=headers)
    assert first.status_code == 504
    assert "Retry-After" not in first.headers
    run_id = first.headers["X-KALKI-Run-ID"]

    second = client.post("/api/v1/chaos/execute", json=body, headers=headers)
    assert second.status_code == 409
    assert second.headers["X-KALKI-Run-ID"] == run_id
    assert "Retry-After" not in second.headers


def test_verify_aggregator_rejects_non_finite_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _, headers = _setup_app(tmp_path, monkeypatch)
    client = TestClient(main.app)
    resp = client.post(
        "/api/v1/chaos/verify-aggregator?experiment_id=e1&aggregator_reported_sum=NaN",
        json=[1.0, 2.0],
        headers=headers,
    )
    assert resp.status_code == 422
    resp_inf = client.post(
        "/api/v1/chaos/verify-aggregator?experiment_id=e1&aggregator_reported_sum=Infinity",
        json=[1.0, 2.0],
        headers=headers,
    )
    assert resp_inf.status_code == 422
