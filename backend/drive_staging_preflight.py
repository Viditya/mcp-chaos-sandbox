"""Synthetic Drive access-scope preflight. Never interprets or uses OAuth tokens."""
import re
from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class StagingAction(str, Enum):
    CREATE = "create"
    READ_BACK = "read_back"


class StagingDecision(str, Enum):
    ALLOW_FIXTURE = "allow_fixture"
    NOT_FIXTURE = "not_fixture"
    INVALID_GRANT = "invalid_grant"
    EXPIRED_OR_REVOKED = "expired_or_revoked"
    WRONG_DESTINATION = "wrong_destination"
    MISSING_CAPABILITY = "missing_capability"


@dataclass(frozen=True)
class FixtureGrant:
    account_id: str
    folder_id: str
    capabilities: frozenset[StagingAction]
    expires_at: datetime
    revoked: bool = False


def preflight_fixture_grant(
    grant: FixtureGrant | None,
    *,
    account_id: str,
    folder_id: str,
    action: StagingAction,
    now: datetime,
) -> StagingDecision:
    """Allow only an explicit fake grant for the exact action and destination."""
    if type(grant) is not FixtureGrant:
        return StagingDecision.NOT_FIXTURE
    identifiers = (grant.account_id, grant.folder_id, account_id, folder_id)
    if not (
        all(type(identifier) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", identifier)
            for identifier in identifiers)
        and type(grant.capabilities) is frozenset
        and all(type(capability) is StagingAction for capability in grant.capabilities)
        and type(action) is StagingAction
        and type(grant.revoked) is bool
        and type(now) is datetime
        and now.utcoffset() is not None
        and type(grant.expires_at) is datetime
        and grant.expires_at.utcoffset() is not None
    ):
        return StagingDecision.INVALID_GRANT
    if grant.revoked or grant.expires_at <= now:
        return StagingDecision.EXPIRED_OR_REVOKED
    if (grant.account_id, grant.folder_id) != (account_id, folder_id):
        return StagingDecision.WRONG_DESTINATION
    if action not in grant.capabilities:
        return StagingDecision.MISSING_CAPABILITY
    return StagingDecision.ALLOW_FIXTURE
