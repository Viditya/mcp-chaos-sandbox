"""Loopback FastAPI acceptance with a real forced process exit; synthetic only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

import pytest


ROOT = Path(__file__).resolve().parents[1]
START = r"""
import os
import sys
import time
from pathlib import Path
import uvicorn
from backend import run_ledger
if sys.argv[1] == "cut":
    run_ledger.LEASE_SECONDS = 3
    real_event = run_ledger.RunLedger.record_worker_event
    def event(self, key, run_id, phase):
        if key == "restart-interrupted" and phase is run_ledger.WorkerEvent.RETURNED:
            os._exit(71)
        return real_event(self, key, run_id, phase)
    run_ledger.RunLedger.record_worker_event = event
if sys.argv[1] in ("hold", "peer"):
    real_complete = run_ledger.RunLedger.complete
    sync = Path(os.environ["KALKI_FIXTURE_SYNC_DIR"])
    def complete(self, key, run_id, result):
        if key == "parallel-fixture":
            with (sync / (sys.argv[1] + ".commit-attempts")).open("a") as trace:
                print(run_id, file=trace)
            if sys.argv[1] == "hold":
                deadline = time.monotonic() + 10
                while not (sync / "release").exists():
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Fixture commit barrier was not released.")
                    time.sleep(0.01)
        return real_complete(self, key, run_id, result)
    run_ledger.RunLedger.complete = complete
if sys.argv[1] == "drop-stop-ack":
    real_stop = run_ledger.RunLedger.stop
    def stop(self, run_id):
        real_stop(self, run_id)
        if self.status(run_id)["execution"] == "stop_recorded":
            os._exit(72)  # durable Stop, no HTTP response
    run_ledger.RunLedger.stop = stop
if sys.argv[1] == "drop-result-ack":
    real_complete = run_ledger.RunLedger.complete
    sync = Path(os.environ["KALKI_FIXTURE_SYNC_DIR"])
    def complete(self, key, run_id, result):
        saved = real_complete(self, key, run_id, result)
        if key == "drop-result-ack" and saved:
            (sync / "saved-run-id").write_text(run_id)
            os._exit(73)  # durable result, no HTTP response
        return saved
    run_ledger.RunLedger.complete = complete
