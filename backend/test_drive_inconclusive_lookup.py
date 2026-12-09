"""Negative controls for synthetic provider responses and a later healthy lookup."""
import pytest

from backend.fixtures.drive_outbox import (
    DriveOutboxFixture, FakeDrive, FakeFile, ReconciliationBlock, Unconfirmed,
)


@pytest.mark.parametrize(
    ("bad_lookup", "reason"),
    [
        ("offline", ReconciliationBlock.LOOKUP_UNAVAILABLE),
        ("zero", ReconciliationBlock.NO_MATCH),
        ("repeated_id", ReconciliationBlock.AMBIGUOUS_MATCH),
        ("two_objects", ReconciliationBlock.AMBIGUOUS_MATCH),
        ("blank_id", ReconciliationBlock.MALFORMED_OBSERVATION),
        ("invalid_content", ReconciliationBlock.MALFORMED_OBSERVATION),
        ("invalid_response", ReconciliationBlock.MALFORMED_OBSERVATION),
        ("invalid_encoding", ReconciliationBlock.MALFORMED_OBSERVATION),
        ("digest", ReconciliationBlock.CONTENT_MISMATCH),
    ],
)
def test_inconclusive_lookup_never_creates_or_indexes_and_can_recover(
    tmp_path, monkeypatch, bad_lookup, reason,
):
    operation, content = "offline-operation", "synthetic delivery note"
    app, provider = tmp_path / "app.sqlite", tmp_path / "provider.sqlite"
    with pytest.raises(TimeoutError):
        DriveOutboxFixture(app, FakeDrive(provider, lose_create_reply=True)).run(operation, content)
    drive = FakeDrive(provider)
    original, = drive.find(operation)
    reopened = DriveOutboxFixture(app, drive)

    def inconclusive(_operation):
        if bad_lookup == "offline":
            raise TimeoutError("injected provider outage")
        return {
            "zero": [],
            "repeated_id": [original, original],
            "two_objects": [original, FakeFile("another-id", content)],
            "blank_id": [FakeFile("", content)],
            "invalid_content": [FakeFile(original.file_id, None)],
            "invalid_response": {"object": original},
            "invalid_encoding": [FakeFile(original.file_id, "\ud800")],
            "digest": [FakeFile(original.file_id, "different bytes")],
        }[bad_lookup]

    def unexpected_write(*_args, **_kwargs):
        pytest.fail("inconclusive evidence must not cause another write")

    monkeypatch.setattr(drive, "create", unexpected_write)
    with monkeypatch.context() as patched:
        patched.setattr(drive, "find", inconclusive)
        patched.setattr(reopened.index, "index", unexpected_write)
        with pytest.raises(Unconfirmed) as blocked:
            reopened.run(operation, content)
        assert blocked.value.reason is reason
        assert reopened.state(operation) == "submitted"
        assert reopened.index.list_document_ids(namespace="kalki_core") == []
        assert drive.object_count() == 1

    assert reopened.run(operation, content) == original.file_id
    assert reopened.state(operation) == "confirmed"
    assert reopened.index.list_document_ids(namespace="kalki_core") == [f"drive:{original.file_id}"]
    assert drive.object_count() == 1
