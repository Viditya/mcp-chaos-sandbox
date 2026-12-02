"""Replay-safe change application for a provider-backed Google Drive source.

Authentication, pagination, and file extraction belong to the injected provider.
No Google OAuth credentials are read or stored by this module.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, Sequence

try:
    from .knowledge_index import LocalKnowledgeIndex
except ImportError:
    from knowledge_index import LocalKnowledgeIndex


@dataclass(frozen=True)
class DriveChange:
    file_id: str
    source_uri: str
    content: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    deleted: bool = False


class DriveChangesSource(Protocol):
    def list_changes(self, sync_token: str | None) -> tuple[Sequence[DriveChange], str]:
        """Return one complete, ordered change batch and its next start token."""


class DriveIndexer:
    SOURCE_NAME = "google_drive"
    DOCUMENT_PREFIX = "drive:"

    def __init__(self, index: LocalKnowledgeIndex, source: DriveChangesSource, namespace: str = LocalKnowledgeIndex.DEFAULT_NAMESPACE):
        LocalKnowledgeIndex._normalize_metadata({"namespace": namespace})
        self.index = index
        self.source = source
        self.namespace = namespace
        self.sync_source = f"{self.SOURCE_NAME}:{namespace}"

    def _document_id(self, file_id: str) -> str:
        if not file_id or len(file_id) > 512:
            raise ValueError("Drive file ID must be non-empty and bounded.")
        return self.DOCUMENT_PREFIX + file_id

    def _apply_change(self, change: DriveChange) -> tuple[str, bool]:
        document_id = self._document_id(change.file_id)
        if change.deleted:
            return "deleted", self.index.delete(document_id)
        if change.content is None:
            raise ValueError(f"Drive file {change.file_id} has no extracted text; checkpoint cannot advance.")
        metadata = dict(change.metadata)
        if metadata.get("source_system", self.SOURCE_NAME) != self.SOURCE_NAME:
            raise ValueError("Drive sync cannot write a different source_system value.")
        if metadata.get("namespace", self.namespace) != self.namespace:
            raise ValueError("Drive sync cannot write a different namespace.")
        metadata["source_system"] = self.SOURCE_NAME
        metadata["namespace"] = self.namespace
        result = self.index.index(document_id, change.source_uri, change.content, metadata)
        return ("changed" if result["changed"] else "unchanged"), result["changed"]

    def sync_once(self) -> dict[str, Any]:
        previous = self.index.get_sync_token(self.sync_source)
        changes, next_token = self.source.list_changes(previous)
        if not next_token:
            raise ValueError("Drive provider returned an empty sync token.")
        stats = {"changed": 0, "unchanged": 0, "deleted": 0, "checkpoint_advanced": False}
        for change in changes:
            kind, changed = self._apply_change(change)
            if kind == "deleted":
                stats["deleted"] += int(changed)
            elif kind == "unchanged":
                stats["unchanged"] += 1
            else:
                stats["changed"] += 1
        self.index.save_sync_token(self.sync_source, next_token)
        stats["checkpoint_advanced"] = next_token != previous
        return stats

    def reconcile_snapshot(self, files: Sequence[DriveChange]) -> dict[str, int]:
        """Apply a complete Drive snapshot, then remove stale Drive-owned rows."""
        seen: set[str] = set()
        changed = unchanged = 0
        for change in files:
            if change.deleted:
                raise ValueError("A complete Drive snapshot cannot contain deletion events.")
            document_id = self._document_id(change.file_id)
            seen.add(document_id)
            kind, _ = self._apply_change(change)
            if kind == "unchanged":
                unchanged += 1
            else:
                changed += 1
        stale = set(self.index.list_document_ids(source_system=self.SOURCE_NAME, namespace=self.namespace)) - seen
        deleted = sum(self.index.delete(document_id) for document_id in stale)
        return {"changed": changed, "unchanged": unchanged, "deleted": deleted}
