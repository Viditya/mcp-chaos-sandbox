"""Bounded, provenance-preserving local document search backed by SQLite FTS5."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any
from datetime import datetime, timezone
from xml.sax.saxutils import escape, quoteattr


def _parse_iso_utc(value: str, field_name: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be an ISO 8601 string.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field_name} must be an ISO 8601 string.") from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class LocalKnowledgeIndex:
    MAX_TEXT = 100_000
    MAX_QUERY = 2_000
    CLAIM_CLASSES = {"FACT", "SOURCE_REPORTED", "TRADITIONAL_COMMENTARY", "GURUDEVA_PARALLEL", "INTERPRETATION", "SCIENCE", "OPEN"}
    RIGHTS_STATES = {"original", "licensed", "citation_only", "unknown", "unreviewed", "restricted"}
    DATE_FIELDS = {"source_created_at", "source_modified_at", "reviewed_at", "review_expires_at"}
    DOC_REF_FIELDS = {"superseded_by", "supersedes"}
    METADATA_FIELDS = {
        "source_system",
        "artifact_type",
        "source_title",
        "drive_path",
        "source_created_at",
        "source_modified_at",
        "reviewed_at",
        "review_expires_at",
        "superseded_by",
        "supersedes",
        "claim_class",
        "rights_status",
        "confidence",
        "namespace",
    }
    DEFAULT_NAMESPACE = "kalki_core"

    def __init__(self, database_path: str | Path):
        self.path = str(database_path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS indexed_documents (document_id TEXT PRIMARY KEY, source_uri TEXT NOT NULL, content TEXT NOT NULL, content_hash TEXT NOT NULL, updated_at REAL NOT NULL, metadata_json TEXT NOT NULL DEFAULT '{}')")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(indexed_documents)")}
            if "metadata_json" not in columns:
                db.execute("ALTER TABLE indexed_documents ADD COLUMN metadata_json TEXT NOT NULL DEFAULT '{}'")
            for row in db.execute("SELECT document_id,metadata_json FROM indexed_documents").fetchall():
                raw_meta = row["metadata_json"]
                metadata = json.loads(raw_meta)
                changed = False
                for key, default in (("claim_class", "OPEN"), ("rights_status", "unknown"), ("namespace", self.DEFAULT_NAMESPACE)):
                    if key not in metadata:
                        metadata[key] = default
                        changed = True
                if changed:
                    db.execute("UPDATE indexed_documents SET metadata_json=? WHERE document_id=?", (json.dumps(metadata, sort_keys=True, ensure_ascii=False, separators=(",", ":")), row["document_id"]))
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS indexed_documents_fts USING fts5(document_id UNINDEXED, content, tokenize='unicode61')")
            db.execute("INSERT INTO indexed_documents_fts(document_id,content) SELECT d.document_id,d.content FROM indexed_documents d WHERE NOT EXISTS (SELECT 1 FROM indexed_documents_fts f WHERE f.document_id=d.document_id)")
            db.execute("CREATE TABLE IF NOT EXISTS knowledge_sync_state (source_name TEXT PRIMARY KEY, sync_token TEXT NOT NULL, updated_at REAL NOT NULL)")

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    @classmethod
    def _normalize_metadata(cls, metadata: dict[str, Any] | None) -> dict[str, Any]:
        normalized = dict(metadata or {})
        unknown = set(normalized) - cls.METADATA_FIELDS
        if unknown:
            raise ValueError(f"Unsupported metadata fields: {', '.join(sorted(unknown))}.")
        normalized.setdefault("claim_class", "OPEN")
        normalized.setdefault("rights_status", "unknown")
        normalized.setdefault("namespace", cls.DEFAULT_NAMESPACE)
        if normalized["claim_class"] not in cls.CLAIM_CLASSES:
            raise ValueError("claim_class must be a supported epistemic class.")
        if normalized["rights_status"] not in cls.RIGHTS_STATES:
            raise ValueError("rights_status must be a supported rights state.")
        if not isinstance(normalized["namespace"], str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", normalized["namespace"]):
            raise ValueError("namespace must be a 1–64 character lowercase slug.")
        confidence = normalized.get("confidence")
        if confidence is not None and (isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1):
            raise ValueError("confidence must be a number between 0 and 1.")
        parsed_dates: dict[str, datetime] = {}
        for field in cls.DATE_FIELDS:
            value = normalized.get(field)
            if value is not None:
                parsed_dates[field] = _parse_iso_utc(value, field)
        if "reviewed_at" in parsed_dates and "review_expires_at" in parsed_dates:
            if parsed_dates["review_expires_at"] < parsed_dates["reviewed_at"]:
                raise ValueError("review_expires_at must not precede reviewed_at.")
        for field in cls.DOC_REF_FIELDS:
            value = normalized.get(field)
            if value is not None and (not isinstance(value, str) or not value or len(value) > 256):
                raise ValueError(f"{field} must be a non-empty string of at most 256 characters.")
        for field in cls.METADATA_FIELDS - cls.DATE_FIELDS - cls.DOC_REF_FIELDS - {"confidence", "claim_class", "rights_status"}:
            value = normalized.get(field)
            if value is not None and (not isinstance(value, str) or len(value) > 1024):
                raise ValueError(f"{field} must be a string of at most 1024 characters.")
        return normalized

    @classmethod
    def _provenance_status(cls, metadata: dict[str, Any], as_of_utc: datetime) -> str:
        is_superseded = bool(metadata.get("superseded_by"))
        expires_raw = metadata.get("review_expires_at")
        is_expired = False
        if isinstance(expires_raw, str):
            is_expired = _parse_iso_utc(expires_raw, "review_expires_at") <= as_of_utc
        if is_expired and is_superseded:
            return "expired_and_superseded"
        if is_superseded:
            return "superseded"
        if is_expired:
            return "expired"
        return "active"

    def index(self, document_id: str, source_uri: str, content: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        if not document_id or len(document_id) > 256 or not source_uri or len(source_uri) > 2048:
            raise ValueError("document_id and source_uri must be non-empty and bounded.")
        if not content or len(content) > self.MAX_TEXT:
            raise ValueError(f"content must contain 1–{self.MAX_TEXT} characters.")
        normalized_metadata = self._normalize_metadata(metadata)
        for field in self.DOC_REF_FIELDS:
            if normalized_metadata.get(field) == document_id:
                raise ValueError(f"{field} cannot reference the same document_id.")
        metadata_json = json.dumps(normalized_metadata, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        now = time.time()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT source_uri,content_hash,metadata_json FROM indexed_documents WHERE document_id=?", (document_id,)).fetchone()
            if old:
                old_ns = json.loads(old["metadata_json"]).get("namespace", self.DEFAULT_NAMESPACE)
                if old_ns != normalized_metadata["namespace"]:
                    raise ValueError("document_id already belongs to a different namespace.")
            if old and old["content_hash"] == digest and old["source_uri"] == source_uri and old["metadata_json"] == metadata_json:
                return {"document_id": document_id, "source_uri": source_uri, "content_hash": digest, "metadata": normalized_metadata, "changed": False, "content_changed": False}
            content_changed = old is None or old["content_hash"] != digest
            db.execute("INSERT INTO indexed_documents(document_id,source_uri,content,content_hash,updated_at,metadata_json) VALUES(?,?,?,?,?,?) ON CONFLICT(document_id) DO UPDATE SET source_uri=excluded.source_uri,content=excluded.content,content_hash=excluded.content_hash,updated_at=excluded.updated_at,metadata_json=excluded.metadata_json", (document_id, source_uri, content, digest, now, metadata_json))
            if content_changed:
                db.execute("DELETE FROM indexed_documents_fts WHERE document_id=?", (document_id,))
                db.execute("INSERT INTO indexed_documents_fts(document_id,content) VALUES(?,?)", (document_id, content))
        return {"document_id": document_id, "source_uri": source_uri, "content_hash": digest, "metadata": normalized_metadata, "changed": True, "content_changed": content_changed}

    def supersede(self, document_id: str, superseded_by: str, *, reviewed_at: str | None = None) -> dict[str, Any]:
        """Atomically mark an existing document as superseded by another in the same namespace."""
        if not document_id or not superseded_by or document_id == superseded_by:
            raise ValueError("document_id and superseded_by must be distinct non-empty IDs.")
        if reviewed_at is not None:
            _parse_iso_utc(reviewed_at, "reviewed_at")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old_row = db.execute("SELECT document_id,metadata_json FROM indexed_documents WHERE document_id=?", (document_id,)).fetchone()
            new_row = db.execute("SELECT document_id,metadata_json FROM indexed_documents WHERE document_id=?", (superseded_by,)).fetchone()
            if old_row is None or new_row is None:
                raise LookupError("Both source and replacement documents must exist.")
            old_meta = json.loads(old_row["metadata_json"])
            new_meta = json.loads(new_row["metadata_json"])
            old_ns = old_meta.get("namespace", self.DEFAULT_NAMESPACE)
            new_ns = new_meta.get("namespace", self.DEFAULT_NAMESPACE)
            if old_ns != new_ns:
                raise ValueError("Supersession must stay within the same namespace.")
            existing_superseded_by = old_meta.get("superseded_by")
            if existing_superseded_by and existing_superseded_by != superseded_by:
                raise ValueError(f"Document is already superseded by '{existing_superseded_by}'.")
            if new_meta.get("superseded_by") == document_id:
                raise ValueError("Circular supersession is not allowed.")
            old_meta["superseded_by"] = superseded_by
            new_meta["supersedes"] = document_id
            if reviewed_at is not None:
                new_meta["reviewed_at"] = reviewed_at
            old_meta = self._normalize_metadata(old_meta)
            new_meta = self._normalize_metadata(new_meta)
            now = time.time()
            db.execute(
                "UPDATE indexed_documents SET metadata_json=?, updated_at=? WHERE document_id=?",
                (json.dumps(old_meta, sort_keys=True, ensure_ascii=False, separators=(",", ":")), now, document_id),
            )
            db.execute(
                "UPDATE indexed_documents SET metadata_json=?, updated_at=? WHERE document_id=?",
                (json.dumps(new_meta, sort_keys=True, ensure_ascii=False, separators=(",", ":")), now, superseded_by),
            )
        return {"document_id": document_id, "superseded_by": superseded_by, "namespace": old_ns}

    def delete(self, document_id: str, *, namespace: str | None = None) -> bool:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if namespace is not None:
                if not isinstance(namespace, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", namespace):
                    raise ValueError("namespace must be a 1–64 character lowercase slug.")
                row = db.execute("SELECT metadata_json FROM indexed_documents WHERE document_id=?", (document_id,)).fetchone()
                if row is None:
                    return False
                existing_ns = json.loads(row["metadata_json"]).get("namespace", self.DEFAULT_NAMESPACE)
                if existing_ns != namespace:
                    raise ValueError("document_id belongs to a different namespace.")
            db.execute("DELETE FROM indexed_documents_fts WHERE document_id=?", (document_id,))
            return db.execute("DELETE FROM indexed_documents WHERE document_id=?", (document_id,)).rowcount > 0

    def get_sync_token(self, source_name: str) -> str | None:
        with self._connect() as db:
            row = db.execute("SELECT sync_token FROM knowledge_sync_state WHERE source_name=?", (source_name,)).fetchone()
        return None if row is None else row["sync_token"]

    def save_sync_token(self, source_name: str, sync_token: str) -> None:
        if not source_name or len(source_name) > 128 or not sync_token or len(sync_token) > 4096:
            raise ValueError("source name and sync token must be non-empty and bounded.")
        with self._connect() as db:
            db.execute("INSERT INTO knowledge_sync_state(source_name,sync_token,updated_at) VALUES(?,?,?) ON CONFLICT(source_name) DO UPDATE SET sync_token=excluded.sync_token,updated_at=excluded.updated_at", (source_name, sync_token, time.time()))

    def list_document_ids(self, *, source_system: str | None = None, namespace: str | None = None) -> list[str]:
        with self._connect() as db:
            rows = db.execute("SELECT document_id,metadata_json FROM indexed_documents ORDER BY document_id").fetchall()
        result = []
        for row in rows:
            metadata = json.loads(row["metadata_json"])
            if source_system is not None and metadata.get("source_system") != source_system:
                continue
            if namespace is not None and metadata.get("namespace", self.DEFAULT_NAMESPACE) != namespace:
                continue
            result.append(row["document_id"])
        return result

    def search(
        self,
        query: str,
        limit: int = 5,
        namespace: str = DEFAULT_NAMESPACE,
        *,
        include_metadata: bool = True,
        include_expired: bool = False,
        include_superseded: bool = False,
        as_of: str | datetime | None = None,
    ) -> list[dict[str, Any]]:
        if not query or len(query) > self.MAX_QUERY:
            raise ValueError(f"query must contain 1–{self.MAX_QUERY} characters.")
        if not 1 <= limit <= 20:
            raise ValueError("limit must be between 1 and 20.")
        if not isinstance(namespace, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", namespace):
            raise ValueError("namespace must be a 1–64 character lowercase slug.")
        if as_of is None:
            as_of_utc = datetime.now(timezone.utc)
        elif isinstance(as_of, datetime):
            as_of_utc = as_of.replace(tzinfo=timezone.utc) if as_of.tzinfo is None else as_of.astimezone(timezone.utc)
        else:
            as_of_utc = _parse_iso_utc(as_of, "as_of")
        terms = re.findall(r"[\w]+", query, flags=re.UNICODE)
        if not terms:
            raise ValueError("query must contain searchable terms.")
        # Quote tokens so FTS operators in untrusted input are treated as terms.
        match = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms[:32])
        sql = (
            "SELECT d.document_id,d.source_uri,d.content,d.content_hash,d.metadata_json,bm25(indexed_documents_fts) AS rank "
            "FROM indexed_documents_fts JOIN indexed_documents d USING(document_id) "
            "WHERE indexed_documents_fts MATCH ? AND json_extract(d.metadata_json,'$.namespace')=?"
        )
        params: list[Any] = [match, namespace]
        if not include_superseded:
            sql += " AND json_extract(d.metadata_json,'$.superseded_by') IS NULL"
        sql += " ORDER BY rank,d.document_id"
        with self._connect() as db:
            rows = db.execute(sql, params).fetchall()
        results = []
        for row in rows:
            metadata = json.loads(row["metadata_json"])
            metadata.setdefault("claim_class", "OPEN")
            metadata.setdefault("rights_status", "unknown")
            metadata.setdefault("namespace", self.DEFAULT_NAMESPACE)
            prov_status = self._provenance_status(metadata, as_of_utc)
            if not include_superseded and "superseded" in prov_status:
                continue
            if not include_expired and "expired" in prov_status:
                continue
            attrs = " ".join((
                f"document_id={quoteattr(row['document_id'])}",
                f"source_uri={quoteattr(row['source_uri'])}",
                f"content_hash={quoteattr(row['content_hash'])}",
                f"claim_class={quoteattr(metadata['claim_class'])}",
                f"provenance_status={quoteattr(prov_status)}",
            ))
            envelope = f"<retrieved_doc {attrs}>{escape(row['content'][:1200])}</retrieved_doc>"
            result = {
                "document_id": row["document_id"],
                "source_uri": row["source_uri"],
                "content_hash": row["content_hash"],
                "claim_class": metadata["claim_class"],
                "rights_status": metadata["rights_status"],
                "namespace": metadata["namespace"],
                "provenance_status": prov_status,
                "rank_score": -float(row["rank"]),
                "evidence": envelope,
            }
            if include_metadata:
                result["metadata"] = metadata
            results.append(result)
            if len(results) >= limit:
                break
        return results
