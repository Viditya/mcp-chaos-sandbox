"""Rehearse scoped offline access, revocation and lost acknowledgements."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from backend.drive_staging_preflight import FixtureGrant, StagingAction
from backend.fixtures.drive_outbox import DriveOutboxFixture, FakeDrive
from backend.fixtures.drive_staging_rehearsal import (
    FIXTURE_ACCOUNT, FIXTURE_FOLDER, StagingBlocked, StagingRehearsal,
)
from backend.knowledge_index import LocalKnowledgeIndex


NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
GRANT = FixtureGrant(FIXTURE_ACCOUNT, FIXTURE_FOLDER, frozenset(StagingAction), NOW + timedelta(hours=1))
READ_ONLY = replace(GRANT, capabilities=frozenset({StagingAction.READ_BACK}))
OP = "fixture-stage"
CONTENT = "synthetic inventory"


@pytest.mark.parametrize("mode", ["live", "production", "", True])
def test_nonfixture_mode_never_reads_grants_or_bootstraps_local_files(tmp_path, mode):
    app, provider = tmp_path / "app.db", tmp_path / "provider.db"

    def unexpected_grant():
        pytest.fail("live mode must stop before obtaining a grant")

    with pytest.raises(StagingBlocked, match="live_provider_not_enabled"):
        StagingRehearsal(app, provider, unexpected_grant, lambda: NOW, mode=mode)
    assert not app.exists()
    assert not provider.exists()


@pytest.mark.parametrize(("grant", "reason"), [
    (None, "not_fixture"),
    (READ_ONLY, "missing_capability"),
    (replace(GRANT, account_id="different_account"), "wrong_destination"),
    (replace(GRANT, folder_id="different_folder"), "wrong_destination"),
    (replace(GRANT, expires_at=NOW), "expired_or_revoked"),
])
def test_invalid_grant_never_submits_an_operation(tmp_path, grant, reason):
    app, provider = tmp_path / "app.db", tmp_path / "provider.db"
    with pytest.raises(StagingBlocked, match=reason):
        StagingRehearsal(app, provider, lambda: grant, lambda: NOW).run(OP, CONTENT)
    fixture = DriveOutboxFixture(app, FakeDrive(provider))
    assert fixture.state(OP) is None
    assert fixture.drive.object_count() == 0
    assert LocalKnowledgeIndex(app).list_document_ids() == []


def test_restart_rechecks_revocation_and_can_recover_with_read_only(tmp_path):
    app, provider = tmp_path / "app.db", tmp_path / "provider.db"
    with pytest.raises(TimeoutError):
        StagingRehearsal(app, provider, lambda: GRANT, lambda: NOW, lose_create_reply=True).run(OP, CONTENT)
    drive = FakeDrive(provider)
    fixture = DriveOutboxFixture(app, drive)
    committed, = drive.find(OP)
    assert fixture.state(OP) == "submitted"

    grant = replace(GRANT, revoked=True)
    reopened = StagingRehearsal(app, provider, lambda: grant, lambda: NOW)
    with pytest.raises(StagingBlocked, match="expired_or_revoked"):
        reopened.run(OP, CONTENT)
    assert fixture.state(OP) == "submitted"
    assert drive.object_count() == 1
    assert LocalKnowledgeIndex(app).list_document_ids() == []

    grant = READ_ONLY
    assert reopened.run(OP, CONTENT) == committed.file_id
    assert fixture.state(OP) == "confirmed"
    assert drive.object_count() == 1
    assert LocalKnowledgeIndex(app).list_document_ids() == [f"drive:{committed.file_id}"]
    grant = None
    with pytest.raises(StagingBlocked, match="not_fixture"):
        reopened.run(OP, CONTENT)

def test_revocation_between_preflight_and_create_is_checked_again(tmp_path):
    app, provider = tmp_path / "app.db", tmp_path / "provider.db"
    snapshots = iter([GRANT, GRANT, replace(GRANT, revoked=True)])
    runner = StagingRehearsal(app, provider, lambda: next(snapshots), lambda: NOW)
    with pytest.raises(StagingBlocked, match="expired_or_revoked"):
        runner.run(OP, CONTENT)
    drive = FakeDrive(provider)
    assert DriveOutboxFixture(app, drive).state(OP) == "submitted"
    assert drive.object_count() == 0
    assert LocalKnowledgeIndex(app).list_document_ids() == []
