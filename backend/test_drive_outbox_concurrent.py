"""Real worker-process death with SQLite stores and an offline provider."""
import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock

import pytest

from backend.fixtures.drive_outbox import DriveOutboxFixture, FakeDrive, Unconfirmed
from backend.knowledge_index import LocalKnowledgeIndex


OP = "synthetic-concurrent-op"
PAYLOAD = "synthetic cotton bin"


def _pause_at_create(app, provider, committed, ready, idle):
    drive = FakeDrive(provider)
    outbox = DriveOutboxFixture(app, drive)
    original_create = drive.create

    def gated_create(operation, content):
        if committed:
            ready.send(original_create(operation, content).file_id)
        else:
            ready.send(None)
        if not idle.wait(45):  # test parent kills this worker instead of giving permission
            raise TimeoutError("test worker was not stopped")
        raise AssertionError("test worker must not resume")

    drive.create = gated_create
    outbox.run(OP, PAYLOAD)


@pytest.mark.parametrize(("committed", "kill_first"), [
    pytest.param(False, False, id="pre-write-concurrent"),
    pytest.param(True, False, id="post-write-concurrent"),
    pytest.param(True, True, id="post-write-process-death"),
])
def test_two_recoverers_and_killed_worker(tmp_path, monkeypatch, committed, kill_first):
    """Contenders observe a pending receipt before or after the worker dies."""
    app = tmp_path / "app.sqlite"
    provider = tmp_path / "provider.sqlite"
    contenders = [DriveOutboxFixture(app, FakeDrive(provider)) for _ in range(2)]
    ctx = multiprocessing.get_context("spawn")
    reader, writer = ctx.Pipe(duplex=False)
    idle = ctx.Event()
    worker = ctx.Process(target=_pause_at_create, args=(app, provider, committed, writer, idle))
    worker.start()
    writer.close()
    try:
        assert reader.poll(15), "worker never reached the fake provider cut point"
        expected_id = reader.recv()
        assert worker.is_alive()
        assert contenders[0].state(OP) == "submitted"
        if kill_first:
            worker.kill()
            worker.join(10)
            assert worker.exitcode is not None and worker.exitcode < 0

        both_reading = Barrier(2, timeout=10)

        def gate_find(find):
            def find_after_both_arrive(operation):
                both_reading.wait()
                return find(operation)
            return find_after_both_arrive

        def forbid_create(*_args):
            pytest.fail("recovery must not create another object")

        def recover(outbox):
            try:
                return outbox.run(OP, PAYLOAD)
            except Unconfirmed:
                if committed:
                    raise
                return None

        index_changes = []
        changes_lock = Lock()

        def count_index_changes(index):
            def index_and_record(*args, **kwargs):
                result = index(*args, **kwargs)
                with changes_lock:
                    index_changes.append(result["changed"])
                return result
            return index_and_record

        for outbox in contenders:
            monkeypatch.setattr(outbox.index, "index", count_index_changes(outbox.index.index))
            monkeypatch.setattr(outbox.drive, "find", gate_find(outbox.drive.find))
            monkeypatch.setattr(outbox.drive, "create", forbid_create)

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert list(pool.map(recover, contenders)) == [expected_id, expected_id]
        assert sorted(index_changes) == ([False, True] if committed else [])
    finally:
        if worker.is_alive():
            worker.kill()
        worker.join(10)
        reader.close()

    assert worker.exitcode is not None and worker.exitcode < 0
    reopened = DriveOutboxFixture(app, FakeDrive(provider))
    monkeypatch.setattr(reopened.drive, "create", forbid_create)
    indexed = LocalKnowledgeIndex(app).list_document_ids(namespace="kalki_core")
    if committed:
        assert expected_id
        assert reopened.state(OP) == "confirmed"
        assert reopened.run(OP, PAYLOAD) == expected_id
        assert reopened.drive.object_count() == 1
        assert indexed == [f"drive:{expected_id}"]
    else:
        assert reopened.state(OP) == "submitted"
        with pytest.raises(Unconfirmed):
            reopened.run(OP, PAYLOAD)
        assert reopened.drive.object_count() == 0
        assert indexed == []
