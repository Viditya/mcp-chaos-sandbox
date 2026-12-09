"""Local-only crash fixture. Not a Google Drive writer or production workflow."""
from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from uuid import uuid4

from backend.knowledge_index import LocalKnowledgeIndex


class ReconciliationBlock(str, Enum):
    LOOKUP_UNAVAILABLE = "lookup_unavailable"
    NO_MATCH = "no_match"
    AMBIGUOUS_MATCH = "ambiguous_match"
    MALFORMED_OBSERVATION = "malformed_observation"
    CONTENT_MISMATCH = "content_mismatch"


class Unconfirmed(RuntimeError):
    """Preserve the outbox entry; do not issue another create."""

    def __init__(self, reason: ReconciliationBlock):
        self.reason = reason
        super().__init__(f"Provider proof is unconfirmed ({reason.value}); not retrying create.")


@dataclass(frozen=True)
class FakeFile:
    file_id: str
    content: str


class FakeDrive:
    """Non-idempotent by design: each create makes a new local fixture file."""

    def __init__(self, path: Path, *, lose_create_reply=False, lookup_unavailable=False):
        self.path = path
        self.lose_create_reply = lose_create_reply
        self.lookup_unavailable = lookup_unavailable
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS fake_files (
                       id TEXT PRIMARY KEY, operation TEXT NOT NULL, content TEXT NOT NULL)""")

    def create(self, operation: str, content: str) -> FakeFile:
        file = FakeFile(str(uuid4()), content)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO fake_files VALUES (?, ?, ?)", (file.file_id, operation, content))
        if self.lose_create_reply:
            raise TimeoutError("Injected: fake provider committed before the reply was lost.")
        return file

    def find(self, operation: str) -> list[FakeFile]:
        if self.lookup_unavailable:
            raise TimeoutError("Injected: provider lookup unavailable.")
        with closing(sqlite3.connect(self.path)) as db:
            return [FakeFile(*row) for row in db.execute(
                "SELECT id, content FROM fake_files WHERE operation=? LIMIT 2", (operation,))]

    def object_count(self) -> int:
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT COUNT(*) FROM fake_files").fetchone()[0]


class DriveOutboxFixture:
    """Persist intent, reconcile an uncertain effect and index it before receipt."""

    def __init__(self, path: Path, drive: FakeDrive):
        self.path, self.drive = path, drive
        self.index = LocalKnowledgeIndex(path)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS fixture_drive_outbox (
                operation TEXT PRIMARY KEY, digest TEXT NOT NULL,
                state TEXT NOT NULL CHECK (state IN ('submitted','confirmed')),
                file_id TEXT, CHECK ((state='confirmed') = (file_id IS NOT NULL))
            )""")

    @staticmethod
    def digest(content: str) -> str:
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    def state(self, operation: str) -> str | None:
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT state FROM fixture_drive_outbox WHERE operation=?", (operation,)).fetchone()
            return row[0] if row else None

    def run(self, operation: str, content: str) -> str:
        if not operation or not content:
            raise ValueError("The fixture requires an operation ID and content.")
        digest = self.digest(content)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT digest, file_id FROM fixture_drive_outbox WHERE operation=?",
                             (operation,)).fetchone()
            if row is None:
                db.execute("INSERT INTO fixture_drive_outbox VALUES (?, ?, 'submitted', NULL)", (operation, digest))
            elif row[0] != digest:
                raise ValueError("Operation ID was already submitted for a different payload.")
            elif row[1] is not None:
                return row[1]

        if row is None:
            file = self.drive.create(operation, content)
        else:
            try:
                matches = self.drive.find(operation)
            except TimeoutError as exc:
                raise Unconfirmed(ReconciliationBlock.LOOKUP_UNAVAILABLE) from exc
            if not isinstance(matches, list):
                raise Unconfirmed(ReconciliationBlock.MALFORMED_OBSERVATION)
            if not matches:
                raise Unconfirmed(ReconciliationBlock.NO_MATCH)
            if len(matches) != 1:
                raise Unconfirmed(ReconciliationBlock.AMBIGUOUS_MATCH)
            file = matches[0]

        if not (
            isinstance(file, FakeFile)
            and isinstance(file.file_id, str)
            and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", file.file_id)
            and isinstance(file.content, str)
        ):
            raise Unconfirmed(ReconciliationBlock.MALFORMED_OBSERVATION)
        try:
            observed_digest = self.digest(file.content)
        except UnicodeEncodeError as exc:
            raise Unconfirmed(ReconciliationBlock.MALFORMED_OBSERVATION) from exc
        if observed_digest != digest:
            raise Unconfirmed(ReconciliationBlock.CONTENT_MISMATCH)
        self.index.index(f"drive:{file.file_id}", f"fake-drive://{file.file_id}", file.content,
                         {"source_system": "fake_drive"})
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE fixture_drive_outbox SET state='confirmed', file_id=? WHERE operation=?",
                       (file.file_id, operation))
        return file.file_id
