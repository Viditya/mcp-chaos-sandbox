"""Three-tier KALKI memory primitives.

Tier 1 and Tier 2 are durable SQLite records. Tier 3 stores vectorized graph
memories in Qdrant. The module deliberately receives a Qdrant client so API
startup, tests, and deployment configuration remain separate concerns.
"""

from __future__ import annotations

import json
import hashlib
import math
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, Sequence


DEFAULT_SCOPE = "global"


def _validate_scope(scope: str) -> str:
    if not isinstance(scope, str):
        raise ValueError("scope must be a non-empty string.")
    cleaned = scope.strip()
    if not cleaned or len(cleaned) > 128:
        raise ValueError("scope must be 1–128 non-whitespace characters.")
    return cleaned


@dataclass(frozen=True)
class PinnedMemory:
    key: str
    value: str
    updated_at: float
    scope: str = DEFAULT_SCOPE


@dataclass(frozen=True)
class RollingSummary:
    scope: str
    summary: str
    revision: int
    updated_at: float


class GraphMemory(Protocol):
    def upsert(
        self,
        *,
        memory_id: str,
        text: str,
        vector: Sequence[float],
        entities: Sequence[str] = (),
        relations: Sequence[dict[str, str]] = (),
        metadata: dict[str, Any] | None = None,
        scope: str = DEFAULT_SCOPE,
    ) -> None: ...

    def search(
        self,
        *,
        vector: Sequence[float],
        limit: int = 5,
        scope: str | None = None,
        include_global: bool = False,
    ) -> list[dict[str, Any]]: ...


class GraphMemoryUnavailable(RuntimeError):
    """Raised when a caller requests semantic recall without a graph store."""


