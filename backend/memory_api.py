"""HTTP contracts for the KALKI three-tier Memory OS."""

from __future__ import annotations

import os
import hmac
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

try:
    from .auth import require_bearer_token
    from .memory_os import (
        GraphMemoryUnavailable,
        IdempotencyConflict,
        IdempotencyInProgress,
        MemoryCoordinator,
        RevisionConflict,
        SQLiteMemory,
    )
    from .knowledge_index import LocalKnowledgeIndex
except ImportError:
    from auth import require_bearer_token
    from memory_os import (
        GraphMemoryUnavailable,
        IdempotencyConflict,
        IdempotencyInProgress,
        MemoryCoordinator,
        RevisionConflict,
        SQLiteMemory,
    )
    from knowledge_index import LocalKnowledgeIndex

router = APIRouter(prefix="/api/v1/memory", tags=["memory-os"])


class PinnedWrite(BaseModel):
    key: str = Field(min_length=1, max_length=128)
    value: str = Field(min_length=1, max_length=20_000)
    scope: str = Field(default="global", min_length=1, max_length=128)


class SummaryWrite(BaseModel):
    scope: str = Field(min_length=1, max_length=128)
    summary: str = Field(min_length=1, max_length=50_000)
    expected_revision: int | None = Field(default=None, ge=0)


class GraphMemoryWrite(BaseModel):
    memory_id: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=20_000)
    vector: list[float] = Field(min_length=1, max_length=8192)
    entities: list[str] = Field(default_factory=list, max_length=128)
    relations: list[dict[str, str]] = Field(default_factory=list, max_length=256)
    metadata: dict[str, Any] = Field(default_factory=dict)
    scope: str = Field(default="global", min_length=1, max_length=128)


class GraphMemorySearch(BaseModel):
    vector: list[float] = Field(min_length=1, max_length=8192)
    limit: int = Field(default=5, ge=1, le=50)
    scope: str | None = Field(default=None, min_length=1, max_length=128)
    include_global: bool = False


class MemoryRecallRequest(BaseModel):
    scope: str = Field(min_length=1, max_length=128)
    query_vector: list[float] | None = Field(default=None, min_length=1, max_length=8192)
    limit: int = Field(default=5, ge=1, le=50)
    pinned_limit: int = Field(default=100, ge=1, le=500)
    include_global: bool = False


class DocumentIndexWrite(BaseModel):
    document_id: str = Field(min_length=1, max_length=256)
    source_uri: str = Field(min_length=1, max_length=2048)
    content: str = Field(min_length=1, max_length=100_000)
    metadata: dict[str, Any] = Field(default_factory=dict)


class DocumentSupersedeRequest(BaseModel):
    superseded_by: str = Field(min_length=1, max_length=256)
    reviewed_at: str | None = None