uvicorn.run("backend.main:app", host="127.0.0.1", port=0, log_level="info", access_log=False)
"""


@contextmanager
def server(tmp_path, env, mode, *, root=ROOT, start=START):
    log_path = tmp_path / f"{mode}.log"
    with log_path.open("wb") as log:
        process = subprocess.Popen([sys.executable, "-c", start, mode], cwd=root, env=env,
                                   stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 18
            while time.monotonic() < deadline and process.poll() is None:
                match = re.search(r"running on http://127[.]0[.]0[.]1:([0-9]+)", log_path.read_text())
                if match:
                    yield process, f"http://127.0.0.1:{match[1]}"
                    return
                time.sleep(0.05)
            pytest.fail("Loopback server did not start:\n" + log_path.read_text()[-3000:])
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def test_http_restart_distinguishes_committed_and_interrupted_run(tmp_path):
    token = uuid4().hex + uuid4().hex
    env = {
        "PATH": os.defpath, "SANDBOX_BEARER_TOKEN": token,
        "KALKI_MEMORY_DB": str(tmp_path / "isolated.db"),
        "KALKI_PAID_ENABLED": "0", "KALKI_OBSERVABILITY": "off",
    }
    opener = build_opener(ProxyHandler({}))

    def call(origin, path, body=None):
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        req = Request(origin + path, data=json.dumps(body).encode() if body is not None else None,
                      headers=headers)
        try:
            response = opener.open(req, timeout=5)
        except HTTPError as exc:
            response = exc
        with response:
            return response.code, response.headers.get("X-KALKI-Run-ID"), json.load(response)

    def body(key):
        return {"session_id": key, "idempotency_key": key,
                "intent_query": "Synthetic restart fixture", "intent_confidence": 1,
                "target_sandbox": "chaos-harness"}

    path = "/api/v1/chaos/execute"
    with server(tmp_path, env, "cut") as (process, origin):
        status, saved_id, saved_body = call(origin, path, body("restart-committed"))
        assert status == 200 and saved_id
        with pytest.raises((http.client.RemoteDisconnected, ConnectionResetError)):
            call(origin, path, body("restart-interrupted"))
        assert process.wait(timeout=5) == 71  # actual process died before completion

    with server(tmp_path, env, "recover") as (new_process, origin):
        assert new_process.pid != process.pid
        assert call(origin, path, body("restart-committed")) == (200, saved_id, saved_body)
        status, _, saved = call(origin, f"/api/v1/runs/{saved_id}")
        assert status == 200 and saved["execution"] == "result_saved"
        assert saved["delivery"] == "unknown"
        assert [e["kind"] for e in saved["events"]] == ["claimed", "gate_evaluated", "worker_started", "worker_returned", "result_saved"]

        status, interrupted_id, _ = call(origin, path, body("restart-interrupted"))
        assert status == 409 and interrupted_id and interrupted_id != saved_id
        deadline = time.monotonic() + 6
        while True:
            status, _, result = call(origin, f"/api/v1/runs/{interrupted_id}")
            assert status == 200 and result["delivery"] == "unknown"
            assert [e["kind"] for e in result["events"]] == ["claimed", "gate_evaluated", "worker_started"]
            if result["execution"] == "needs_reconciliation":
                break
            assert result["execution"] == "lease_open"
            assert time.monotonic() < deadline, "Interrupted fixture did not become unconfirmed."
            time.sleep(0.05)
        status, replay_id, _ = call(origin, path, body("restart-interrupted"))
        assert (status, replay_id) == (409, interrupted_id)
        assert call(origin, f"/api/v1/runs/{interrupted_id}")[2] == result


def test_overlapping_posts_across_processes_execute_once(tmp_path):
    token = uuid4().hex + uuid4().hex
    env = {
        "PATH": os.defpath, "SANDBOX_BEARER_TOKEN": token,
        "KALKI_MEMORY_DB": str(tmp_path / "shared-fixture.db"),
        "KALKI_PAID_ENABLED": "0", "KALKI_OBSERVABILITY": "off",
        "KALKI_FIXTURE_SYNC_DIR": str(tmp_path),
    }
    path = "/api/v1/chaos/execute"
    payload = {"session_id": "parallel-session", "idempotency_key": "parallel-fixture",
               "intent_query": "One synthetic operation", "intent_confidence": 1,
               "target_sandbox": "chaos-harness"}

    def call(origin, path, body=None):
        # Separate client/opener for each concurrent HTTP request.
        opener = build_opener(ProxyHandler({}))
        request = Request(origin + path, data=json.dumps(body).encode() if body is not None else None,
                          headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            response = opener.open(request, timeout=12)
        except HTTPError as exc:
            response = exc
        with response:
            return response.code, response.headers.get("X-KALKI-Run-ID"), json.load(response)

    with server(tmp_path, env, "hold") as (p1, winner), server(tmp_path, env, "peer") as (p2, peer):
        assert p1.pid != p2.pid
        with ThreadPoolExecutor(max_workers=10) as pool:
            first = pool.submit(call, winner, path, payload)
            trace = tmp_path / "hold.commit-attempts"
            try:
                deadline = time.monotonic() + 4
                while not trace.exists() or not trace.read_text().strip():
                    assert not first.done(), "The first request returned before the overlap test."
                    assert time.monotonic() < deadline, "The first request never reached the commit barrier."
                    time.sleep(0.02)
                rid = trace.read_text().strip()
                dupe = [pool.submit(call, peer, path, payload) for _ in range(8)]
                bad = pool.submit(call, peer, path, {**payload, "intent_query": "Different synthetic operation"})
                results = [job.result(timeout=5) for job in dupe]
                assert all(code == 409 and reported == rid and "lease" in resp["detail"]
                           for code, reported, resp in results)
                conflict, leaked_id, response = bad.result(timeout=5)
                assert conflict == 409 and leaked_id is None and "different request" in response["detail"]
                status, _, interim = call(peer, f"/api/v1/runs/{rid}")
                assert status == 200 and interim["execution"] == "lease_open"
                assert [e["kind"] for e in interim["events"]] == ["claimed", "gate_evaluated", "worker_started", "worker_returned"]
                assert not (tmp_path / "peer.commit-attempts").exists()
            finally:
                (tmp_path / "release").touch()
            finished = first.result(timeout=5)
            assert finished[0:2] == (200, rid)
            replay = [pool.submit(call, origin, path, payload) for origin in (winner, peer) * 4]
            assert all(job.result(timeout=5) == finished for job in replay)
        status, _, saved = call(peer, f"/api/v1/runs/{rid}")
        assert status == 200 and saved["execution"] == "result_saved"
        assert saved["delivery"] == "unknown"
        assert [e["kind"] for e in saved["events"]] == ["claimed", "gate_evaluated", "worker_started", "worker_returned", "result_saved"]
        assert trace.read_text().splitlines() == [rid]
        assert not (tmp_path / "peer.commit-attempts").exists()


def test_operator_stop_beats_inflight_commit_across_processes(tmp_path):
    token = uuid4().hex + uuid4().hex
    env = {"PATH": os.defpath, "SANDBOX_BEARER_TOKEN": token,
           "KALKI_MEMORY_DB": str(tmp_path / "stop-fixture.db"),
           "KALKI_PAID_ENABLED": "0", "KALKI_OBSERVABILITY": "off",
           "KALKI_FIXTURE_SYNC_DIR": str(tmp_path)}
    path = "/api/v1/chaos/execute"
    payload = {"session_id": "stop-fixture", "idempotency_key": "parallel-fixture",
               "intent_query": "One synthetic operation", "intent_confidence": 1,
               "target_sandbox": "chaos-harness"}

    def call(origin, path, body=None, auth=True):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = f"Bearer {token}"
        req = Request(origin + path, data=json.dumps(body).encode() if body is not None else None, headers=headers)
        try:
            response = build_opener(ProxyHandler({})).open(req, timeout=12)
        except HTTPError as exc:
            response = exc
        with response:
            return response.code, response.headers.get("X-KALKI-Run-ID"), json.load(response)

    with server(tmp_path, env, "hold") as (_, worker), server(tmp_path, env, "peer") as (_, operator):
        with ThreadPoolExecutor(1) as pool:
            work = pool.submit(call, worker, path, payload)
            trace = tmp_path / "hold.commit-attempts"
            try:
                deadline = time.monotonic() + 4
                while not trace.exists() or not trace.read_text().strip():
                    assert not work.done() and time.monotonic() < deadline
                    time.sleep(.02)
                rid = trace.read_text().strip()
                resource = f"/api/v1/runs/{rid}"
                assert call(operator, resource)[2]["execution"] == "lease_open"
                assert call(operator, resource + "/stop", {}, auth=False)[0] in (401, 403)
                reply = call(operator, resource + "/stop", {})
                expected = reply[2]
                assert reply[0] == 200 and expected["execution"] == "stop_recorded"
                assert expected["delivery"] == "unknown"
                assert [e["kind"] for e in expected["events"]] == [
                    "claimed", "gate_evaluated", "worker_started", "worker_returned", "stop_recorded"]
                assert call(operator, resource + "/stop", {}) == reply
            finally:
                (tmp_path / "release").touch()
            assert work.result(timeout=7)[:2] == (409, rid)
        assert call(operator, path, payload)[:2] == (409, rid)
        assert not (tmp_path / "peer.commit-attempts").exists()
        finished = call(operator, path, {**payload, "idempotency_key": "save-wins"})
        assert finished[0] == 200
        saved = call(operator, f"/api/v1/runs/{finished[1]}/stop", {})[2]
        assert saved["execution"] == "result_saved"
        assert [e["kind"] for e in saved["events"]][-1] == "result_saved"

    with server(tmp_path, env, "restart") as (_, origin):
        assert call(origin, resource)[2] == expected
        assert call(origin, path, payload)[:2] == (409, rid)
        assert call(origin, "/api/v1/runs/00000000-0000-0000-0000-000000000000/stop", {})[0] == 404


def test_lost_stop_reply_recovers_by_reading_same_run_after_restart(tmp_path):
    token = uuid4().hex + uuid4().hex
    env = {"PATH": os.defpath, "SANDBOX_BEARER_TOKEN": token,
           "KALKI_MEMORY_DB": str(tmp_path / "lost-stop.db"),
           "KALKI_PAID_ENABLED": "0", "KALKI_OBSERVABILITY": "off",
           "KALKI_FIXTURE_SYNC_DIR": str(tmp_path)}
    execute = "/api/v1/chaos/execute"
    payload = {"session_id": "lost-stop", "idempotency_key": "parallel-fixture",
               "intent_query": "One synthetic operation", "intent_confidence": 1,
               "target_sandbox": "chaos-harness"}
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def call(origin, path, body=None):
        req = Request(origin + path, data=json.dumps(body).encode() if body is not None else None,
                      headers=headers)
        try:
            response = build_opener(ProxyHandler({})).open(req, timeout=12)
        except HTTPError as exc:
            response = exc
        with response:
            return response.code, response.headers.get("X-KALKI-Run-ID"), json.load(response)

    with server(tmp_path, env, "hold") as (_, worker):
        with server(tmp_path, env, "drop-stop-ack") as (stopping, origin):
            with ThreadPoolExecutor(1) as pool:
                work = pool.submit(call, worker, execute, payload)
                trace = tmp_path / "hold.commit-attempts"
                try:
                    deadline = time.monotonic() + 4
                    while not trace.exists() or not trace.read_text().strip():
                        assert not work.done() and time.monotonic() < deadline
                        time.sleep(.02)
                    rid = trace.read_text().strip()
                    path = f"/api/v1/runs/{rid}"
                    assert call(origin, path)[2]["execution"] == "lease_open"
                    conn = http.client.HTTPConnection("127.0.0.1", int(origin.rsplit(":", 1)[1]), timeout=5)
                    try:
                        conn.request("POST", path + "/stop", body="{}", headers=headers)
                        with pytest.raises(http.client.RemoteDisconnected):
                            conn.getresponse()
                    finally:
                        conn.close()
                    assert stopping.wait(timeout=5) == 72
                finally:
                    (tmp_path / "release").touch()
                assert work.result(timeout=7)[:2] == (409, rid)

    with server(tmp_path, env, "peer") as (_, reopened):
        code, _, receipt = call(reopened, path)  # GET before any repeat Stop or execute
        assert code == 200 and receipt["run_id"] == rid
        assert receipt["execution"] == "stop_recorded" and receipt["delivery"] == "unknown"
        assert receipt["lease_until"] == 0
        assert [event["kind"] for event in receipt["events"]] == [
            "claimed", "gate_evaluated", "worker_started", "worker_returned", "stop_recorded"]
        assert call(reopened, path + "/stop", {})[2] == receipt
        assert call(reopened, execute, payload)[:2] == (409, rid)
        assert not (tmp_path / "peer.commit-attempts").exists()
        assert call(reopened, path)[2] == receipt
        assert trace.read_text().splitlines() == [rid]


def test_late_stop_preserves_saved_result_when_execute_reply_was_lost(tmp_path):
    token = uuid4().hex + uuid4().hex
    env = {"PATH": os.defpath, "SANDBOX_BEARER_TOKEN": token,
           "KALKI_MEMORY_DB": str(tmp_path / "late-stop.db"),
           "KALKI_PAID_ENABLED": "0", "KALKI_OBSERVABILITY": "off",
           "KALKI_FIXTURE_SYNC_DIR": str(tmp_path)}
    execute = "/api/v1/chaos/execute"
    payload = {"session_id": "late-stop", "idempotency_key": "drop-result-ack",
               "intent_query": "One synthetic operation", "intent_confidence": 1,
               "target_sandbox": "chaos-harness"}

    def call(origin, path, body=None):
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        req = Request(origin + path, data=json.dumps(body).encode() if body is not None else None,
                      headers=headers)
        try:
            response = build_opener(ProxyHandler({})).open(req, timeout=12)
        except HTTPError as exc:
            response = exc
        with response:
            return response.code, response.headers.get("X-KALKI-Run-ID"), json.load(response)

    with server(tmp_path, env, "drop-result-ack") as (worker, origin):
        with pytest.raises((http.client.RemoteDisconnected, ConnectionResetError)):
            call(origin, execute, payload)
        assert worker.wait(timeout=5) == 73

    rid = (tmp_path / "saved-run-id").read_text()
    path = f"/api/v1/runs/{rid}"
    with server(tmp_path, env, "recover-saved") as (_, recovered):
        saved = call(recovered, path)
        assert saved[0] == 200 and saved[2]["run_id"] == rid
        assert saved[2]["execution"] == "result_saved" and saved[2]["delivery"] == "unknown"
        assert [e["kind"] for e in saved[2]["events"]] == [
            "claimed", "gate_evaluated", "worker_started", "worker_returned", "result_saved"]
        replay = call(recovered, execute, payload)
        assert replay[:2] == (200, rid)
        with server(tmp_path, env, "late-operator") as (_, operator):
            with ThreadPoolExecutor(3) as pool:
                one = pool.submit(call, operator, path + "/stop", {})
                two = pool.submit(call, recovered, path + "/stop", {})
                result = pool.submit(call, recovered, execute, payload)
                assert [one.result(timeout=8)[2], two.result(timeout=8)[2]] == [saved[2], saved[2]]
                assert one.result()[0] == two.result()[0] == 200
                assert result.result(timeout=8) == replay
            assert call(operator, path) == saved
            changed = {**payload, "intent_query": "Changed payload"}
            assert call(operator, execute, changed)[:2] == (409, None)
            assert call(operator, path) == saved


def test_pre_stop_rollback_keeps_saved_result_and_terminal_fences(tmp_path):
    """Run against the real pinned pre-Stop server, never a simulated old schema."""
    legacy_dir = os.environ.get("KALKI_PRE_STOP_CHECKOUT")
    if not legacy_dir:
        pytest.skip("See the rollback rehearsal in docs/KALKI_CHAOS_RUN_STATUS.md.")
    legacy_root = Path(legacy_dir).resolve()
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=legacy_root, text=True).strip() == (
        "490869a71c0282ca68b0cb0198ec8c4c181ec68a"
    )
    assert not subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=all"], cwd=legacy_root, text=True
    ).strip(), "Use a clean checkout of the pinned rollback revision."

    token = uuid4().hex + uuid4().hex
    db_path = tmp_path / "rollback.db"
    env = {"PATH": os.defpath, "SANDBOX_BEARER_TOKEN": token, "KALKI_MEMORY_DB": str(db_path),
           "KALKI_PAID_ENABLED": "0", "KALKI_OBSERVABILITY": "off"}
    execute = "/api/v1/chaos/execute"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def call(origin, path, body=None):
        request = Request(origin + path, data=json.dumps(body).encode() if body is not None else None,
                          headers=headers)
        try:
            response = build_opener(ProxyHandler({})).open(request, timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            return response.code, response.headers.get("X-KALKI-Run-ID"), json.load(response)

    def rows():
        with sqlite3.connect(db_path) as db:
            return [
                db.execute("SELECT * FROM idempotency_records ORDER BY operation,idempotency_key").fetchall(),
                db.execute("SELECT * FROM chaos_runs ORDER BY run_id").fetchall(),
                db.execute("SELECT * FROM chaos_run_events ORDER BY seq").fetchall(),
            ]

    # Construct both terminal orders deterministically just before the result would
    # commit, using the real ledger transactions. This does not exercise the timer.
    seed = START.replace('uvicorn.run(', '''
real_complete = run_ledger.RunLedger.complete
def seed_terminal(self, key, run_id, result):
    if key == "rollback-stopped":
        self.stop(run_id)
    if key == "rollback-deadline":
        assert self.record_deadline(key, run_id)
    return real_complete(self, key, run_id, result)
run_ledger.RunLedger.complete = seed_terminal
uvicorn.run(''', 1)

    payloads = {
        name: {"session_id": f"rollback-{name}", "idempotency_key": f"rollback-{name}",
               "intent_query": "Synthetic rollback fixture", "intent_confidence": 1,
               "target_sandbox": "chaos-harness"}
        for name in ("saved", "stopped", "deadline")
    }

    with server(tmp_path, env, "seed-terminal", start=seed) as (_, origin):
        replies = {name: call(origin, execute, payload) for name, payload in payloads.items()}
        assert [r[0] for r in replies.values()] == [200, 409, 409]
        ids = {name: r[1] for name, r in replies.items()}
        assert all(ids.values()) and len(set(ids.values())) == 3
        paths = {name: f"/api/v1/runs/{rid}" for name, rid in ids.items()}
        receipts = {name: call(origin, path)[2] for name, path in paths.items()}
        assert [r["execution"] for r in receipts.values()] == [
            "result_saved", "stop_recorded", "needs_reconciliation"]
        assert [r["events"][-1]["kind"] for r in receipts.values()] == [
            "result_saved", "stop_recorded", "execution_deadline_reached"]
        assert receipts["stopped"]["lease_until"] == 0
        assert all(r["delivery"] == "unknown" for r in receipts.values())

    before = rows()
    with server(tmp_path, env, "pre-stop", root=legacy_root) as (_, origin):
        for name, path in paths.items():
            expected = dict(receipts[name])
            expected.pop("lane", None)
            expected.pop("deadline_at", None)
            if name == "stopped":
                expected["execution"] = "needs_reconciliation"
            status, _, receipt = call(origin, path)
            assert status == 200 and receipt == expected
            retry = call(origin, execute, payloads[name])
            if name == "saved":
                assert retry == replies[name]
            else:
                assert retry[:2] == (409, ids[name])
                assert "needs reconciliation" in retry[2]["detail"]
        assert call(origin, paths["stopped"] + "/stop", {})[0] == 404
    assert rows() == before

    with server(tmp_path, env, "restore-current") as (_, origin):
        for name, path in paths.items():
            assert call(origin, path)[2] == receipts[name]
            assert call(origin, path + "/stop", {})[2] == receipts[name]
        assert call(origin, execute, payloads["saved"]) == replies["saved"]
    assert rows() == before

def test_known_run_receipt_requires_its_sandbox_token_and_ledger(tmp_path):
    """Different configured single-operator sandboxes; not a multi-tenant ACL."""
    token_a, token_b = (uuid4().hex + uuid4().hex for _ in range(2))

    def config(name, token):
        return {
            "PATH": os.defpath, "SANDBOX_BEARER_TOKEN": token,
            "KALKI_MEMORY_DB": str(tmp_path / f"{name}.db"),
            "KALKI_PAID_ENABLED": "0", "KALKI_OBSERVABILITY": "off",
        }

    opener = build_opener(ProxyHandler({}))

    def call(origin, path, token=None, body=None):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        req = Request(origin + path, data=json.dumps(body).encode() if body is not None else None,
                      headers=headers)
        try:
            response = opener.open(req, timeout=5)
        except HTTPError as exc:
            response = exc
        with response:
            return (response.code, response.headers.get("X-KALKI-Run-ID"),
                    response.headers.get("Cache-Control"), json.load(response))

    with server(tmp_path, config("first", token_a), "first") as (_, first):
        with server(tmp_path, config("second", token_b), "second") as (_, second):
            status, rid, _, _ = call(first, "/api/v1/chaos/execute", token_a, {
                "session_id": "receipt-boundary", "idempotency_key": "receipt-boundary",
                "intent_query": "Synthetic receipt boundary fixture", "intent_confidence": 1,
                "target_sandbox": "chaos-harness",
            })
            assert status == 200 and rid
            known, unknown = (f"/api/v1/runs/{key}" for key in (rid, uuid4()))
            initial = call(first, known, token_a)
            assert initial[:3] == (200, None, "no-store")
            assert initial[3]["execution"] == "result_saved"

            routes = (("", None), ("/delivery-answer", None), ("/stop", {}))
            for suffix, body in routes:
                absent = call(first, unknown + suffix, token_a, body)
                assert absent == (404, None, "no-store", {"detail": "Run not found."})
                assert call(second, known + suffix, token_b, body) == absent
                assert call(second, unknown + suffix, token_b, body) == absent
                for wrong_token in (None, token_b):
                    denied = call(first, known + suffix, wrong_token, body)
                    assert denied[0] in (401, 403) and denied[1] is None
                    assert set(denied[3]) == {"detail"}
                    assert rid not in json.dumps(denied[3])
                    assert denied == call(first, unknown + suffix, wrong_token, body)
            assert call(first, "/api/v1/runs", token_a)[0] == 404
            assert call(second, "/api/v1/runs", token_b)[0] == 404
            assert call(first, known, token_a) == initial
            assert call(first, known + "/delivery-answer", token_a)[3]["delivery"] == "unknown"


def test_lost_deadline_response_preserves_fence_across_restart(tmp_path):
    token = uuid4().hex + uuid4().hex
    env = {
        "PATH": os.defpath, "SANDBOX_BEARER_TOKEN": token,
        "KALKI_MEMORY_DB": str(tmp_path / "isolated.db"),
        "KALKI_PAID_ENABLED": "0", "KALKI_OBSERVABILITY": "off",
    }
    start = START.replace('uvicorn.run(', r"""
