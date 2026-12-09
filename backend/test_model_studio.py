import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend import model_studio as ms

HEADERS = {"Authorization": "Bearer integration-test-token-only-1234567890"}
RUN = "/api/v1/model-studio/run"
STATUS = "/api/v1/model-studio/status"


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    for name in tuple(os.environ):
        if name.startswith(("KALKI_LOCAL_", "KALKI_PAID_", "KALKI_FREE_")) or name in (
            "KALKI_OBSERVABILITY", "KALKI_PROMPT_CANARY_PERCENT", "QDRANT_URL", "KALKI_5H_USD_MICROS", "KALKI_WEEK_USD_MICROS"
        ):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("KALKI_MEMORY_DB", str(tmp_path / "kalki.db"))


def payload(**fields):
    return {"run_id": str(uuid4()), "prompt": "local private fixture", **fields}


def configure_paid(monkeypatch, five="1000", week="3000"):
    for key, val in {
        "KALKI_PAID_MODEL": "fixture", "KALKI_PAID_API_KEY": "not-a-key", "KALKI_PAID_ENABLED": "1",
        "KALKI_PAID_RESERVE_USD_MICROS": "1000", "KALKI_5H_USD_MICROS": five, "KALKI_WEEK_USD_MICROS": week,
    }.items():
        monkeypatch.setenv(key, val)


def test_simulator_fails_over_without_dispatch_or_reservation(sandbox, monkeypatch):
    generate = AsyncMock(side_effect=AssertionError("must not dispatch"))
    monkeypatch.setattr(ms.Studio, "generate", generate)
    configure_paid(monkeypatch)
    with TestClient(app) as web:
        assert web.get(STATUS).status_code in (401, 403)
        assert web.post(RUN, json=payload()).status_code in (401, 403)
        result = web.post(RUN, headers=HEADERS, json=payload(allow_remote=True, allow_paid=True,
            simulate_unavailable=["local", "free"])).json()
        assert [a["status"] for a in result["attempts"]] == [
            "simulated_unavailable", "simulated_unavailable", "simulated_success"]
        assert result["selected"] == "paid"
        assert result["reserved_usd_micros"] == web.get(STATUS, headers=HEADERS).json()["reserved_5h"] == 0
    generate.assert_not_called()


def test_live_never_sends_remotely_by_default(sandbox, monkeypatch):
    monkeypatch.setenv("KALKI_FREE_MODEL", "fixture:free")
    monkeypatch.setenv("KALKI_FREE_API_KEY", "not-a-key")
    configure_paid(monkeypatch)
    generate = AsyncMock(side_effect=AssertionError("must not dispatch"))
    monkeypatch.setattr(ms.Studio, "generate", generate)
    with TestClient(app) as web:
        assert web.post(RUN, headers=HEADERS, json=payload(mode="live", route="paid", allow_paid=True)).json()["attempts"][0]["status"] == "remote_not_allowed"
        assert web.post(RUN, headers=HEADERS, json=payload(mode="live", route="paid", allow_remote=True)).json()["attempts"][0]["status"] == "paid_not_allowed"
        assert web.post(RUN, headers=HEADERS, json=payload(mode="live", simulate_unavailable=["paid"])).status_code == 422
    generate.assert_not_called()


def test_local_and_free_wire_payload_through_langchain(sandbox, monkeypatch):
    monkeypatch.setenv("KALKI_LOCAL_MODEL", "test-local")
    monkeypatch.setenv("KALKI_FREE_MODEL", "fixture:free")
    monkeypatch.setenv("KALKI_FREE_API_KEY", "fixture-free-key")
    import json
    calls = []

    def fake_transport(request):
        body = json.loads(request.content)
        calls.append((request, body))
        if request.url.host == "127.0.0.1":
            return httpx.Response(503)
        return httpx.Response(200, json={"id": "mock", "object": "chat.completion", "created": 1, "model": "fixture:free", "choices": [
            {"index": 0, "message": {"role": "assistant", "content": "Provider fixture reply."}, "finish_reason": "stop"}
        ]})

    monkeypatch.setattr(ms.Studio, "http_client", staticmethod(lambda: httpx.AsyncClient(transport=httpx.MockTransport(fake_transport))))
    with TestClient(app) as web:
        result = web.post(RUN, headers=HEADERS, json=payload(mode="live", allow_remote=True)).json()
    assert [str(r.url) for r, _ in calls] == ["http://127.0.0.1:8001/v1" + "/chat/completions", ms.FREE_URL + "/chat/completions"]
    assert calls[1][1]["provider"]["allow_fallbacks"] is False
    assert calls[1][1]["max_tokens"] == 256
    assert result["selected"] == "free" and result["answer"] == "Provider fixture reply."
    assert result["attempts"][0]["status"] == "provider_unavailable"


