"""Bounded, provenance-preserving local document search backed by SQLite FTS5."""
from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from pathlib import Path
from typing import Any


class LocalKnowledgeIndex:
    MAX_TEXT = 100_000
    MAX_QUERY = 2_000

    def __init__(self, database_path: str | Path):
        self.path = str(database_path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS indexed_documents (document_id TEXT PRIMARY KEY, source_uri TEXT NOT NULL, content TEXT NOT NULL, content_hash TEXT NOT NULL, updated_at REAL NOT NULL)")
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS indexed_documents_fts USING fts5(document_id UNINDEXED, content, tokenize='unicode61')")

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def index(self, document_id: str, source_uri: str, content: str) -> dict[str, Any]:
        if not document_id or len(document_id) > 256 or not source_uri or len(source_uri) > 2048:
            raise ValueError("document_id and source_uri must be non-empty and bounded.")
        if not content or len(content) > self.MAX_TEXT:
            raise ValueError(f"content must contain 1–{self.MAX_TEXT} characters.")
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        now = time.time()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT content_hash FROM indexed_documents WHERE document_id=?", (document_id,)).fetchone()
            if old and old["content_hash"] == digest:
                db.execute("UPDATE indexed_documents SET source_uri=? WHERE document_id=?", (source_uri, document_id))
                return {"document_id": document_id, "source_uri": source_uri, "content_hash": digest, "changed": False}
            db.execute("INSERT INTO indexed_documents(document_id,source_uri,content,content_hash,updated_at) VALUES(?,?,?,?,?) ON CONFLICT(document_id) DO UPDATE SET source_uri=excluded.source_uri,content=excluded.content,content_hash=excluded.content_hash,updated_at=excluded.updated_at", (document_id, source_uri, content, digest, now))
            db.execute("DELETE FROM indexed_documents_fts WHERE document_id=?", (document_id,))
            db.execute("INSERT INTO indexed_documents_fts(document_id,content) VALUES(?,?)", (document_id, content))
        return {"document_id": document_id, "source_uri": source_uri, "content_hash": digest, "changed": True}

    def delete(self, document_id: str) -> bool:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM indexed_documents_fts WHERE document_id=?", (document_id,))
            return db.execute("DELETE FROM indexed_documents WHERE document_id=?", (document_id,)).rowcount > 0

    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        if not query or len(query) > self.MAX_QUERY:
            raise ValueError(f"query must contain 1–{self.MAX_QUERY} characters.")
        if not 1 <= limit <= 20:
            raise ValueError("limit must be between 1 and 20.")
        terms = re.findall(r"[\w]+", query, flags=re.UNICODE)
        if not terms:
            raise ValueError("query must contain searchable terms.")
        # Quote tokens so FTS operators in untrusted input are treated as terms.
        match = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms[:32])
        with self._connect() as db:
            rows = db.execute("SELECT d.document_id,d.source_uri,d.content,d.content_hash,bm25(indexed_documents_fts) AS rank FROM indexed_documents_fts JOIN indexed_documents d USING(document_id) WHERE indexed_documents_fts MATCH ? ORDER BY rank,d.document_id LIMIT ?", (match, limit)).fetchall()
        return [{"document_id": r["document_id"], "source_uri": r["source_uri"], "content_hash": r["content_hash"], "rank_score": -float(r["rank"]), "evidence": r["content"][:1200]} for r in rows]
