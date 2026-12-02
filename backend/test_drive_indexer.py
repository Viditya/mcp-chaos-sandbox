import pytest

from backend.drive_indexer import DriveChange, DriveIndexer
from backend.knowledge_index import LocalKnowledgeIndex


class FakeDrive:
    def __init__(self, changes, token="token-1"):
        self.changes = changes
        self.token = token
        self.received_tokens = []

    def list_changes(self, sync_token):
        self.received_tokens.append(sync_token)
        return self.changes, self.token


def test_delta_sync_advances_checkpoint_after_idempotent_changes(tmp_path):
    index = LocalKnowledgeIndex(tmp_path / "memory.db")
    index.index("drive:removed", "drive://removed", "obsolete Drive item", {"source_system": "google_drive"})
    index.index("local:keep", "file://keep", "local evidence remains")
    source = FakeDrive([
        DriveChange("file-1", "drive://file-1", "new Drive evidence", {"claim_class": "SOURCE_REPORTED", "drive_path": "2026/12/02"}),
        DriveChange("removed", "drive://removed", deleted=True),
    ])
    sync = DriveIndexer(index, source)

    first = sync.sync_once()
    second = sync.sync_once()

    assert first == {"changed": 1, "unchanged": 0, "deleted": 1, "checkpoint_advanced": True}
    assert second == {"changed": 0, "unchanged": 1, "deleted": 0, "checkpoint_advanced": False}
    assert source.received_tokens == [None, "token-1"]
    assert index.get_sync_token("google_drive:kalki_core") == "token-1"
    assert index.search("new evidence")[0]["document_id"] == "drive:file-1"
    assert index.search("local evidence")[0]["document_id"] == "local:keep"


def test_failed_batch_does_not_advance_token_and_can_be_replayed(tmp_path):
    index = LocalKnowledgeIndex(tmp_path / "memory.db")
    index.save_sync_token("google_drive:kalki_core", "token-before")
    source = FakeDrive([
        DriveChange("first", "drive://first", "replayable content"),
        DriveChange("missing-text", "drive://missing", None),
    ], token="token-after")
    sync = DriveIndexer(index, source)

    with pytest.raises(ValueError, match="no extracted text"):
        sync.sync_once()
    assert index.get_sync_token("google_drive:kalki_core") == "token-before"
    assert index.search("replayable")[0]["document_id"] == "drive:first"

    source.changes = [DriveChange("first", "drive://first", "replayable content"), DriveChange("second", "drive://second", "second record")]
    result = sync.sync_once()
    assert result["changed"] == 1
    assert result["unchanged"] == 1
    assert index.get_sync_token("google_drive:kalki_core") == "token-after"


def test_snapshot_reconciliation_removes_only_drive_records(tmp_path):
    index = LocalKnowledgeIndex(tmp_path / "memory.db")
    index.index("drive:stale", "drive://stale", "stale Drive record", {"source_system": "google_drive"})
    index.index("local:stale", "file://local", "local record remains")
    sync = DriveIndexer(index, FakeDrive([]))

    result = sync.reconcile_snapshot([DriveChange("current", "drive://current", "current Drive record")])

    assert result == {"changed": 1, "unchanged": 0, "deleted": 1}
    assert index.search("stale") == []
    assert index.search("local record")[0]["document_id"] == "local:stale"


def test_snapshot_reconciliation_is_limited_to_its_namespace(tmp_path):
    index = LocalKnowledgeIndex(tmp_path / "namespace-reconcile.db")
    index.index("drive:core-stale", "drive://core-stale", "stale core source", {"source_system": "google_drive", "namespace": "kalki_core"})
    index.index("drive:content-stale", "drive://content-stale", "stale story source", {"source_system": "google_drive", "namespace": "parampara_content"})
    sync = DriveIndexer(index, FakeDrive([]), namespace="kalki_core")
    sync.reconcile_snapshot([])
    assert "drive:core-stale" not in index.list_document_ids(source_system="google_drive", namespace="kalki_core")
    assert "drive:content-stale" in index.list_document_ids(source_system="google_drive", namespace="parampara_content")
