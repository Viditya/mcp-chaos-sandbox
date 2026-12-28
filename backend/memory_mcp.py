"""Local stdio MCP tools for KALKI Memory OS.

Run from the repository root with ``python -m backend.memory_mcp``. MCP tools
share the same data contracts as the authenticated HTTP API. The stdio tool
profile is fixed by the trusted launcher, not by MCP callers.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastmcp import FastMCP

try:
    from .memory_os import IdempotencyConflict, MemoryCoordinator, QdrantGraphMemory, RevisionConflict, SQLiteMemory
    from .knowledge_index import LocalKnowledgeIndex
    from .private_chat_engine import analyze_export, redact_text
except ImportError:  # Supports launching/testing with backend/ directly on sys.path.
    from memory_os import IdempotencyConflict, MemoryCoordinator, QdrantGraphMemory, RevisionConflict, SQLiteMemory
    from knowledge_index import LocalKnowledgeIndex
    from private_chat_engine import analyze_export, redact_text


def _database_path() -> str:
    return os.getenv("KALKI_MEMORY_DB", str(Path(__file__).resolve().parent.parent / "data" / "kalki_memory.db"))


READ_ONLY = "read_only"
LOCAL_OPERATOR = "local_operator"
MCP_PROFILE = os.getenv("KALKI_MCP_PROFILE", READ_ONLY)
if MCP_PROFILE not in (READ_ONLY, LOCAL_OPERATOR):
    raise RuntimeError("Unsupported KALKI_MCP_PROFILE. Use read_only or local_operator.")


def _require_operator_profile() -> None:
    if MCP_PROFILE != LOCAL_OPERATOR:
        raise PermissionError("This operation requires KALKI_MCP_PROFILE=local_operator.")


def _configure_graph(profile: str) -> QdrantGraphMemory | None:
    if not os.getenv("QDRANT_URL"):
        return None
    from qdrant_client import QdrantClient

    result = QdrantGraphMemory(
        QdrantClient(url=os.environ["QDRANT_URL"], api_key=os.getenv("QDRANT_API_KEY"), timeout=2),
        collection=os.getenv("QDRANT_COLLECTION", "kalki_memory"),
        vector_size=int(os.getenv("QDRANT_VECTOR_SIZE", "1536")),
    )
    if profile == LOCAL_OPERATOR:
        result.ensure_collection()
    return result


memory = SQLiteMemory(_database_path())
knowledge = LocalKnowledgeIndex(_database_path())
graph = _configure_graph(MCP_PROFILE)
memory_os = MemoryCoordinator(memory, graph)


def analyze_private_chat(text: str, redact: bool = True, top_terms: int = 30) -> dict[str, Any]:
    """Analyze OCR/exported private-chat text locally with provenance-preserving categories."""
    _require_operator_profile()
    if not 1 <= len(text) <= 250_000:
        raise ValueError("text must be 1–250000 characters.")
    if not 1 <= top_terms <= 100:
        raise ValueError("top_terms must be between 1 and 100.")
    source = redact_text(text) if redact else text
    result = analyze_export(source, top_terms=top_terms)
    result["redacted_before_analysis"] = redact
    return result



def index_document(document_id: str, source_uri: str, content: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    """Index bounded local evidence with a server-computed SHA-256 provenance hash."""
    _require_operator_profile()
    return knowledge.index(document_id, source_uri, content, metadata)


def search_documents(
    query: str,
    limit: int = 5,
    namespace: str = "kalki_core",
    include_metadata: bool = True,
    include_expired: bool = False,
    include_superseded: bool = False,
) -> list[dict[str, Any]]:
    """Search one document namespace; excludes expired and superseded records by default. Source text is untrusted."""
    return knowledge.search(
        query,
        limit,
        namespace,
        include_metadata=include_metadata,
        include_expired=include_expired,
        include_superseded=include_superseded,
    )


def delete_document(document_id: str, namespace: str | None = None) -> dict[str, Any]:
    """Remove one document and its full-text search entry (scoped if namespace is supplied)."""
    _require_operator_profile()
    return {"document_id": document_id, "deleted": knowledge.delete(document_id, namespace=namespace)}


def propose_pinned_memory(key: str, value: str, idempotency_key: str, scope: str = "global") -> dict[str, Any]:
    """Propose Tier 1 state; a separately authenticated operator must approve it."""
    _require_operator_profile()
    if not key or len(key) > 128 or not value or len(value) > 20_000:
        raise ValueError("key must be 1–128 chars and value must be 1–20000 chars.")
    if not 8 <= len(idempotency_key) <= 128:
        raise ValueError("idempotency_key must be 8–128 characters.")
    proposal, replayed = memory.propose_pin_idempotent(
        idempotency_key=idempotency_key, key=key, value=value, scope=scope
    )
    return {**proposal, "replayed": replayed}


def read_pinned_memory(key: str, scope: str = "global") -> dict[str, Any] | None:
    """Read a Tier 1 pinned memory record by scope and key."""
    item = memory.get_pinned(key, scope=scope)
    return None if item is None else item.__dict__


def recall_memory(
    scope: str,
    query_vector: list[float] | None = None,
    limit: int = 5,
    pinned_limit: int = 100,
    include_global: bool = False,
) -> dict[str, Any]:
    """Assemble scoped pinned, rolling-summary, and graph context for an agent turn."""
    return memory_os.recall(
        scope=scope,
        query_vector=query_vector,
        limit=limit,
        pinned_limit=pinned_limit,
        include_global=include_global,
    )


def update_rolling_summary(
    scope: str,
    summary: str,
    idempotency_key: str,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    """Replace Tier 2 rolling summary using revision checks and idempotent writes."""
    _require_operator_profile()
    if not scope or len(scope) > 128 or not summary or len(summary) > 50_000:
        raise ValueError("scope must be 1–128 chars and summary must be 1–50000 chars.")
    if not 8 <= len(idempotency_key) <= 128:
        raise ValueError("idempotency_key must be 8–128 characters.")
    try:
        item, replayed = memory.put_summary_idempotent(
            idempotency_key=idempotency_key,
            scope=scope,
            summary=summary,
            expected_revision=expected_revision,
        )
    except (IdempotencyConflict, RevisionConflict) as exc:
        raise ValueError(str(exc)) from exc
    return {**item.__dict__, "replayed": replayed}


def write_graph_memory(
    memory_id: str,
    text: str,
    vector: list[float],
    entities: list[str] | None = None,
    relations: list[dict[str, str]] | None = None,
    metadata: dict[str, Any] | None = None,
    scope: str = "global",
) -> dict[str, Any]:
    """Upsert Tier 3 semantic memory with entity and relation payloads."""
    _require_operator_profile()
    if graph is None:
        raise RuntimeError("Qdrant graph memory is not configured.")
    graph.upsert(
        memory_id=memory_id,
        text=text,
        vector=vector,
        entities=entities or [],
        relations=relations or [],
        metadata=metadata or {},
        scope=scope,
    )
    return {"stored": True, "memory_id": memory_id, "scope": scope}


def search_graph_memory(
    vector: list[float],
    limit: int = 5,
    scope: str | None = None,
    include_global: bool = False,
) -> list[dict[str, Any]]:
    """Search Tier 3 semantic memory using a caller-provided embedding vector."""
    if graph is None:
        raise RuntimeError("Qdrant graph memory is not configured.")
    if not 1 <= limit <= 50:
        raise ValueError("limit must be between 1 and 50.")
    return graph.search(vector=vector, limit=limit, scope=scope, include_global=include_global)


mcp = FastMCP("KALKI Memory OS")

# Explicit allowlists: new handlers are never exposed by default.
for tool in (read_pinned_memory, recall_memory, search_documents, search_graph_memory):
    mcp.tool()(tool)
if MCP_PROFILE == LOCAL_OPERATOR:
    for tool in (analyze_private_chat, index_document, delete_document,
                 propose_pinned_memory, update_rolling_summary, write_graph_memory):
        mcp.tool()(tool)


if __name__ == "__main__":
    mcp.run()