class SQLiteMemory:
    """Implements the pinned-state and rolling-summary tiers in one database."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = str(database_path)
        if self.database_path != ":memory:":
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS pinned_memory (
                    scope TEXT NOT NULL DEFAULT 'global',
                    memory_key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(scope, memory_key)
                );
                CREATE TABLE IF NOT EXISTS rolling_summaries (
                    scope TEXT PRIMARY KEY,
                    summary TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pinned_proposals (
                    proposal_id TEXT PRIMARY KEY,
                    scope TEXT NOT NULL DEFAULT 'global',
                    memory_key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    status TEXT NOT NULL,
                    proposed_at REAL NOT NULL,
                    resolved_at REAL,
                    approver TEXT
                );
                CREATE TABLE IF NOT EXISTS pinned_audit (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL DEFAULT 'global',
                    memory_key TEXT NOT NULL,
                    action TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    occurred_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS idempotency_records (
                    operation TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_hash TEXT NOT NULL,
                    response_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'completed',
                    created_at REAL NOT NULL,
                    PRIMARY KEY(operation, idempotency_key)
                );
                """
            )
            columns = {row["name"] for row in db.execute("PRAGMA table_info(idempotency_records)")}
            if "status" not in columns:
                db.execute("ALTER TABLE idempotency_records ADD COLUMN status TEXT NOT NULL DEFAULT 'completed'")
            pinned_cols = {row["name"] for row in db.execute("PRAGMA table_info(pinned_memory)")}
            if "scope" not in pinned_cols:
                db.execute("BEGIN IMMEDIATE")
                db.execute("ALTER TABLE pinned_memory RENAME TO pinned_memory_legacy")
                db.execute(
                    """
                    CREATE TABLE pinned_memory (
                        scope TEXT NOT NULL DEFAULT 'global',
                        memory_key TEXT NOT NULL,
                        value TEXT NOT NULL,
                        updated_at REAL NOT NULL,
                        PRIMARY KEY(scope, memory_key)
                    )
                    """
                )
                db.execute(
                    "INSERT INTO pinned_memory(scope, memory_key, value, updated_at) "
                    "SELECT 'global', memory_key, value, updated_at FROM pinned_memory_legacy"
                )
                db.execute("DROP TABLE pinned_memory_legacy")
            proposal_cols = {row["name"] for row in db.execute("PRAGMA table_info(pinned_proposals)")}
            if "scope" not in proposal_cols:
                db.execute("ALTER TABLE pinned_proposals ADD COLUMN scope TEXT NOT NULL DEFAULT 'global'")
            audit_cols = {row["name"] for row in db.execute("PRAGMA table_info(pinned_audit)")}
            if "scope" not in audit_cols:
                db.execute("ALTER TABLE pinned_audit ADD COLUMN scope TEXT NOT NULL DEFAULT 'global'")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database_path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def pin(self, key: str, value: str, *, scope: str = DEFAULT_SCOPE) -> PinnedMemory:
        scoped = _validate_scope(scope)
        now = time.time()
        with self._connect() as db:
            db.execute(
                "INSERT INTO pinned_memory(scope,memory_key,value,updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(scope,memory_key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (scoped, key, value, now),
            )
        return PinnedMemory(key=key, value=value, updated_at=now, scope=scoped)

    def pin_idempotent(
        self,
        *,
        idempotency_key: str,
        key: str,
        value: str,
        approver: str,
        scope: str = DEFAULT_SCOPE,
    ) -> tuple[PinnedMemory, bool]:
        scoped = _validate_scope(scope)
        now = time.time()
        response = {"key": key, "value": value, "updated_at": now, "scope": scoped}
        hash_payload = {"key": key, "value": value} if scoped == DEFAULT_SCOPE else {"scope": scoped, "key": key, "value": value}
        body_hash = hashlib.sha256(json.dumps(hash_payload, sort_keys=True).encode()).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            replay = self._lookup_idempotency(db, "pin", idempotency_key, body_hash)
            if replay is not None:
                return PinnedMemory(**replay), True
            db.execute(
                "INSERT INTO pinned_memory(scope,memory_key,value,updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(scope,memory_key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (scoped, key, value, now),
            )
            db.execute(
                "INSERT INTO idempotency_records(operation,idempotency_key,request_hash,response_json,status,created_at) "
                "VALUES(?,?,?,?,?,?)",
                ("pin", idempotency_key, body_hash, json.dumps(response), "completed", now),
            )
            db.execute(
                "INSERT INTO pinned_audit(scope,memory_key,action,actor,occurred_at) VALUES(?,?,?,?,?)",
                (scoped, key, "direct_write", approver, now),
            )
        return PinnedMemory(**response), False

    def propose_pin_idempotent(
        self,
        *,
        idempotency_key: str,
        key: str,
        value: str,
        scope: str = DEFAULT_SCOPE,
    ) -> tuple[dict[str, Any], bool]:
        scoped = _validate_scope(scope)
        now = time.time()
        proposal_id = uuid.uuid4().hex
        hash_payload = {"key": key, "value": value} if scoped == DEFAULT_SCOPE else {"scope": scoped, "key": key, "value": value}
        request_hash = hashlib.sha256(json.dumps(hash_payload, sort_keys=True).encode()).hexdigest()
        response = {"proposal_id": proposal_id, "scope": scoped, "key": key, "value": value, "status": "pending", "proposed_at": now}
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            replay = self._lookup_idempotency(db, "pin_proposal", idempotency_key, request_hash)
            if replay is not None:
                return replay, True
            db.execute(
                "INSERT INTO pinned_proposals(proposal_id,scope,memory_key,value,status,proposed_at) VALUES(?,?,?,?,'pending',?)",
                (proposal_id, scoped, key, value, now),
            )
            db.execute(
                "INSERT INTO idempotency_records(operation,idempotency_key,request_hash,response_json,status,created_at) VALUES(?,?,?,?,?,?)",
                ("pin_proposal", idempotency_key, request_hash, json.dumps(response), "completed", now),
            )
        return response, False

    def resolve_pin_proposal(self, proposal_id: str, *, approver: str, approve: bool) -> dict[str, Any] | None:
        now = time.time()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM pinned_proposals WHERE proposal_id=?", (proposal_id,)).fetchone()
            if row is None:
                return None
            scoped = row["scope"]
            target = "approved" if approve else "rejected"
            if row["status"] == target:
                return {
                    "proposal_id": proposal_id,
                    "scope": scoped,
                    "status": target,
                    "key": row["memory_key"],
                    "value": row["value"],
                    "updated_at": row["resolved_at"] if approve else None,
                    "approver": row["approver"],
                    "replayed": True,
                }
            if row["status"] != "pending":
                raise ValueError(f"Proposal is already {row['status']}.")
            updated_at = None
            if approve:
                db.execute(
                    "INSERT INTO pinned_memory(scope,memory_key,value,updated_at) VALUES(?,?,?,?) "
                    "ON CONFLICT(scope,memory_key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                    (scoped, row["memory_key"], row["value"], now),
                )
                db.execute(
                    "INSERT INTO pinned_audit(scope,memory_key,action,actor,occurred_at) VALUES(?,?,?,?,?)",
                    (scoped, row["memory_key"], "proposal_approved", approver, now),
                )
                updated_at = now
            else:
                db.execute(
                    "INSERT INTO pinned_audit(scope,memory_key,action,actor,occurred_at) VALUES(?,?,?,?,?)",
                    (scoped, row["memory_key"], "proposal_rejected", approver, now),
                )
            db.execute(
                "UPDATE pinned_proposals SET status=?,resolved_at=?,approver=? WHERE proposal_id=? AND status='pending'",
                (target, now, approver, proposal_id),
            )
            return {
                "proposal_id": proposal_id,
                "scope": scoped,
                "status": target,
                "key": row["memory_key"],
                "value": row["value"],
                "updated_at": updated_at,
                "approver": approver,
                "replayed": False,
            }

    def list_pin_proposals(
        self,
        status: str = "pending",
        limit: int = 100,
        *,
        scope: str | None = None,
    ) -> list[dict[str, Any]]:
        if status not in {"pending", "approved", "rejected"} or not 1 <= limit <= 500:
            raise ValueError("status must be pending/approved/rejected and limit must be 1–500.")
        with self._connect() as db:
            if scope is None:
                rows = db.execute(
                    "SELECT proposal_id,scope,memory_key,value,status,proposed_at,resolved_at,approver "
                    "FROM pinned_proposals WHERE status=? ORDER BY proposed_at LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                scoped = _validate_scope(scope)
                rows = db.execute(
                    "SELECT proposal_id,scope,memory_key,value,status,proposed_at,resolved_at,approver "
                    "FROM pinned_proposals WHERE status=? AND scope=? ORDER BY proposed_at LIMIT ?",
                    (status, scoped, limit),
                ).fetchall()
        return [dict(row) for row in rows]

    def get_pinned(self, key: str, *, scope: str = DEFAULT_SCOPE) -> PinnedMemory | None:
        scoped = _validate_scope(scope)
        with self._connect() as db:
            row = db.execute(
                "SELECT scope,memory_key,value,updated_at FROM pinned_memory WHERE scope=? AND memory_key=?",
                (scoped, key),
            ).fetchone()
        return None if row is None else PinnedMemory(row["memory_key"], row["value"], row["updated_at"], row["scope"])

    def list_pinned(
        self,
        limit: int = 100,
        *,
        scope: str | None = None,
        include_global: bool = False,
    ) -> list[PinnedMemory]:
        with self._connect() as db:
            if scope is None:
                rows = db.execute(
                    "SELECT scope,memory_key,value,updated_at FROM pinned_memory "
                    "ORDER BY scope, memory_key LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                scoped = _validate_scope(scope)
                if include_global and scoped != DEFAULT_SCOPE:
                    rows = db.execute(
                        "SELECT scope,memory_key,value,updated_at FROM pinned_memory "
                        "WHERE scope IN (?, ?) ORDER BY scope, memory_key LIMIT ?",
                        (scoped, DEFAULT_SCOPE, limit),
                    ).fetchall()
                else:
                    rows = db.execute(
                        "SELECT scope,memory_key,value,updated_at FROM pinned_memory "
                        "WHERE scope=? ORDER BY memory_key LIMIT ?",
                        (scoped, limit),
                    ).fetchall()
        return [PinnedMemory(row["memory_key"], row["value"], row["updated_at"], row["scope"]) for row in rows]

    def put_summary(self, scope: str, summary: str, *, expected_revision: int | None = None) -> RollingSummary:
        now = time.time()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT revision FROM rolling_summaries WHERE scope=?", (scope,)).fetchone()
            current = 0 if row is None else int(row["revision"])
            if expected_revision is not None and expected_revision != current:
                raise RevisionConflict(expected_revision=expected_revision, current_revision=current)
            revision = current + 1
            db.execute(
                "INSERT INTO rolling_summaries(scope,summary,revision,updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(scope) DO UPDATE SET summary=excluded.summary, revision=excluded.revision, updated_at=excluded.updated_at",
                (scope, summary, revision, now),
            )
        return RollingSummary(scope, summary, revision, now)

    def put_summary_idempotent(
        self,
        *,
        idempotency_key: str,
        scope: str,
        summary: str,
        expected_revision: int | None = None,
    ) -> tuple[RollingSummary, bool]:
        now = time.time()
        body = {"scope": scope, "summary": summary, "expected_revision": expected_revision}
        body_hash = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            replay = self._lookup_idempotency(db, "summary", idempotency_key, body_hash)
            if replay is not None:
                return RollingSummary(**replay), True
            row = db.execute("SELECT revision FROM rolling_summaries WHERE scope=?", (scope,)).fetchone()
            current = 0 if row is None else int(row["revision"])
            if expected_revision is not None and expected_revision != current:
                raise RevisionConflict(expected_revision=expected_revision, current_revision=current)
            response = {"scope": scope, "summary": summary, "revision": current + 1, "updated_at": now}
            db.execute(
                "INSERT INTO rolling_summaries(scope,summary,revision,updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(scope) DO UPDATE SET summary=excluded.summary, revision=excluded.revision, updated_at=excluded.updated_at",
                (scope, summary, current + 1, now),
            )
            db.execute(
                "INSERT INTO idempotency_records(operation,idempotency_key,request_hash,response_json,status,created_at) "
                "VALUES(?,?,?,?,?,?)",
                ("summary", idempotency_key, body_hash, json.dumps(response), "completed", now),
            )
        return RollingSummary(**response), False

    @staticmethod
    def _lookup_idempotency(
        db: sqlite3.Connection, operation: str, idempotency_key: str, request_hash: str
    ) -> dict[str, Any] | None:
        row = db.execute(
            "SELECT request_hash,response_json,status FROM idempotency_records WHERE operation=? AND idempotency_key=?",
            (operation, idempotency_key),
        ).fetchone()
        if row is None:
            return None
        if row["request_hash"] != request_hash:
            raise IdempotencyConflict("Idempotency key was already used with a different request body.")
        if row["status"] != "completed":
            raise IdempotencyInProgress("A request with this idempotency key is already in progress or stopped before completion.")
        return json.loads(row["response_json"])

    def claim_idempotency(
        self, *, operation: str, idempotency_key: str, request_hash: str
    ) -> tuple[str, dict[str, Any] | None]:
        """Atomically reserve a write key, or return its completed response."""
        now = time.time()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT request_hash,response_json,status FROM idempotency_records WHERE operation=? AND idempotency_key=?",
                (operation, idempotency_key),
            ).fetchone()
            if row is not None:
                if row["request_hash"] != request_hash:
                    raise IdempotencyConflict("Idempotency key was already used with a different request body.")
                if row["status"] != "completed":
                    raise IdempotencyInProgress("A request with this idempotency key is already in progress or stopped before completion.")
                return "replay", json.loads(row["response_json"])
            db.execute(
                "INSERT INTO idempotency_records(operation,idempotency_key,request_hash,response_json,status,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (operation, idempotency_key, request_hash, "{}", "processing", now),
            )
        return "claimed", None

    def complete_idempotency(
        self, *, operation: str, idempotency_key: str, response: dict[str, Any]
    ) -> None:
        with self._connect() as db:
            updated = db.execute(
                "UPDATE idempotency_records SET response_json=?,status='completed' "
                "WHERE operation=? AND idempotency_key=? AND status='processing'",
                (json.dumps(response), operation, idempotency_key),
            ).rowcount
            if updated != 1:
                raise RuntimeError("Idempotency claim is missing or already completed.")

    def get_summary(self, scope: str) -> RollingSummary | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT scope,summary,revision,updated_at FROM rolling_summaries WHERE scope=?", (scope,)
            ).fetchone()
        return None if row is None else RollingSummary(row["scope"], row["summary"], row["revision"], row["updated_at"])