def test_paid_timeout_sticks_replays_are_rejected_and_budget_is_durable(sandbox, monkeypatch):
    configure_paid(monkeypatch)
    generate = AsyncMock(side_effect=TimeoutError("provider secret"))
    monkeypatch.setattr(ms.Studio, "generate", generate)
    with TestClient(app) as web:
        p = payload(mode="live", route="paid", allow_paid=True, allow_remote=True)
        result = web.post(RUN, headers=HEADERS, json=p)
        assert result.json()["reserved_usd_micros"] == 1000
        assert result.json()["attempts"][0]["status"] == "provider_unavailable"
        assert "provider secret" not in result.text
        assert web.post(RUN, headers=HEADERS, json=p).json()["attempts"][0]["status"] == "duplicate_paid_run"
    with TestClient(app) as web:
        assert web.post(RUN, headers=HEADERS, json={**p, "run_id": str(uuid4())}).json()["attempts"][0]["status"] == "budget_exhausted"
        assert web.get(STATUS, headers=HEADERS).json()["reserved_7d"] == 1000
    generate.assert_awaited_once()


def test_budget_serializes_reservations_and_separate_windows(sandbox, monkeypatch):
    configure_paid(monkeypatch, five="1000", week="1000")
    studio = ms.Studio(os.environ["KALKI_MEMORY_DB"])
    now = 1000000
    monkeypatch.setattr(ms.time, "time", lambda: now)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: studio.reserve(uuid4()), range(8)))
    assert results.count(None) == 1 and results.count("budget_exhausted") == 7
    now += 18001
    assert studio.reserve(uuid4()) == "budget_exhausted"
    with sqlite3.connect(studio.db) as con:
        assert studio.spent(con, now) == (0, 1000)
    now += 604800
    assert studio.reserve(uuid4()) is None


def test_trace_payload_excludes_prompt_and_answer(sandbox, monkeypatch):
    from unittest.mock import Mock
    from datetime import datetime, timezone
    studio = ms.Studio(os.environ["KALKI_MEMORY_DB"])
    studio.trace_client = Mock()
    studio.telemetry = "langsmith"
    run = ms.Run(**payload(mode="live"))
    studio.trace(run, {"selected": "free", "attempts": [{"tier": "free", "status": "answered", "ms": 10}],
                       "new_reservation": 0, "answer": "private model response"}, datetime.now(timezone.utc))
    kwargs = studio.trace_client.create_run.call_args.kwargs
    assert kwargs["inputs"] == {}
    assert run.prompt not in str(kwargs)
    assert "private model response" not in str(kwargs)


def test_paid_stays_unconfigured_without_limits(sandbox, monkeypatch):
    configure_paid(monkeypatch, five="0")
    with TestClient(app) as web:
        assert web.get(STATUS, headers=HEADERS).json()["providers"]["paid"] is None


def test_truncated_output_never_counts_as_answer(sandbox, monkeypatch):
    monkeypatch.setenv("KALKI_LOCAL_MODEL", "fixture")
    def transport(request):
        return httpx.Response(200, json={"id": "mock", "object": "chat.completion", "created": 1, "model": "fixture", "choices": [
            {"index": 0, "message": {"role": "assistant", "content": "Incomplete content"}, "finish_reason": "length"}
        ]})
    monkeypatch.setattr(ms.Studio, "http_client", staticmethod(lambda: httpx.AsyncClient(transport=httpx.MockTransport(transport))))
    with TestClient(app) as web:
        r = web.post(RUN, headers=HEADERS, json=payload(mode="live")).json()
    assert not r["selected"] and r["answer"] == ""
    assert [a["status"] for a in r["attempts"]] == ["response_truncated", "remote_not_allowed", "remote_not_allowed"]


