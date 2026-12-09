"""Offline fault matrix: real SQLite state, fake provider. No network."""
import sqlite3
from contextlib import closing

import pytest

from backend.fixtures.drive_outbox import DriveOutboxFixture, FakeDrive, Unconfirmed
from backend.knowledge_index import LocalKnowledgeIndex


OPERATION = "lost-reply-run"
PAYLOAD = "synthetic cotton order"


@pytest.mark.parametrize(
    ("cut", "state", "provider_count", "index_count", "recovers"),
    [
        ("before_provider_commit", "submitted", 0, 0, False),
        ("after_provider_commit", "submitted", 1, 0, True),
        ("before_index_commit", "submitted", 1, 0, True),
        ("after_index_commit", "submitted", 1, 1, True),
        ("before_receipt_commit", "submitted", 1, 1, True),
        ("after_receipt_commit", "confirmed", 1, 1, True),
    ],
)
def test_lost_acknowledgement_matrix(tmp_path, monkeypatch, cut, state, provider_count,
                                     index_count, recovers):
    app, provider = tmp_path / "outbox.sqlite", tmp_path / "provider.sqlite"
    outbox = DriveOutboxFixture(app, FakeDrive(provider))

    def lose_reply(*_args, **_kwargs):
        raise TimeoutError(cut)

    def inject_after(real):
        def wrapped(*args, **kwargs):
            real(*args, **kwargs)
            lose_reply()
        return wrapped

    if cut == "before_receipt_commit":
        with closing(sqlite3.connect(app)) as db, db:
            db.execute("""CREATE TRIGGER inject_receipt_failure BEFORE UPDATE ON fixture_drive_outbox
                WHEN NEW.state='confirmed'
                BEGIN SELECT RAISE(ABORT, 'before_receipt_commit'); END""")

    with monkeypatch.context() as patch:
        if cut == "before_provider_commit":
            patch.setattr(outbox.drive, "create", lose_reply)
        elif cut == "after_provider_commit":
            patch.setattr(outbox.drive, "create", inject_after(outbox.drive.create))
        elif cut == "before_index_commit":
            patch.setattr(outbox.index, "index", lose_reply)
        elif cut == "after_index_commit":
            patch.setattr(outbox.index, "index", inject_after(outbox.index.index))
        elif cut == "after_receipt_commit":
            patch.setattr(outbox, "run", inject_after(outbox.run))
        failure = sqlite3.IntegrityError if cut == "before_receipt_commit" else TimeoutError
        with pytest.raises(failure, match=cut):
            outbox.run(OPERATION, PAYLOAD)

    # Observe the durable state before any retry, through fresh connections.
    reopened = DriveOutboxFixture(app, FakeDrive(provider))
    assert reopened.state(OPERATION) == state
    assert reopened.drive.object_count() == provider_count
    index = LocalKnowledgeIndex(app)
    assert len(index.list_document_ids(namespace="kalki_core")) == index_count

    if cut == "before_receipt_commit":
        with closing(sqlite3.connect(app)) as db, db:
            db.execute("DROP TRIGGER inject_receipt_failure")

    def unexpected_side_effect(*_args, **_kwargs):
        pytest.fail("unexpected extra provider or index work during replay")

    monkeypatch.setattr(reopened.drive, "create", unexpected_side_effect)

    if not recovers:
        with pytest.raises(Unconfirmed):
            reopened.run(OPERATION, PAYLOAD)
        assert reopened.state(OPERATION) == "submitted"
        assert reopened.drive.object_count() == 0
        assert index.list_document_ids(namespace="kalki_core") == []
        return

    with closing(sqlite3.connect(provider)) as db:
        expected_file_id, = db.execute(
            "SELECT id FROM fake_files WHERE operation=?", (OPERATION,),
        ).fetchone()

    if state == "confirmed":
        # Once a receipt is durable, replay needs neither lookup nor indexing.
        monkeypatch.setattr(reopened.drive, "find", unexpected_side_effect)
        monkeypatch.setattr(reopened.index, "index", unexpected_side_effect)
    assert reopened.run(OPERATION, PAYLOAD) == expected_file_id
    assert reopened.state(OPERATION) == "confirmed"
    assert reopened.drive.object_count() == 1
    assert index.list_document_ids(namespace="kalki_core") == [f"drive:{expected_file_id}"]
