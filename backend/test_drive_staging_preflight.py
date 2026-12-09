from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from backend.drive_staging_preflight import (
    FixtureGrant, StagingAction, StagingDecision, preflight_fixture_grant,
)


NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
GRANT = FixtureGrant("fake_account", "fake_folder", frozenset({StagingAction.READ_BACK}), NOW + timedelta(hours=1))


@pytest.mark.parametrize(("grant", "request_fields", "expected"), [
    (GRANT, {}, StagingDecision.ALLOW_FIXTURE),
    (replace(GRANT, capabilities=frozenset(StagingAction)), {"action": StagingAction.CREATE}, StagingDecision.ALLOW_FIXTURE),
    (GRANT, {"action": StagingAction.CREATE}, StagingDecision.MISSING_CAPABILITY),
    (replace(GRANT, capabilities=frozenset({StagingAction.CREATE})), {}, StagingDecision.MISSING_CAPABILITY),
    (GRANT, {"account_id": "wrong_account"}, StagingDecision.WRONG_DESTINATION),
    (GRANT, {"folder_id": "wrong_folder"}, StagingDecision.WRONG_DESTINATION),
    (replace(GRANT, folder_id="*"), {"folder_id": "*"}, StagingDecision.INVALID_GRANT),
    (replace(GRANT, expires_at=NOW), {}, StagingDecision.EXPIRED_OR_REVOKED),
    (replace(GRANT, revoked=True), {}, StagingDecision.EXPIRED_OR_REVOKED),
    (replace(GRANT, expires_at=NOW.replace(tzinfo=None)), {}, StagingDecision.INVALID_GRANT),
    (replace(GRANT, capabilities=frozenset({"read_back"})), {}, StagingDecision.INVALID_GRANT),
    (GRANT, {"action": "read_back"}, StagingDecision.INVALID_GRANT),
    (None, {}, StagingDecision.NOT_FIXTURE),
    ({"account_id": "fake_account"}, {}, StagingDecision.NOT_FIXTURE),
])
def test_offline_scope_checks(grant, request_fields, expected):
    args = dict(account_id="fake_account", folder_id="fake_folder", action=StagingAction.READ_BACK, now=NOW)
    assert preflight_fixture_grant(grant, **(args | request_fields)) is expected
