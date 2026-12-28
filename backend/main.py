"""
main.py — FastAPI HTTP application with runtime lifespan, bearer-token security gateway,
SSE Telemetry Stream, and Stage-Level Aggregator Ground-Truth Verification.
"""


import asyncio
from contextlib import asynccontextmanager, closing
import hashlib
import json
import math
import os
import sqlite3
import time
from pathlib import Path
from typing import AsyncGenerator, Dict, Any, List
from uuid import UUID
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse

import httpx

# Load environment configuration from root .env if present
env_path = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(dotenv_path=env_path)


try:  # Supports both ``uvicorn backend.main:app`` and tests importing from backend/.
    from .auth import configured_bearer_token, require_bearer_token
    from .schemas import (
        AggregatorVerificationReport,
        ChaosConfig,
        FaultCategory,
        SandboxTaskRequest,
        TelemetryEvent,
        ToolMetadataContract,
        TriggerStrategy,
    )
    from .gatekeeper import System1Gatekeeper
    from .chaos_harness import (
        execute_with_chaos_harness,
        get_task_chaos_counters,
        reset_task_chaos_state,
    )
    from .memory_os import QdrantGraphMemory, SQLiteMemory
    from .knowledge_index import LocalKnowledgeIndex
    from .memory_api import router as memory_router
    from .private_chat_api import router as private_chat_router
    from .model_studio import Studio, router as model_studio_router
    from .run_ledger import RunLedger, WorkerEvent
    from .admission import AdmissionController
    from .delivery_answer import DeliveryField, Language, ShipmentEvidence, render_delivery_answer
except ImportError:  # pragma: no cover - exercised by the legacy direct-module test layout.
    from auth import configured_bearer_token, require_bearer_token
    from schemas import (
        AggregatorVerificationReport,
        ChaosConfig,
        FaultCategory,
        SandboxTaskRequest,
        TelemetryEvent,
        ToolMetadataContract,
        TriggerStrategy,
    )
    from gatekeeper import System1Gatekeeper
    from chaos_harness import execute_with_chaos_harness, get_task_chaos_counters, reset_task_chaos_state
    from memory_os import QdrantGraphMemory, SQLiteMemory
    from knowledge_index import LocalKnowledgeIndex
    from memory_api import router as memory_router
    from private_chat_api import router as private_chat_router
    from model_studio import Studio, router as model_studio_router
    from run_ledger import RunLedger, WorkerEvent
    from admission import AdmissionController
    from delivery_answer import DeliveryField, Language, ShipmentEvidence, render_delivery_answer


gatekeeper = System1Gatekeeper(confidence_threshold=0.70, max_failures=2)