class DocumentSearch(BaseModel):
    include_metadata: bool = True
    include_expired: bool = False
    include_superseded: bool = False
    as_of: str | None = None
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=5, ge=1, le=20)
    namespace: str = Field(default="kalki_core", min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")


def _memory(request: Request) -> SQLiteMemory:
    store = getattr(request.app.state, "memory_sqlite", None)
    if store is None:
        database_path = os.getenv(
            "KALKI_MEMORY_DB", str(Path(__file__).resolve().parent.parent / "data" / "kalki_memory.db")
        )
        store = SQLiteMemory(database_path)
        request.app.state.memory_sqlite = store
    return store


def _knowledge(request: Request) -> LocalKnowledgeIndex:
    store = getattr(request.app.state, "knowledge_index", None)
    if store is None:
        database_path = os.getenv("KALKI_MEMORY_DB", str(Path(__file__).resolve().parent.parent / "data" / "kalki_memory.db"))
        store = LocalKnowledgeIndex(database_path)
        request.app.state.knowledge_index = store
    return store


@router.put("/documents", dependencies=[Depends(require_bearer_token)])
def index_document(payload: DocumentIndexWrite, index: LocalKnowledgeIndex = Depends(_knowledge)) -> dict[str, Any]:
    try:
        return index.index(payload.document_id, payload.source_uri, payload.content, payload.metadata)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/documents/{document_id}/supersede", dependencies=[Depends(require_bearer_token)])
def supersede_document(
    document_id: str,
    payload: DocumentSupersedeRequest,
    index: LocalKnowledgeIndex = Depends(_knowledge),
) -> dict[str, Any]:
    try:
        return index.supersede(document_id, payload.superseded_by, reviewed_at=payload.reviewed_at)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/documents/{document_id}", dependencies=[Depends(require_bearer_token)])
def delete_document(
    document_id: str,
    namespace: str | None = None,
    index: LocalKnowledgeIndex = Depends(_knowledge),
) -> dict[str, Any]:
    try:
        return {"document_id": document_id, "deleted": index.delete(document_id, namespace=namespace)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/documents/search", dependencies=[Depends(require_bearer_token)])
def search_documents(payload: DocumentSearch, index: LocalKnowledgeIndex = Depends(_knowledge)) -> list[dict[str, Any]]:
    try:
        return index.search(
            payload.query,
            payload.limit,
            payload.namespace,
            include_metadata=payload.include_metadata,
            include_expired=payload.include_expired,
            include_superseded=payload.include_superseded,
            as_of=payload.as_of,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _idempotency_key(value: str | None = Header(default=None, alias="Idempotency-Key")) -> str:
    if not value or not 8 <= len(value) <= 128:
        raise HTTPException(status_code=400, detail="Idempotency-Key header must be 8–128 characters.")
    return value


def _require_memory_approver(
    approval_token: str | None = Header(default=None, alias="X-KALKI-Approval-Token"),
    approver: str | None = Header(default=None, alias="X-KALKI-Approver"),
) -> str:
    expected = os.getenv("KALKI_MEMORY_APPROVAL_TOKEN")
    bearer_token = os.getenv("SANDBOX_BEARER_TOKEN", "")
    if (
        not expected
        or not expected.isascii()
        or len(expected) < 32
        or expected == "replace-with-a-separate-random-approval-token"
        or (bearer_token.isascii() and hmac.compare_digest(expected, bearer_token))
    ):
        raise HTTPException(status_code=503, detail="KALKI_MEMORY_APPROVAL_TOKEN is not configured.")
    if not approval_token or not approval_token.isascii() or not hmac.compare_digest(approval_token, expected):
        raise HTTPException(status_code=403, detail="A valid Tier 1 approval credential is required.")
    if not approver or not approver.strip() or not 1 <= len(approver) <= 128:
        raise HTTPException(status_code=400, detail="X-KALKI-Approver must identify the approving operator.")
    return approver.strip()


@router.post("/pinned/proposals", status_code=202, dependencies=[Depends(require_bearer_token)])
def propose_pinned(
    payload: PinnedWrite,
    memory: SQLiteMemory = Depends(_memory),
    idempotency_key: str = Depends(_idempotency_key),
) -> dict[str, Any]:
    try:
        proposal, replayed = memory.propose_pin_idempotent(
            idempotency_key=idempotency_key, key=payload.key, value=payload.value, scope=payload.scope
        )
    except (IdempotencyConflict, IdempotencyInProgress) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {**proposal, "replayed": replayed}


@router.post("/pinned/proposals/{proposal_id}/approve", dependencies=[Depends(require_bearer_token)])
def approve_pinned(proposal_id: str, memory: SQLiteMemory = Depends(_memory), approver: str = Depends(_require_memory_approver)) -> dict[str, Any]:
    try:
        result = memory.resolve_pin_proposal(proposal_id, approver=approver, approve=True)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Pinned-memory proposal not found.")
    return result


@router.get("/pinned/proposals", dependencies=[Depends(require_bearer_token)])
def list_pinned_proposals(
    status: str = "pending",
    limit: int = 100,
    scope: str | None = None,
    memory: SQLiteMemory = Depends(_memory),
) -> list[dict[str, Any]]:
    try:
        return memory.list_pin_proposals(status, limit, scope=scope)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/pinned/proposals/{proposal_id}/reject", dependencies=[Depends(require_bearer_token)])
def reject_pinned(proposal_id: str, memory: SQLiteMemory = Depends(_memory), approver: str = Depends(_require_memory_approver)) -> dict[str, Any]:
    try:
        result = memory.resolve_pin_proposal(proposal_id, approver=approver, approve=False)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Pinned-memory proposal not found.")
    return result


@router.put("/pinned", status_code=200, dependencies=[Depends(require_bearer_token)])
def write_pinned(
    payload: PinnedWrite,
    memory: SQLiteMemory = Depends(_memory),
    idempotency_key: str = Depends(_idempotency_key),
    _approver: str = Depends(_require_memory_approver),
) -> dict[str, Any]:
    try:
        item, replayed = memory.pin_idempotent(
            idempotency_key=idempotency_key,
            key=payload.key,
            value=payload.value,
            approver=_approver,
            scope=payload.scope,
        )
    except (IdempotencyConflict, IdempotencyInProgress) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {**item.__dict__, "replayed": replayed}


@router.get("/pinned", dependencies=[Depends(require_bearer_token)])
def list_pinned(
    limit: int = 100,
    scope: str | None = None,
    include_global: bool = False,
    memory: SQLiteMemory = Depends(_memory),
) -> list[dict[str, Any]]:
    if not 1 <= limit <= 500:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 500.")
    try:
        return [item.__dict__ for item in memory.list_pinned(limit, scope=scope, include_global=include_global)]
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/pinned/{key}", dependencies=[Depends(require_bearer_token)])
def get_pinned(key: str, scope: str = "global", memory: SQLiteMemory = Depends(_memory)) -> dict[str, Any]:
    try:
        item = memory.get_pinned(key, scope=scope)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="Pinned memory not found.")
    return item.__dict__


@router.put("/summary", status_code=200, dependencies=[Depends(require_bearer_token)])
def write_summary(
    payload: SummaryWrite,
    memory: SQLiteMemory = Depends(_memory),
    idempotency_key: str = Depends(_idempotency_key),
) -> dict[str, Any]:
    try:
        item, replayed = memory.put_summary_idempotent(
            idempotency_key=idempotency_key,
            scope=payload.scope,
            summary=payload.summary,
            expected_revision=payload.expected_revision,
        )
    except (IdempotencyConflict, IdempotencyInProgress, RevisionConflict) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {**item.__dict__, "replayed": replayed}


@router.get("/summary/{scope}", dependencies=[Depends(require_bearer_token)])
def get_summary(scope: str, memory: SQLiteMemory = Depends(_memory)) -> dict[str, Any]:
    item = memory.get_summary(scope)
    if item is None:
        raise HTTPException(status_code=404, detail="Rolling summary not found.")
    return item.__dict__


@router.post("/recall", dependencies=[Depends(require_bearer_token)])
def recall_memory(payload: MemoryRecallRequest, request: Request) -> dict[str, Any]:
    manager = MemoryCoordinator(
        _memory(request),
        getattr(request.app.state, "memory_graph", None),
    )
    try:
        return manager.recall(
            scope=payload.scope,
            query_vector=payload.query_vector,
            limit=payload.limit,
            pinned_limit=payload.pinned_limit,
            include_global=payload.include_global,
        )
    except GraphMemoryUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.put("/graph", status_code=202, dependencies=[Depends(require_bearer_token)])
def write_graph_memory(payload: GraphMemoryWrite, request: Request) -> dict[str, Any]:
    graph = getattr(request.app.state, "memory_graph", None)
    if graph is None:
        raise HTTPException(status_code=503, detail="Qdrant graph memory is not configured.")
    try:
        graph.upsert(
            memory_id=payload.memory_id,
            text=payload.text,
            vector=payload.vector,
            entities=payload.entities,
            relations=payload.relations,
            metadata=payload.metadata,
            scope=payload.scope,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"stored": True, "memory_id": payload.memory_id, "scope": payload.scope}


@router.post("/graph/search", dependencies=[Depends(require_bearer_token)])
def search_graph_memory(payload: GraphMemorySearch, request: Request) -> list[dict[str, Any]]:
    graph = getattr(request.app.state, "memory_graph", None)
    if graph is None:
        raise HTTPException(status_code=503, detail="Qdrant graph memory is not configured.")
    try:
        return graph.search(
            vector=payload.vector,
            limit=payload.limit,
            scope=payload.scope,
            include_global=payload.include_global,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
