import sqlite3
from contextlib import closing

import pytest

from backend.fixtures.drive_outbox import DriveOutboxFixture, FakeDrive, Unconfirmed
from backend.knowledge_index import LocalKnowledgeIndex

KEY = "synthetic-op"
PAYLOAD = "synthetic cotton inventory"


def stores(tmp_path):
    return tmp_path / "outbox.sqlite", tmp_path / "fake-provider.sqlite"


def test_committed_fake_write_loses_reply_restart_reconciles_one_file_and_index(tmp_path):
    app, provider = stores(tmp_path)
    drive = FakeDrive(provider, lose_create_reply=True)
    outbox = DriveOutboxFixture(app, drive)
    with pytest.raises(TimeoutError):
        outbox.run(KEY, PAYLOAD)
    assert outbox.state(KEY) == "submitted"
    assert drive.object_count() == 1
    assert LocalKnowledgeIndex(app).search("cotton") == []

    drive = FakeDrive(provider)
    recovered = DriveOutboxFixture(app, drive)
    file_id = recovered.run(KEY, PAYLOAD)
    assert recovered.run(KEY, PAYLOAD) == file_id
    assert recovered.state(KEY) == "confirmed"
    assert drive.object_count() == 1
    assert [r["document_id"] for r in LocalKnowledgeIndex(app).search("cotton")] == [f"drive:{file_id}"]
    assert LocalKnowledgeIndex(app).list_document_ids(namespace="kalki_core") == [f"drive:{file_id}"]


def test_unavailable_lookup_does_not_retry_effect_or_index(tmp_path):
    app, provider = stores(tmp_path)
    with pytest.raises(TimeoutError):
        DriveOutboxFixture(app, FakeDrive(provider, lose_create_reply=True)).run(KEY, PAYLOAD)
    drive = FakeDrive(provider, lookup_unavailable=True)
    blocked = DriveOutboxFixture(app, drive)
    with pytest.raises(Unconfirmed):
        blocked.run(KEY, PAYLOAD)
    assert blocked.state(KEY) == "submitted"
    assert drive.object_count() == 1
    assert LocalKnowledgeIndex(app).search("cotton") == []


def test_missing_provider_match_is_unconfirmed_and_is_not_retried(tmp_path):
    app, provider = stores(tmp_path)
    drive = FakeDrive(provider)
    outbox = DriveOutboxFixture(app, drive)
    with closing(sqlite3.connect(app)) as db, db:
        db.execute("INSERT INTO fixture_drive_outbox VALUES (?, ?, 'submitted', NULL)",
                   (KEY, outbox.digest(PAYLOAD)))
    with pytest.raises(Unconfirmed):
        outbox.run(KEY, PAYLOAD)
    assert outbox.state(KEY) == "submitted"
    assert drive.object_count() == 0


def test_idempotency_conflict_preserves_original(tmp_path):
    app, provider = stores(tmp_path)
    drive = FakeDrive(provider)
    outbox = DriveOutboxFixture(app, drive)
    file_id = outbox.run(KEY, PAYLOAD)
    with pytest.raises(ValueError, match="different payload"):
        outbox.run(KEY, "different payload")
    assert outbox.run(KEY, PAYLOAD) == file_id
    assert drive.object_count() == 1


def test_receipt_crash_after_index_commit_replays_without_duplicate(tmp_path):
    app, provider = stores(tmp_path)
    drive = FakeDrive(provider)
    outbox = DriveOutboxFixture(app, drive)
    with closing(sqlite3.connect(app)) as db, db:
        db.execute("""CREATE TRIGGER reject_receipt BEFORE UPDATE ON fixture_drive_outbox
                      WHEN NEW.state='confirmed'
                      BEGIN SELECT RAISE(ABORT, 'injected receipt failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="injected receipt failure"):
        outbox.run(KEY, PAYLOAD)
    assert outbox.state(KEY) == "submitted"
    first_rows = LocalKnowledgeIndex(app).search("cotton")
    assert len(first_rows) == 1
    with closing(sqlite3.connect(app)) as db, db:
        db.execute("DROP TRIGGER reject_receipt")
    file_id = DriveOutboxFixture(app, FakeDrive(provider)).run(KEY, PAYLOAD)
    assert first_rows[0]["document_id"] == f"drive:{file_id}"
    assert LocalKnowledgeIndex(app).list_document_ids(namespace="kalki_core") == [f"drive:{file_id}"]
    assert drive.object_count() == 1


@pytest.mark.parametrize("effect", ["duplicate", "wrong_content"])
def test_conflicting_provider_evidence_is_not_indexed(tmp_path, effect):
    app, provider = stores(tmp_path)
    with pytest.raises(TimeoutError):
        DriveOutboxFixture(app, FakeDrive(provider, lose_create_reply=True)).run(KEY, PAYLOAD)
    drive = FakeDrive(provider)
    if effect == "duplicate":
        drive.create(KEY, PAYLOAD)
    else:
        with closing(sqlite3.connect(provider)) as db, db:
            db.execute("UPDATE fake_files SET content='mismatching material'")
    before = drive.object_count()
    outbox = DriveOutboxFixture(app, drive)
    with pytest.raises(Unconfirmed):
        outbox.run(KEY, PAYLOAD)
    assert drive.object_count() == before
    assert outbox.state(KEY) == "submitted"
    assert LocalKnowledgeIndex(app).list_document_ids(namespace="kalki_core") == []