if sys.argv[1] == "drop-deadline-ack":
    import asyncio
    from backend import main
    main.SYNTHETIC_DEADLINE_SECONDS = 0.25
    async def wait_for_deadline(worker):
        await worker()
        await asyncio.Event().wait()
    main.execute_with_chaos_harness = wait_for_deadline
    real_deadline = run_ledger.RunLedger.record_deadline
    def record_deadline(self, key, run_id):
        committed = real_deadline(self, key, run_id)
        if key == "deadline-restart" and committed:
            os._exit(74)
        return committed
    run_ledger.RunLedger.record_deadline = record_deadline
uvicorn.run(""")
    path = "/api/v1/chaos/execute"
    body = {"session_id": "deadline-restart", "idempotency_key": "deadline-restart",
            "intent_query": "Synthetic deadline recovery", "intent_confidence": 1,
            "target_sandbox": "chaos-harness"}
    opener = build_opener(ProxyHandler({}))

    def call(origin, resource, data=None):
        request = Request(origin + resource, data=json.dumps(data).encode() if data is not None else None,
                          headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            response = opener.open(request, timeout=5)
        except HTTPError as exc:
            response = exc
        with response:
            return response.code, response.headers.get("X-KALKI-Run-ID"), json.load(response)

    with server(tmp_path, env, "drop-deadline-ack", start=start) as (crashed, origin):
        with pytest.raises((http.client.RemoteDisconnected, ConnectionResetError)):
            call(origin, path, body)
        assert crashed.wait(timeout=5) == 74

    with sqlite3.connect(env["KALKI_MEMORY_DB"]) as db:
        ((original_id,),) = db.execute(
            "SELECT run_id FROM chaos_runs WHERE request_key=?", (body["idempotency_key"],)
        ).fetchall()
    expected_events = ["claimed", "gate_evaluated", "worker_started", "worker_returned",
                       "execution_deadline_reached"]
    with server(tmp_path, env, "after-deadline-ack-loss") as (recovered, origin):
        assert recovered.pid != crashed.pid
        resource = f"/api/v1/runs/{original_id}"
        code, _, receipt = call(origin, resource)
        assert code == 200 and receipt["run_id"] == original_id
        assert receipt["execution"] == "needs_reconciliation"
        assert receipt["delivery"] == "unknown"
        assert [event["kind"] for event in receipt["events"]] == expected_events
        for _ in range(2):
            status, replay_id, failure = call(origin, path, body)
            assert (status, replay_id) == (409, original_id)
            assert "needs reconciliation" in failure["detail"]
        assert call(origin, resource + "/stop", {})[2] == receipt
        assert call(origin, resource)[2] == receipt