class RevisionConflict(ValueError):
    def __init__(self, *, expected_revision: int, current_revision: int) -> None:
        super().__init__(f"Expected revision {expected_revision}, current revision is {current_revision}.")
        self.expected_revision = expected_revision
        self.current_revision = current_revision


class IdempotencyConflict(ValueError):
    """Raised when a client reuses a key for a different write request."""


class IdempotencyInProgress(ValueError):
    """Raised for concurrent requests or claims interrupted before completion."""


class QdrantGraphMemory:
    """Qdrant-backed semantic memory with graph-shaped entity/relation payloads.

    Vectors are supplied by the caller so embedding model choice stays outside
    the persistence contract. Collection creation is explicit and dimensioned.
    """

    def __init__(self, client: Any, collection: str, vector_size: int) -> None:
        self.client = client
        self.collection = collection
        self.vector_size = vector_size

    def ensure_collection(self) -> None:
        from qdrant_client.http import models

        if not self.client.collection_exists(self.collection):
            self.client.create_collection(
                collection_name=self.collection,
                vectors_config=models.VectorParams(size=self.vector_size, distance=models.Distance.COSINE),
            )
            return
        info = self.client.get_collection(self.collection)
        configured_vectors = info.config.params.vectors
        actual_size = getattr(configured_vectors, "size", None)
        if actual_size != self.vector_size:
            raise RuntimeError(
                f"Qdrant collection '{self.collection}' has vector size {actual_size}; "
                f"configured size is {self.vector_size}."
            )

    def upsert(
        self,
        *,
        memory_id: str,
        text: str,
        vector: Sequence[float],
        entities: Sequence[str] = (),
        relations: Sequence[dict[str, str]] = (),
        metadata: dict[str, Any] | None = None,
        scope: str = DEFAULT_SCOPE,
    ) -> None:
        from qdrant_client.http import models

        scoped = _validate_scope(scope)
        if len(vector) != self.vector_size:
            raise ValueError(f"Vector dimension {len(vector)} does not match configured size {self.vector_size}.")
        if not all(math.isfinite(value) for value in vector):
            raise ValueError("Vector values must all be finite numbers.")
        graph_entities = set(entities)
        for relation in relations:
            graph_entities.update(value for name in ("source", "target") if (value := relation.get(name)))
        point_key = f"kalki-memory:{memory_id}" if scoped == DEFAULT_SCOPE else f"kalki-memory:{scoped}:{memory_id}"
        point = models.PointStruct(
            id=str(uuid.uuid5(uuid.NAMESPACE_URL, point_key)),
            vector=list(vector),
            payload={
                "text": text,
                "memory_id": memory_id,
                "scope": scoped,
                "entities": sorted(graph_entities),
                "relations": list(relations),
                "metadata": metadata or {},
                "stored_at": time.time(),
            },
        )
        self.client.upsert(collection_name=self.collection, points=[point], wait=True)

    def search(
        self,
        *,
        vector: Sequence[float],
        limit: int = 5,
        scope: str | None = None,
        include_global: bool = False,
    ) -> list[dict[str, Any]]:
        if len(vector) != self.vector_size:
            raise ValueError(f"Vector dimension {len(vector)} does not match configured size {self.vector_size}.")
        if not all(math.isfinite(value) for value in vector):
            raise ValueError("Vector values must all be finite numbers.")
        from qdrant_client.http import models

        allowed_scopes: set[str] | None = None
        scope_condition = None
        if scope is not None:
            scoped = _validate_scope(scope)
            if include_global and scoped != DEFAULT_SCOPE:
                allowed_scopes = {scoped, DEFAULT_SCOPE}
                scope_condition = models.FieldCondition(
                    key="scope", match=models.MatchAny(any=[scoped, DEFAULT_SCOPE])
                )
            else:
                allowed_scopes = {scoped}
                scope_condition = models.FieldCondition(key="scope", match=models.MatchValue(value=scoped))

        def _scope_allowed(payload: dict[str, Any]) -> bool:
            if allowed_scopes is None:
                return True
            item_scope = payload.get("scope")
            if item_scope is None:
                return False
            return item_scope in allowed_scopes

        # Reserve some result slots for relation-linked memories so graph
        # expansion can contribute even when the vector search is very close.
        semantic_limit = max(1, limit // 2) if limit > 1 else 1
        search_kwargs: dict[str, Any] = {
            "collection_name": self.collection,
            "query_vector": list(vector),
            "limit": semantic_limit,
        }
        if scope_condition is not None:
            search_kwargs["query_filter"] = models.Filter(must=[scope_condition])
        hits = self.client.search(**search_kwargs)
        results: list[dict[str, Any]] = []
        seen: set[str] = set()
        seed_entities: set[str] = set()
        for hit in hits:
            payload = hit.payload or {}
            if not _scope_allowed(payload):
                continue
            memory_id = str(payload.get("memory_id", hit.id))
            seen.add(memory_id)
            seed_entities.update(payload.get("entities", []))
            results.append({"id": memory_id, **payload, "score": hit.score, "retrieval_path": "semantic"})

        remaining = limit - len(results)
        if remaining <= 0 or not seed_entities:
            return results[:limit]

        should_entities = [
            models.FieldCondition(key="entities", match=models.MatchValue(value=entity))
            for entity in seed_entities
        ]
        scroll_filter = models.Filter(
            must=[scope_condition] if scope_condition is not None else None,
            should=should_entities,
        )
        neighbors, _ = self.client.scroll(
            collection_name=self.collection,
            scroll_filter=scroll_filter,
            limit=max(remaining * 5, 10),
            with_payload=True,
            with_vectors=False,
        )
        for point in neighbors:
            payload = point.payload or {}
            if not _scope_allowed(payload):
                continue
            memory_id = str(payload.get("memory_id", point.id))
            if memory_id in seen:
                continue
            linked_entities = sorted(seed_entities.intersection(payload.get("entities", [])))
            if not linked_entities:
                continue
            seen.add(memory_id)
            results.append(
                {
                    "id": memory_id,
                    **payload,
                    "score": None,
                    "retrieval_path": "entity_graph",
                    "matched_entities": linked_entities,
                }
            )
            if len(results) >= limit:
                break
        return results


class MemoryCoordinator:
    """Assembles a bounded agent context from all configured memory tiers."""

    def __init__(self, sqlite: SQLiteMemory, graph: GraphMemory | None = None) -> None:
        self.sqlite = sqlite
        self.graph = graph

    def recall(
        self,
        *,
        scope: str,
        query_vector: Sequence[float] | None = None,
        limit: int = 5,
        pinned_limit: int = 100,
        include_global: bool = False,
    ) -> dict[str, Any]:
        scoped = _validate_scope(scope)
        if not 1 <= limit <= 50:
            raise ValueError("limit must be between 1 and 50.")
        if not 1 <= pinned_limit <= 500:
            raise ValueError("pinned_limit must be between 1 and 500.")
        pinned = self.sqlite.list_pinned(limit=pinned_limit, scope=scoped, include_global=include_global)
        summary = self.sqlite.get_summary(scoped)
        if query_vector is None:
            graph_memories: list[dict[str, Any]] = []
            graph_status = "not_requested"
        else:
            if self.graph is None:
                raise GraphMemoryUnavailable("Qdrant graph memory is not configured.")
            graph_memories = self.graph.search(
                vector=query_vector,
                limit=limit,
                scope=scoped,
                include_global=include_global,
            )
            graph_status = "searched"
        return {
            "scope": scoped,
            "include_global": include_global,
            "pinned_state": [item.__dict__ for item in pinned],
            "rolling_summary": None if summary is None else summary.__dict__,
            "graph_memories": graph_memories,
            "graph_status": graph_status,
        }
