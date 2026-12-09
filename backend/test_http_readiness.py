from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from main import app


@pytest.fixture
def config(tmp_path, monkeypatch):
    db = tmp_path / "readiness-private.db"
    monkeypatch.setenv("KALKI_MEMORY_DB", str(db))
    monkeypatch.setenv("SANDBOX_BEARER_TOKEN", "synthetic-readiness-fixture-123456789")
    monkeypatch.delenv("QDRANT_URL", raising=False)
    return db


def test_ready_after_lifespan_does_not_claim_external_dependencies(config):
    with TestClient(app) as client:
        r = client.get("/ready")
        assert r.status_code == 200
        assert r.headers["cache-control"] == "no-store"
        assert r.json() == {
            "status": "ready",
            "checks": {
                "sqlite_read": "ok",
                "bearer_config": "ok",
                "graph_memory": "disabled",
                "mcp_stdio": "not_checked_by_http",
            },
        }


@pytest.mark.parametrize("token", [None, "too-short", "replace-with-a-random-local-token"])
def test_readiness_rejects_missing_or_invalid_bearer(config, monkeypatch, token):
    if token is None:
        monkeypatch.delenv("SANDBOX_BEARER_TOKEN")
    else:
        monkeypatch.setenv("SANDBOX_BEARER_TOKEN", token)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        r = client.get("/ready")
        assert r.status_code == 503
        assert r.json()["checks"]["bearer_config"] == "invalid"
        assert not token or token not in r.text


def test_lost_database_is_not_recreated_and_does_not_leak_path(config):
    with TestClient(app) as client:
        Path(config).unlink()
        r = client.get("/ready")
        assert r.status_code == 503
        assert r.json()["checks"]["sqlite_read"] == "unavailable"
        assert str(config) not in r.text
        assert not config.exists()


def test_readiness_labels_graph_as_startup_only(config, monkeypatch):
    monkeypatch.setenv("QDRANT_URL", "memory://")
    with TestClient(app) as client:
        r = client.get("/ready")
        assert r.status_code == 200
        assert r.json()["checks"]["graph_memory"] == "initialized_at_startup"
        assert r.json()["checks"]["mcp_stdio"] == "not_checked_by_http"