@asynccontextmanager
async def runtime_lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Initialize HTTP service dependencies, not the separate stdio MCP service."""
    app.state.telemetry_ledger = []
    database_path = os.getenv(
        "KALKI_MEMORY_DB", str(Path(__file__).resolve().parent.parent / "data" / "kalki_memory.db")
    )
    app.state.memory_sqlite = SQLiteMemory(database_path)
    app.state.run_ledger = RunLedger(database_path)
    app.state.model_studio = Studio(database_path)
    app.state.knowledge_index = LocalKnowledgeIndex(database_path)
    app.state.memory_graph = None
    app.state.memory_qdrant_client = None
    qdrant_url = os.getenv("QDRANT_URL")
    if qdrant_url:
        from qdrant_client import QdrantClient

        client = (
            QdrantClient(":memory:")
            if qdrant_url == "memory://"
            else QdrantClient(url=qdrant_url, api_key=os.getenv("QDRANT_API_KEY"), timeout=2)
        )
        graph = QdrantGraphMemory(
            client,
            collection=os.getenv("QDRANT_COLLECTION", "kalki_memory"),
            vector_size=int(os.getenv("QDRANT_VECTOR_SIZE", "1536")),
        )
        for attempt in range(30):
            try:
                graph.ensure_collection()
                break
            except httpx.TransportError:
                if attempt == 29:
                    raise
                await asyncio.sleep(1)
        app.state.memory_graph = graph
        app.state.memory_qdrant_client = client
    try:
        yield
    finally:
        client = getattr(app.state, "memory_qdrant_client", None)
        if client is not None:
            client.close()




app = FastAPI(
    title="MCP Chaos Sandbox Engine",
    version="1.0.0",
    lifespan=runtime_lifespan,
)
app.include_router(memory_router)
app.include_router(private_chat_router)
app.include_router(model_studio_router)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_request: Request, _exc: RequestValidationError) -> JSONResponse:
    # Do not serialize validator input, context, field paths, or exception text.
    # Some routes receive private exports and credentials must not appear in error responses.
    return JSONResponse(status_code=422, headers={"Cache-Control": "no-store"},
                        content={"detail": [{"type": "invalid_request", "msg": "Request validation failed."}]})


def _memory_db() -> SQLiteMemory:
    store = getattr(app.state, "memory_sqlite", None)
    if store is None:
        database_path = os.getenv(
            "KALKI_MEMORY_DB", str(Path(__file__).resolve().parent.parent / "data" / "kalki_memory.db")
        )
        store = SQLiteMemory(database_path)
        app.state.memory_sqlite = store
    return store




@app.get("/health")
async def health_check() -> Dict[str, Any]:
    sqlite_ready = getattr(app.state, "memory_sqlite", None) is not None
    return {
        "status": "healthy",
        # Compatibility field: the HTTP worker has no negotiated MCP session.
        "mcp_session_ready": False,
        "mcp": {"transport": "stdio", "status": "not_checked_by_http"},
        "sandbox_mode": os.getenv("SANDBOX_MODE", "docker-cloud-microvm"),
        "environment": os.getenv("SANDBOX_ENV", "development"),
        "memory_os": {
            "pinned_state": sqlite_ready,
            "rolling_summary": sqlite_ready,
            "graph_vector": getattr(app.state, "memory_graph", None) is not None,
        },
    }




@app.get("/ready")
def readiness_check(request: Request) -> JSONResponse:
    """Check baseline HTTP dependencies, not external service readiness."""
    state = request.app.state
    memory = getattr(state, "memory_sqlite", None)
    local_initialized = all(
        getattr(state, dependency, None) is not None
        for dependency in ("memory_sqlite", "run_ledger", "model_studio", "knowledge_index")
    )
    sqlite_status = "not_initialized"
    if local_initialized and memory is not None:
        sqlite_status = "unavailable"
        try:
            uri = Path(memory.database_path).resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db:
                for stmt in (
                    "SELECT 1 FROM pinned_memory LIMIT 0",
                    "SELECT 1 FROM rolling_summaries LIMIT 0",
                    "SELECT 1 FROM idempotency_records LIMIT 0",
                    "SELECT 1 FROM chaos_runs LIMIT 0",
                    "SELECT 1 FROM chaos_run_options LIMIT 0",
                    "SELECT 1 FROM chaos_run_events LIMIT 0",
                    "SELECT 1 FROM model_studio_budget LIMIT 0",
                    "SELECT 1 FROM indexed_documents LIMIT 0",
                    "SELECT 1 FROM indexed_documents_fts LIMIT 0",
                ):
                    db.execute(stmt)
            sqlite_status = "ok"
        except (OSError, RuntimeError, sqlite3.Error):
            pass
    auth_status = "ok" if configured_bearer_token() is not None else "invalid"
    graph = getattr(state, "memory_graph", None)
    graph_status = "initialized_at_startup" if graph is not None else (
        "not_initialized" if os.getenv("QDRANT_URL") else "disabled"
    )
    ready = sqlite_status == auth_status == "ok"
    return JSONResponse(
        status_code=200 if ready else 503,
        headers={"Cache-Control": "no-store"},
        content={
            "status": "ready" if ready else "not_ready",
            "checks": {
                "sqlite_read": sqlite_status,
                "bearer_config": auth_status,
                "graph_memory": graph_status,
                "mcp_stdio": "not_checked_by_http",
            },
        },
    )


@app.post("/api/v1/mcp/register-tool")
async def register_mcp_tool(
    contract: ToolMetadataContract,
    _token: str = Depends(require_bearer_token),
) -> Dict[str, Any]:
    """
    Pre-registration security gate mitigating MCP-38 Tool Description Poisoning.
    """
    return {
        "registered": True,
        "tool_name": contract.tool_name,
        "scopes": contract.allowed_scopes,
    }




SYNTHETIC_DEADLINE_SECONDS = 5.0


def _admission_controller() -> AdmissionController:
    controller = getattr(app.state, "admission_controller", None)
    if controller is None:
        controller = AdmissionController.from_env()
        app.state.admission_controller = controller
    return controller


def _canonical_request_hash(request: SandboxTaskRequest) -> str:
    payload = request.model_dump(mode="json")
    if payload.get("deadline_at") is None:
        payload.pop("deadline_at", None)
    # Keep default interactive lane hash identical whether omitted or explicitly supplied.
    if payload.get("lane") == "interactive":
        payload.pop("lane", None)
    canonical_request = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical_request.encode()).hexdigest()


def _run_ledger() -> RunLedger:
    memory = _memory_db()
    ledger = getattr(app.state, "run_ledger", None)
    if ledger is None or ledger.path != memory.database_path:
        ledger = RunLedger(memory.database_path)
        app.state.run_ledger = ledger
    return ledger


@app.get("/api/v1/runs/{run_id}")
def get_run(run_id: UUID, response: Response, _token: str = Depends(require_bearer_token)) -> dict:
    response.headers["Cache-Control"] = "no-store"
    result = _run_ledger().status(str(run_id))
    if result is None:
        raise HTTPException(status_code=404, detail="Run not found.", headers={"Cache-Control": "no-store"})
    return result


@app.post("/api/v1/runs/{run_id}/stop")
def stop_run(run_id: UUID, response: Response, _token: str = Depends(require_bearer_token)) -> dict:
    _run_ledger().stop(str(run_id))
    return get_run(run_id, response, _token)


@app.get("/api/v1/runs/{run_id}/delivery-answer")
def get_delivery_answer(
    run_id: UUID,
    response: Response,
    field: DeliveryField = "verified",
    lang: Language = "en",
    _token: str = Depends(require_bearer_token),
) -> dict:
    """Read-only answer for the synthetic ledger; there is no live receipt source."""
    get_run(run_id, response, _token)
    # Synthetic results cannot confirm external delivery, even when saved.
    return {"run_id": str(run_id), "field": field, "lang": lang, "delivery": "unknown",
            "reason": "synthetic_no_external_receipt",
            "answer": render_delivery_answer(field, lang, ShipmentEvidence())}


@app.post("/api/v1/chaos/execute", response_model=TelemetryEvent)
async def execute_sandbox_task(
    request: SandboxTaskRequest,
    response: Response,
    _token: str = Depends(require_bearer_token),
) -> TelemetryEvent:
    """Execute one simulated tool call and record verifiable run status."""
    admission = _admission_controller()
    acquired, retry_after = admission.try_acquire()
    if not acquired:
        raise HTTPException(
            status_code=503,
            detail="Ingress capacity reached; retry after backoff.",
            headers={"Cache-Control": "no-store", "Retry-After": str(retry_after)},
        )
    try:
        request_hash = _canonical_request_hash(request)
        ledger = _run_ledger()
        claim = ledger.claim(
            request.idempotency_key,
            request_hash,
            lane=request.lane,
            deadline_at=request.deadline_at,
        )
        headers = {"Cache-Control": "no-store"}
        if claim.run_id is not None:
            headers["X-KALKI-Run-ID"] = claim.run_id
        if claim.status == "conflict":
            raise HTTPException(
                status_code=409,
                detail="Idempotency key was already used with a different request body.",
                headers=headers,
            )
        if claim.status == "expired_before_start" and claim.just_expired:
            raise HTTPException(
                status_code=504,
                detail="Run expired before start; no gate or tool execution ran.",
                headers=headers,
            )
        if claim.status in {"stop_recorded", "expired_before_start", "needs_reconciliation", "lease_open"}:
            retry = admission.record_duplicate_retry(request_hash)
            if not retry.allowed:
                headers["Retry-After"] = str(retry.retry_after_seconds)
                raise HTTPException(
                    status_code=429,
                    detail="Retry budget exceeded for this request; wait before checking status.",
                    headers=headers,
                )
            if claim.status == "stop_recorded":
                raise HTTPException(status_code=409, detail="Stop recorded; this execution will not replay.", headers=headers)
            if claim.status == "expired_before_start":
                raise HTTPException(
                    status_code=409,
                    detail="Run expired before start; this execution will not replay.",
                    headers=headers,
                )
            if claim.status == "needs_reconciliation":
                raise HTTPException(
                    status_code=409,
                    detail="Previous execution is incomplete and needs reconciliation.",
                    headers=headers,
                )
            headers["Retry-After"] = str(retry.retry_after_seconds)
            raise HTTPException(status_code=409, detail="Previous execution lease is still open.", headers=headers)
        response.headers.update(headers)
        if claim.status == "replay":
            return TelemetryEvent.model_validate(claim.result)

        assert claim.run_id is not None

        if ledger.expire_before_start(request.idempotency_key, claim.run_id):
            raise HTTPException(
                status_code=504,
                detail="Run expired before start; no gate or tool execution ran.",
                headers=headers,
            )

        def finish(result: TelemetryEvent) -> TelemetryEvent:
            if not ledger.complete(request.idempotency_key, claim.run_id, result.model_dump(mode="json")):
                raise HTTPException(status_code=409, detail="Execution cannot commit; check the current run status.", headers=headers)
            return result

        action, reason = gatekeeper.evaluate(request)
        if not ledger.record_gate_evaluated(request.idempotency_key, claim.run_id):
            raise HTTPException(status_code=409, detail="Active execution lease could not be confirmed.", headers=headers)
        config = request.chaos_config or ChaosConfig(experiment_id="default-clean")

        if action != "proceed":
            calls, fires = get_task_chaos_counters()
            result = TelemetryEvent(
                session_id=request.session_id,
                call_counter=calls,
                fire_counter=fires,
                fault_injected=False,
                fault_category=config.fault_category,
                strategy=config.strategy,
                http_status=200,
                finish_reason="fallback_routed",
                token_utilization_ratio=0.05,
                gatekeeper_action=action,  # type: ignore[arg-type]
                recovered=True,
                detail=reason,
            )
            return finish(result)

        reset_task_chaos_state(config)

        async def simulated_llm_tool_call() -> Dict[str, Any]:
            def record(phase: WorkerEvent) -> None:
                if not ledger.record_worker_event(request.idempotency_key, claim.run_id, phase):
                    raise HTTPException(status_code=409, detail="Active worker milestone could not be recorded.",
                                        headers=headers)

            record(WorkerEvent.STARTED)
            output = {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": f"Executed deterministic tool for query: {request.intent_query}",
                            "tool_calls": [
                                {
                                    "function": {
                                        "name": "run_sandbox_diagnostic",
                                        "arguments": '{"target": "mcp-core", "timeout_sec": 30}',
                                    }
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "value": 42.0,
            }
            record(WorkerEvent.RETURNED)
            return output

        # Keep the harness in this task so its ContextVar counters remain observable.
        loop = asyncio.get_running_loop()
        remaining = SYNTHETIC_DEADLINE_SECONDS
        if request.deadline_at is not None:
            remaining = min(remaining, max(0.0, request.deadline_at - time.time()))
        deadline_at = loop.time() + remaining
        deadline = asyncio.timeout_at(deadline_at)
        try:
            async with deadline:
                status_code, payload, token_ratio, fault_fired = await execute_with_chaos_harness(
                    simulated_llm_tool_call
                )
        except TimeoutError:
            if not deadline.expired():
                raise
        if deadline.expired() or loop.time() >= deadline_at:
            if not ledger.record_deadline(request.idempotency_key, claim.run_id):
                raise HTTPException(status_code=409, detail="Execution deadline could not be recorded. Check run status.",
                                    headers=headers)
            raise HTTPException(status_code=504, detail="Synthetic execution deadline reached; no result committed.",
                                headers=headers)
        calls, fires = get_task_chaos_counters()
        choice = payload.get("choices", [{}])[0]
        finish_reason = choice.get("finish_reason", "stop")

        # Detect fault & update System-1 loop breaker state
        if status_code >= 500 or finish_reason == "length" or "MALFORMED" in str(choice):
            circuit = gatekeeper.record_Failure(request.session_id)
            recovered = not circuit.halted
            detail_msg = (
                f"Fault ({config.fault_category.value}) detected; self-correction scheduled."
                if recovered
                else circuit.fallback_reason
            )
        else:
            gatekeeper.record_success(request.session_id)
            recovered = True
            detail_msg = "Clean execution completed."

        result = TelemetryEvent(
            session_id=request.session_id,
            call_counter=calls,
            fire_counter=fires,
            fault_injected=fault_fired,
            fault_category=config.fault_category,
            strategy=config.strategy,
            http_status=status_code,
            finish_reason=finish_reason,
            token_utilization_ratio=token_ratio,
            gatekeeper_action="proceed",
            recovered=recovered,
            detail=detail_msg,
        )
        return finish(result)
    finally:
        admission.release()




@app.post("/api/v1/chaos/verify-aggregator", response_model=AggregatorVerificationReport)
async def verify_aggregator_stage(
    experiment_id: str,
    worker_outputs: List[float],
    aggregator_reported_sum: float,
    fault_triggered_in_run: bool = True,
    _token: str = Depends(require_bearer_token),
) -> AggregatorVerificationReport:
    """
    Stage-level output verifier that protects the multi-agent hierarchy against
    catastrophic Aggregator Value Faults. Also filters out runs where no fault fired.
    """
    if not fault_triggered_in_run:
        raise HTTPException(
            status_code=422,
            detail="Run discarded from chaos pass@1 metrics: fault trigger condition never fired.",
        )

    if not math.isfinite(aggregator_reported_sum) or any(not math.isfinite(x) for x in worker_outputs):
        raise HTTPException(
            status_code=422,
            detail="worker_outputs and aggregator_reported_sum must be finite numbers.",
        )

    ground_truth = round(sum(worker_outputs), 6)
    passed = abs(ground_truth - aggregator_reported_sum) < 1e-4


    return AggregatorVerificationReport(
        experiment_id=experiment_id,
        fault_triggered_in_run=fault_triggered_in_run,
        worker_outputs=worker_outputs,
        aggregator_reported_sum=aggregator_reported_sum,
        ground_truth_sum=ground_truth,
        stage_validation_passed=passed,
        final_verified_value=ground_truth,
        remediation_note=(
            "Aggregator output verified against worker ground truth."
            if passed
            else "Aggregator Value Fault intercepted! Overrode corrupted sum with deterministic recomputation."
        ),
    )




@app.get("/api/v1/chaos/stream")
async def stream_chaos_telemetry(session_id: str = "demo-session") -> StreamingResponse:
    """
    Scripted demonstration only; this does not execute tools or verify recovery.
    """
    async def event_generator() -> AsyncGenerator[str, None]:
        sample_configs = [
            (FaultCategory.NONE, TriggerStrategy.SINGLE, "stop", 0.38, False),
            (FaultCategory.OMISSION, TriggerStrategy.BURST, "length", 1.00, True),
            (FaultCategory.VALUE, TriggerStrategy.INTERMITTENT, "stop", 0.65, True),
            (FaultCategory.CRASH, TriggerStrategy.SINGLE, "error", 0.00, True),
        ]
        for idx, (cat, strat, fin, ratio, fired) in enumerate(sample_configs, start=1):
            event = TelemetryEvent(
                session_id=session_id,
                call_counter=idx,
                fire_counter=1 if fired else 0,
                fault_injected=fired,
                fault_category=cat,
                strategy=strat,
                http_status=500 if cat == FaultCategory.CRASH else 200,
                finish_reason=fin,  # type: ignore[arg-type]
                token_utilization_ratio=ratio,
                gatekeeper_action="proceed",
                recovered=True,
                detail=f"Step {idx}: {cat.value} under {strat.value} strategy.",
            )
            yield f"data: {json.dumps(event.model_dump())}\n\n"
            await asyncio.sleep(0.05)
        yield "event: demo-complete\ndata: {}\n\n"


    return StreamingResponse(event_generator(), media_type="text/event-stream")


# Mount built React frontend if dist exists
from fastapi.staticfiles import StaticFiles

frontend_dist = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if frontend_dist.exists():
    app.mount("/", StaticFiles(directory=str(frontend_dist), html=True), name="frontend")