def pilot_examples(studio):
    from uuid import UUID

    sessions = [UUID(int=i) for i in range(1, 1000)]
    candidate = next(s for s in sessions if studio.prompt_version(s) == ms.CANARY_VERSION)
    stable = next(s for s in sessions if studio.prompt_version(s) == ms.STABLE_VERSION)
    return str(candidate), str(stable)


@pytest.mark.parametrize("weight", [None, "0", "invalid", "11"])
def test_canary_off_or_invalid_uses_stable(sandbox, monkeypatch, weight):
    if weight is not None:
        monkeypatch.setenv("KALKI_PROMPT_CANARY_PERCENT", weight)
    with TestClient(app) as web:
        response = web.post(RUN, headers=HEADERS, json=payload(route="local", pilot_session_id=str(uuid4())))
        assert response.status_code == 200
        assert response.json()["prompt_version"] == ms.STABLE_VERSION
        assert web.get(STATUS, headers=HEADERS).json()["prompt_canary_percent"] == 0


def test_assignment_sticky_and_rollback_preserves_stable_default(sandbox, monkeypatch):
    monkeypatch.setenv("KALKI_PROMPT_CANARY_PERCENT", "10")
    generate = AsyncMock(side_effect=AssertionError("simulation must not call the provider"))
    monkeypatch.setattr(ms.Studio, "generate", generate)
    with TestClient(app) as web:
        candidate, stable = pilot_examples(app.state.model_studio)
        for _ in range(3):
            r = web.post(RUN, headers=HEADERS, json=payload(route="local", pilot_session_id=candidate)).json()
            assert r["mode"] == "simulate" and r["prompt_version"] == ms.CANARY_VERSION
        assert web.post(RUN, headers=HEADERS, json=payload(route="local", pilot_session_id=stable)).json()["prompt_version"] == ms.STABLE_VERSION
        assert web.post(RUN, headers=HEADERS, json=payload()).json()["prompt_version"] == ms.STABLE_VERSION
    monkeypatch.setenv("KALKI_PROMPT_CANARY_PERCENT", "0")
    with TestClient(app) as web:
        assert web.post(RUN, headers=HEADERS, json=payload(route="local", pilot_session_id=candidate)).json()["prompt_version"] == ms.STABLE_VERSION
    generate.assert_not_called()


@pytest.mark.parametrize("override", [
    {"route": "auto"}, {"route": "free"}, {"route": "paid"}, {"allow_remote": True}, {"allow_paid": True},
])
def test_pilot_rejects_hosted_or_fallback_routes(sandbox, monkeypatch, override):
    generate = AsyncMock()
    monkeypatch.setattr(ms.Studio, "generate", generate)
    configure_paid(monkeypatch)
    request = payload(route="local", mode="live", pilot_session_id=str(uuid4()))
    with TestClient(app) as web:
        assert web.post(RUN, headers=HEADERS, json={**request, **override}).status_code == 422
        assert web.get(STATUS, headers=HEADERS).json()["reserved_5h"] == 0
    generate.assert_not_called()


def test_live_pilot_changes_only_system_prompt_and_does_not_trace(sandbox, monkeypatch):
    import json
    from unittest.mock import Mock

    monkeypatch.setenv("KALKI_PROMPT_CANARY_PERCENT", "10")
    monkeypatch.setenv("KALKI_LOCAL_MODEL", "same-model")
    configure_paid(monkeypatch)
    calls = []
    def transport(request):
        calls.append(json.loads(request.content))
        assert request.url.host == "127.0.0.1"
        return httpx.Response(200, json={"id": "mock", "object": "chat.completion", "created": 1, "model": "same-model", "choices": [
            {"index": 0, "message": {"role": "assistant", "content": "ठीक।"}, "finish_reason": "stop"}
        ]})

    monkeypatch.setattr(ms.Studio, "http_client", staticmethod(lambda: httpx.AsyncClient(transport=httpx.MockTransport(transport))))
    trace = Mock()
    monkeypatch.setattr(ms.Studio, "trace", trace)
    with TestClient(app) as web:
        app.state.model_studio.trace_client = object()
        candidate, stable = pilot_examples(app.state.model_studio)
        for session in (stable, candidate):
            r = web.post(RUN, headers=HEADERS, json=payload(route="local", mode="live", pilot_session_id=session))
            assert r.status_code == 200 and r.json()["selected"] == "local"
            assert r.json()["reserved_usd_micros"] == 0
            assert session not in r.text
    assert calls[0]["messages"][0]["content"] == ms.SYSTEM
    assert calls[1]["messages"][0]["content"] == ms.CANARY_SYSTEM
    calls[1]["messages"][0]["content"] = ms.SYSTEM
    assert calls[0] == calls[1]
    trace.assert_not_called()


