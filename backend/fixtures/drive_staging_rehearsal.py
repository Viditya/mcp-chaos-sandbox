"""Local staging rehearsal only. No live provider can be selected here."""
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Literal

from backend.drive_staging_preflight import (
    FixtureGrant, StagingAction, StagingDecision, preflight_fixture_grant,
)
from backend.fixtures.drive_outbox import DriveOutboxFixture, FakeDrive, FakeFile


FIXTURE_ACCOUNT = "synthetic_staging_account"
FIXTURE_FOLDER = "synthetic_staging_folder"
GrantReader = Callable[[], FixtureGrant | None]
Clock = Callable[[], datetime]


class StagingBlocked(RuntimeError):
    """Only a status code is exposed; never include credential or payload data."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class _ScopedFakeDrive(FakeDrive):
    def __init__(self, path: Path, read_grant: GrantReader, clock: Clock, *, lose_create_reply: bool):
        self._read_grant, self._clock = read_grant, clock
        super().__init__(path, lose_create_reply=lose_create_reply)

    def require(self, action: StagingAction) -> None:
        decision = preflight_fixture_grant(
            self._read_grant(), account_id=FIXTURE_ACCOUNT, folder_id=FIXTURE_FOLDER,
            action=action, now=self._clock(),
        )
        if decision is not StagingDecision.ALLOW_FIXTURE:
            raise StagingBlocked(decision.value)

    def create(self, operation: str, content: str) -> FakeFile:
        self.require(StagingAction.CREATE)
        return super().create(operation, content)

    def find(self, operation: str) -> list[FakeFile]:
        self.require(StagingAction.READ_BACK)
        return super().find(operation)


class StagingRehearsal:
    """Run with current fake capabilities checked on every provider access."""

    def __init__(
        self, app: Path, provider: Path, read_grant: GrantReader, clock: Clock, *,
        mode: Literal["fixture"] = "fixture", lose_create_reply: bool = False,
    ):
        if mode != "fixture" or type(mode) is not str:
            raise StagingBlocked("live_provider_not_enabled")
        self._drive = _ScopedFakeDrive(provider, read_grant, clock, lose_create_reply=lose_create_reply)
        self._outbox = DriveOutboxFixture(app, self._drive)

    def run(self, operation: str, content: str) -> str:
        # Even a previously confirmed local receipt requires current read permission here.
        self._drive.require(StagingAction.READ_BACK)
        if self._outbox.state(operation) is None:
            # Avoid recording a submitted operation if the initial grant already forbids it.
            self._drive.require(StagingAction.CREATE)
        return self._outbox.run(operation, content)
