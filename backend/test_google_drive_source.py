import httpx
import pytest

from backend.drive_indexer import DriveIndexer
from backend.knowledge_index import LocalKnowledgeIndex
from backend.google_drive_source import GoogleDriveSource


def test_source_bootstraps_snapshot_and_checkpoint_from_drive_start_token():
    def handler(request):
        assert request.headers["Authorization"] == "Bearer test-token"
        if request.url.path.endswith("/changes/startPageToken"):
            return httpx.Response(200, json={"startPageToken": "start-1"})
        if request.url.path.endswith("/files"):
            return httpx.Response(200, json={"files": [{
                "id": "text-1", "name": "notes.txt", "mimeType": "text/plain",
                "modifiedTime": "2026-12-02T10:00:00Z", "webViewLink": "https://drive.google.com/text",
            }]})
        if request.url.params.get("alt") == "media":
            return httpx.Response(200, content=b"Initial corpus")
        raise AssertionError(f"Unexpected Drive request: {request.url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        source = GoogleDriveSource(lambda: "test-token", client=client)
        changes, token = source.list_changes(None)

    assert [(change.file_id, change.content) for change in changes] == [("text-1", "Initial corpus")]
    assert token == "start-1"


def test_source_paginates_changes_and_exports_docs_and_text():
    calls = []

    def handler(request):
        path = request.url.path
        calls.append((path, dict(request.url.params)))
        if request.url.params.get("alt") == "media":
            return httpx.Response(200, content=b"Plain evidence")
        if path.endswith("/changes"):
            if request.url.params["pageToken"] == "start-1":
                return httpx.Response(200, json={
                    "nextPageToken": "page-2",
                    "changes": [{"fileId": "doc-1", "file": {"id": "doc-1"}}],
                })
            return httpx.Response(200, json={
                "newStartPageToken": "start-2",
                "changes": [{"fileId": "text-1", "file": {"id": "text-1"}}],
            })
        if path.endswith("/files/doc-1"):
            return httpx.Response(200, json={
                "id": "doc-1", "name": "Source", "mimeType": GoogleDriveSource.DOC_MIME,
                "modifiedTime": "2026-12-01T10:00:00Z", "webViewLink": "https://drive.google.com/doc",
                "parents": ["folder-1"],
            })
        if path.endswith("/files/doc-1/export"):
            assert request.url.params["mimeType"] == "text/plain"
            return httpx.Response(200, content=b"Document evidence")
        if path.endswith("/files/text-1"):
            return httpx.Response(200, json={
                "id": "text-1", "name": "notes.txt", "mimeType": "text/plain",
                "modifiedTime": "2026-12-02T10:00:00Z", "parents": [],
            })
        raise AssertionError(f"Unexpected Drive request: {request.url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        source = GoogleDriveSource(lambda: "token", client=client)
        changes, token = source.list_changes("start-1")

    assert token == "start-2"
    assert [(change.file_id, change.content) for change in changes] == [
        ("doc-1", "Document evidence"),
        ("text-1", "Plain evidence"),
    ]
    assert changes[0].metadata["drive_path"] == "folder-1/Source"
    assert any(params.get("pageToken") == "page-2" for path, params in calls if path.endswith("/changes"))


def test_source_removes_prior_extraction_when_file_changes_to_unsupported_mime():
    def handler(request):
        if request.url.path.endswith("/changes"):
            return httpx.Response(200, json={
                "newStartPageToken": "start-2",
                "changes": [{"fileId": "pdf-1", "file": {"id": "pdf-1"}}],
            })
        return httpx.Response(200, json={"id": "pdf-1", "mimeType": "application/pdf"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        source = GoogleDriveSource(lambda: "token", client=client)
        changes, token = source.list_changes("start-1")

    assert token == "start-2"
    assert len(changes) == 1
    assert changes[0].file_id == "pdf-1"
    assert changes[0].deleted is True


def test_source_rejects_exports_larger_than_configured_limit():
    def handler(request):
        return httpx.Response(200, content=b"12345")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        source = GoogleDriveSource(lambda: "token", client=client, max_bytes=4)
        with pytest.raises(ValueError, match="exceeds"):
            source._extract("text-1", "text/plain")


def test_drive_http_snapshot_flows_through_indexer_into_namespace_search(tmp_path):
    def handler(request):
        path = request.url.path
        if path.endswith("/changes/startPageToken"):
            return httpx.Response(200, json={"startPageToken": "initial-token"})
        if path.endswith("/files"):
            return httpx.Response(200, json={"files": [{
                "id": "source-1", "name": "evidence.txt", "mimeType": "text/plain",
                "modifiedTime": "2026-12-02T10:00:00Z",
                "webViewLink": "https://drive.google.com/source-1",
            }]})
        if request.url.params.get("alt") == "media":
            return httpx.Response(200, content=b"Source reported: a testable Drive passage")
        raise AssertionError(f"Unexpected Drive request: {request.url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        source = GoogleDriveSource(lambda: "token", client=client)
        index = LocalKnowledgeIndex(str(tmp_path / "memory.db"))
        sync = DriveIndexer(index, source, namespace="parampara_content")
        stats = sync.sync_once()

    assert stats == {"changed": 1, "unchanged": 0, "deleted": 0, "checkpoint_advanced": True}
    assert index.get_sync_token("google_drive:parampara_content") == "initial-token"
    matches = index.search("testable Drive passage", namespace="parampara_content")
    assert [match["document_id"] for match in matches] == ["drive:source-1"]
    assert matches[0]["metadata"]["claim_class"] == "OPEN"
    assert matches[0]["metadata"]["rights_status"] == "unreviewed"
    assert index.search("testable Drive passage", namespace="kalki_core") == []