def test_live_pilot_rejects_non_loopback_local_provider(sandbox, monkeypatch):
    monkeypatch.setenv("KALKI_LOCAL_MODEL", "fixture")
    monkeypatch.setenv("KALKI_LOCAL_BASE_URL", "https://example.invalid/v1")
    generate = AsyncMock()
    monkeypatch.setattr(ms.Studio, "generate", generate)
    with TestClient(app) as web:
        r = web.post(RUN, headers=HEADERS, json=payload(route="local", mode="live", pilot_session_id=str(uuid4())))
        assert r.status_code == 422
    generate.assert_not_called()


def test_misconfigured_local_route_stays_off_network_without_hosted_consent(sandbox, monkeypatch):
    monkeypatch.setenv("KALKI_LOCAL_MODEL", "fixture-local")
    monkeypatch.setenv("KALKI_LOCAL_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("KALKI_FREE_MODEL", "fixture:free")
    monkeypatch.setenv("KALKI_FREE_API_KEY", "fixture-free-key")
    configure_paid(monkeypatch)
    generate = AsyncMock(return_value="Synthetic free result.")
    monkeypatch.setattr(ms.Studio, "generate", generate)

    with TestClient(app) as web:
        status = web.get(STATUS, headers=HEADERS).json()
        assert status["providers"]["local"] is None
        denied = web.post(RUN, headers=HEADERS, json=payload(mode="live")).json()
        assert denied["selected"] is None
        assert [row["status"] for row in denied["attempts"]] == [
            "local_endpoint_rejected", "remote_not_allowed", "remote_not_allowed",
        ]
        generate.assert_not_awaited()

        consented = web.post(RUN, headers=HEADERS, json=payload(mode="live", allow_remote=True)).json()
        assert consented["selected"] == "free"
        assert [row["status"] for row in consented["attempts"]] == ["local_endpoint_rejected", "answered"]
        assert consented["reserved_usd_micros"] == 0
        assert web.get(STATUS, headers=HEADERS).json()["reserved_5h"] == 0
    generate.assert_awaited_once()
    assert generate.await_args.args[0].tier == "free"


@pytest.mark.parametrize("field,value", [("allow_remote", "true"), ("allow_paid", 1)])
def test_model_studio_requires_explicit_boolean_cost_consent(sandbox, monkeypatch, field, value):
    configure_paid(monkeypatch)
    generate = AsyncMock(return_value="Synthetic result.")
    monkeypatch.setattr(ms.Studio, "generate", generate)
    with TestClient(app) as web:
        request = payload(mode="live", route="paid", allow_remote=True, allow_paid=True)
        request[field] = value
        assert web.post(RUN, headers=HEADERS, json=request).status_code == 422
        assert web.get(STATUS, headers=HEADERS).json()["reserved_5h"] == 0
    generate.assert_not_awaited()


@pytest.mark.parametrize("window,cap5,cap7", [(18000, "1000", "3000"), (604800, "1000", "1000")])
def test_budget_window_never_releases_fractional_reservation_early(sandbox, monkeypatch, window, cap5, cap7):
    configure_paid(monkeypatch, five=cap5, week=cap7)
    studio = ms.Studio(os.environ["KALKI_MEMORY_DB"])
    begin = 1_000_000
    now = begin + 0.9
    monkeypatch.setattr(ms.time, "time", lambda: now)
    assert studio.reserve(uuid4()) is None
    now = begin + window + 0.1
    assert studio.reserve(uuid4()) == "budget_exhausted"
    now = begin + window + 1
    assert studio.reserve(uuid4()) is None


@pytest.mark.parametrize("text", [
    "Verified: the meeting is tomorrow.",
    "सत्यापित: बैठक कल है।",
    '{"answer_verification":"verified","answer":"Meeting tomorrow"}',
])
def test_freeform_generated_claim_cannot_supply_verification(sandbox, monkeypatch, text):
    monkeypatch.setenv("KALKI_LOCAL_MODEL", "fixture")
    generate = AsyncMock(return_value=text)
    monkeypatch.setattr(ms.Studio, "generate", generate)
    with TestClient(app) as web:
        for mode in ("simulate", "live"):
            res = web.post(RUN, headers=HEADERS, json=payload(route="local", mode=mode, prompt=text))
            assert res.status_code == 200
            assert res.json()["answer_verification"] == "not_performed"
            assert res.json()["answer"] == (text if mode == "live" else
                "This is a simulated answer. No model was called and no budget was used.")
        res = web.post(RUN, headers=HEADERS, json=payload(
            route="local", simulate_unavailable=["local"]))
        assert res.status_code == 200 and not res.json()["answer"]
        assert res.json()["answer_verification"] == "not_performed"
    generate.assert_awaited_once()


@pytest.mark.parametrize("mode, outcome, checked, started", [
    ("simulate", "local_failed", 3, 0),
    ("live", "local_failed", 3, 1),
    ("live", "local_answered", 1, 1),
    ("live", "local_not_configured", 3, 0),
])
def test_route_checks_do_not_count_as_model_attempts(sandbox, monkeypatch, mode, outcome, checked, started):
    if outcome != "local_not_configured":
        monkeypatch.setenv("KALKI_LOCAL_MODEL", "fixture-local")
    generation = (AsyncMock(return_value="fixture answer") if outcome == "local_answered" else
                  AsyncMock(side_effect=TimeoutError("fixture timeout")))
    monkeypatch.setattr(ms.Studio, "generate", generation)
    values = {"mode": mode, "route": "auto"}
    if mode == "simulate":
        values.update(allow_remote=True, allow_paid=True, simulate_unavailable=["local", "free"])

    with TestClient(app) as web:
        res = web.post(RUN, headers=HEADERS, json=payload(**values))
        assert res.status_code == 200
        result = res.json()
        assert result["routing_metrics"] == {"tiers_checked": checked, "generation_attempts": started}
        assert len(result["attempts"]) == checked
        assert all(type(attempt["ms"]) is int and attempt["ms"] >= 0 for attempt in result["attempts"])
        assert result["reserved_usd_micros"] == web.get(STATUS, headers=HEADERS).json()["reserved_5h"] == 0
        if mode == "simulate":
            assert result["selected"] == "paid"  # fixture selection, never billed
    assert generation.await_count == started
    if started:
        assert generation.await_args.args[0].tier == "local"


@pytest.mark.parametrize("sink", ["langsmith", "langfuse"])
def test_trace_uses_same_nested_allowlist_for_both_sinks(sandbox, sink):
    from datetime import datetime, timezone
    from unittest.mock import MagicMock

    studio = ms.Studio(os.environ["KALKI_MEMORY_DB"])
    studio.trace_client = MagicMock()
    studio.telemetry = sink
    run = ms.Run(**payload(mode="live"))
    studio.trace(run, {
        "selected": "private-selected-marker",
        "answer": "private-answer-marker",
        "attempts": [
            {"tier": "local", "status": "provider_unavailable", "ms": 18,
             "provider": {"error": "private-error-marker"}},
            {"tier": "local", "status": "answered", "ms": 19},
            {"tier": "free", "status": "private-status-marker", "ms": "private-timing-marker"},
            {"tier": "private-tier-marker", "status": "answered", "ms": 12},
        ],
        "new_reservation": "private-budget-marker",
    }, datetime.now(timezone.utc))
    if sink == "langsmith":
        call = studio.trace_client.create_run.call_args.kwargs
        assert call["inputs"] == {}
        summary = call["outputs"]
    else:
        summary = studio.trace_client.start_as_current_observation.call_args.kwargs["metadata"]
    assert summary == {
        "selected": "none",
        "attempts": [
            {"tier": "local", "status": "provider_unavailable", "ms": 18},
            {"tier": "free", "status": "unknown"},
        ],
    }
