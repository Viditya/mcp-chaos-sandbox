"""Crash-replay checks using disposable files and fresh Python processes."""
import hashlib
from pathlib import Path
import subprocess
import sys

import pytest

from backend.fixtures.drive_outbox import DriveOutboxFixture, FakeDrive


CHILD = """
import os
from pathlib import Path
import sys
from backend.fixtures.drive_outbox import DriveOutboxFixture, FakeDrive

phase, app_db, provider_db, operation, payload = sys.argv[1:]

class FixtureDrive(FakeDrive):
    def create(self, operation, content):
        if phase == "recovery":
            raise AssertionError("Recovery must reconcile, not create")
        result = super().create(operation, content)
        if phase == "after-provider":
            os._exit(41)
        return result

outbox = DriveOutboxFixture(Path(app_db), FixtureDrive(Path(provider_db)))
if phase == "after-index":
    index_document = outbox.index.index
    def exit_after_index(*args, **kwargs):
        index_document(*args, **kwargs)
        os._exit(42)
    outbox.index.index = exit_after_index
print(outbox.run(operation, payload))
"""


@pytest.mark.parametrize(
    "phase,exit_code,index_count",
    [("after-provider", 41, 0), ("after-index", 42, 1)],
)
def test_checkpoint_replays_after_real_process_exit(tmp_path, phase, exit_code, index_count):
    app, provider = tmp_path / "local.db", tmp_path / "provider.db"
    operation, payload = "operation-001", "cotton rain report"
    root = Path(__file__).resolve().parents[1]

    def child(stage):
        return subprocess.run(
            [sys.executable, "-I", "-c",
             "import sys; sys.path.insert(0, sys.argv.pop(1))\n" + CHILD,
             str(root), stage, str(app), str(provider), operation, payload],
            cwd=root, capture_output=True, text=True, timeout=15,
        )

    interrupted = child(phase)
    assert interrupted.returncode == exit_code, interrupted.stderr
    drive = FakeDrive(provider)
    (original,) = drive.find(operation)
    assert drive.object_count() == 1
    outbox = DriveOutboxFixture(app, drive)
    assert outbox.state(operation) == "submitted"
    earlier = outbox.index.search("cotton")
    assert len(earlier) == index_count

    for _ in range(2):
        recovered = child("recovery")
        assert recovered.returncode == 0, recovered.stderr
        assert recovered.stdout.strip() == original.file_id
    assert drive.object_count() == 1
    assert outbox.state(operation) == "confirmed"
    (indexed,) = outbox.index.search("cotton")
    assert indexed["document_id"] == f"drive:{original.file_id}"
    assert indexed["content_hash"] == hashlib.sha256(payload.encode()).hexdigest()
    assert not earlier or earlier == [indexed]
