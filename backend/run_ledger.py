"""Durable status for the synthetic Chaos execution path, not external tools."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable
from uuid import uuid4

OP = "chaos_execute"
LEASE_SECONDS = 30


class RunLane(str, Enum):
    INTERACTIVE = "interactive"
    ASYNC = "async"


class WorkerEvent(str, Enum):
    STARTED = "worker_started"
    RETURNED = "worker_returned"


@dataclass(frozen=True)
class Claim:
    status: str
    run_id: str | None = None
    result: dict[str, Any] | None = None
    just_expired: bool = False


def _normalize_lane(lane: RunLane | str) -> str:
    if isinstance(lane, RunLane):
        return lane.value
    if isinstance(lane, str) and lane in {RunLane.INTERACTIVE.value, RunLane.ASYNC.value}:
        return lane
    raise ValueError("lane must be 'interactive' or 'async'.")


class RunLedger:
    """Reuse the pre-existing replay record and commit its run evidence atomically.

    Keep ``chaos_runs`` at its original 3 columns so pre-Spec-R4 and pre-Stop
    rollback binaries executing positional ``INSERT INTO chaos_runs VALUES (?,?,?)``
    remain write-compatible. Spec-R4 options live in ``chaos_run_options``.
    """

    def __init__(self, path: str, clock: Callable[[], float] = time.time) -> None:
        self.path, self.clock = path, clock
        with closing(self._connect()) as db, db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS chaos_runs (
                run_id TEXT PRIMARY KEY, request_key TEXT NOT NULL UNIQUE,
                lease_until REAL NOT NULL
              );
              CREATE TABLE IF NOT EXISTS chaos_run_options (
                run_id TEXT PRIMARY KEY REFERENCES chaos_runs(run_id),
                deadline_at REAL,
                lane TEXT NOT NULL DEFAULT 'interactive' CHECK (lane IN ('interactive', 'async'))
              );
              CREATE TABLE IF NOT EXISTS chaos_run_events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL REFERENCES chaos_runs(run_id),
                kind TEXT NOT NULL, at REAL NOT NULL,
                UNIQUE(run_id,kind)
              );
            """)
            db.execute("""
              CREATE TRIGGER IF NOT EXISTS chaos_run_options_immutable
              BEFORE UPDATE OF deadline_at, lane ON chaos_run_options
              BEGIN
                SELECT RAISE(ABORT, 'deadline_at and lane are immutable');
              END
            """)
            # If a DB was previously widened to 5 columns by the initial Spec-R4 build,
            # preserve its metadata in the sidecar table without dropping data.
            cols = {row["name"] for row in db.execute("PRAGMA table_info(chaos_runs)")}
            if "deadline_at" in cols or "lane" in cols:
                deadline_expr = "deadline_at" if "deadline_at" in cols else "NULL"
                lane_expr = "COALESCE(lane, 'interactive')" if "lane" in cols else "'interactive'"
                db.execute(
                    f"INSERT OR IGNORE INTO chaos_run_options (run_id, deadline_at, lane) "
                    f"SELECT run_id, {deadline_expr}, {lane_expr} FROM chaos_runs"
                )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=2)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def claim(
        self,
        key: str,
        fingerprint: str,
        *,
        lane: RunLane | str = RunLane.INTERACTIVE,
        deadline_at: float | None = None,
    ) -> Claim:
        normalized_lane = _normalize_lane(lane)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            existing = db.execute("""
              SELECT i.request_hash,i.status,i.response_json,r.run_id,r.lease_until,
                     o.deadline_at,
                     EXISTS (SELECT 1 FROM chaos_run_events e WHERE e.run_id=r.run_id
                             AND e.kind='execution_deadline_reached') AS deadline_reached,
                     EXISTS (SELECT 1 FROM chaos_run_events e WHERE e.run_id=r.run_id
                             AND e.kind='stop_recorded') AS stop_recorded,
                     EXISTS (SELECT 1 FROM chaos_run_events e WHERE e.run_id=r.run_id
                             AND e.kind='expired_before_start') AS expired_before_start
              FROM idempotency_records i
              LEFT JOIN chaos_runs r ON r.request_key=i.idempotency_key
              LEFT JOIN chaos_run_options o ON o.run_id=r.run_id
              WHERE i.operation=? AND i.idempotency_key=?
            """, (OP, key)).fetchone()
            if existing is not None:
                if existing["request_hash"] != fingerprint:
                    return Claim("conflict")
                rid = existing["run_id"]
                if existing["status"] == "completed":
                    return Claim("replay", rid, json.loads(existing["response_json"]))
                if existing["expired_before_start"]:
                    return Claim("expired_before_start", rid)
                if existing["stop_recorded"]:
                    return Claim("stop_recorded", rid)
                if rid is None or existing["deadline_reached"] or existing["lease_until"] <= now:
                    return Claim("needs_reconciliation", rid)
                if existing["deadline_at"] is not None and existing["deadline_at"] <= now:
                    return Claim("needs_reconciliation", rid)
                return Claim("lease_open", rid)
            rid = str(uuid4())
            effective_deadline = now + LEASE_SECONDS if deadline_at is None else float(deadline_at)
            expired_now = effective_deadline <= now
            lease_until = 0.0 if expired_now else now + LEASE_SECONDS
            db.execute(
                "INSERT INTO idempotency_records "
                "(operation,idempotency_key,request_hash,response_json,status,created_at) "
                "VALUES (?,?,?,?,?,?)",
                (OP, key, fingerprint, "{}", "processing", now),
            )
            db.execute("INSERT INTO chaos_runs (run_id,request_key,lease_until) VALUES (?,?,?)", (rid, key, lease_until))
            db.execute(
                "INSERT INTO chaos_run_options (run_id,deadline_at,lane) VALUES (?,?,?)",
                (rid, effective_deadline, normalized_lane),
            )
            db.execute("INSERT INTO chaos_run_events (run_id,kind,at) VALUES (?,?,?)", (rid, "claimed", now))
            if expired_now:
                db.execute(
                    "INSERT INTO chaos_run_events (run_id,kind,at) VALUES (?,?,?)",
                    (rid, "expired_before_start", now),
                )
                return Claim("expired_before_start", rid, just_expired=True)
            return Claim("claimed", rid)

    def expire_before_start(self, key: str, run_id: str) -> bool:
        """Short-circuit a claimed run whose deadline_at passed before execution started."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            inserted = db.execute("""
              INSERT INTO chaos_run_events (run_id,kind,at)
              SELECT r.run_id,'expired_before_start',? FROM chaos_runs r
              JOIN idempotency_records i ON i.idempotency_key=r.request_key AND i.operation=?
              LEFT JOIN chaos_run_options o ON o.run_id=r.run_id
              WHERE r.run_id=? AND r.request_key=? AND i.status='processing'
                AND o.deadline_at IS NOT NULL AND o.deadline_at <= ?
                AND NOT EXISTS (SELECT 1 FROM chaos_run_events e WHERE e.run_id=r.run_id
                                AND e.kind IN ('gate_evaluated','worker_started','worker_returned',
                                               'result_saved','execution_deadline_reached',
                                               'stop_recorded','expired_before_start'))
              ON CONFLICT(run_id,kind) DO NOTHING
            """, (now, OP, run_id, key, now)).rowcount
            if inserted != 1:
                return False
            db.execute("UPDATE chaos_runs SET lease_until=0 WHERE run_id=?", (run_id,))
            return True

    def record_gate_evaluated(self, key: str, run_id: str) -> bool:
        return self._record_milestone(key, run_id, "gate_evaluated", "claimed")

    def record_worker_event(self, key: str, run_id: str, phase: WorkerEvent) -> bool:
        """Record an inline synthetic worker milestone, not a result or heartbeat."""
        if not isinstance(phase, WorkerEvent):
            raise TypeError("Expected a WorkerEvent.")
        predecessor = {
            WorkerEvent.STARTED: "gate_evaluated",
            WorkerEvent.RETURNED: WorkerEvent.STARTED.value,
        }[phase]
        return self._record_milestone(key, run_id, phase.value, predecessor)

    def _record_milestone(self, key: str, run_id: str, kind: str, predecessor: str) -> bool:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            inserted = db.execute("""
              INSERT INTO chaos_run_events (run_id,kind,at)
              SELECT r.run_id,?,? FROM chaos_runs r
              JOIN idempotency_records i ON i.idempotency_key=r.request_key AND i.operation=?
              LEFT JOIN chaos_run_options o ON o.run_id=r.run_id
              WHERE r.run_id=? AND r.request_key=? AND r.lease_until>? AND i.status='processing'
                AND (o.deadline_at IS NULL OR o.deadline_at > ?)
                AND EXISTS (SELECT 1 FROM chaos_run_events e WHERE e.run_id=r.run_id AND e.kind=?)
                AND NOT EXISTS (SELECT 1 FROM chaos_run_events e WHERE e.run_id=r.run_id
                                AND e.kind IN ('execution_deadline_reached','stop_recorded','expired_before_start'))
              ON CONFLICT(run_id,kind) DO NOTHING
            """, (kind, now, OP, run_id, key, now, now, predecessor)).rowcount
            return inserted == 1

    def record_deadline(self, key: str, run_id: str) -> bool:
        """Fence completion and record a server deadline together; never extend a lease."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            inserted = db.execute("""
              INSERT INTO chaos_run_events (run_id,kind,at)
              SELECT r.run_id,'execution_deadline_reached',? FROM chaos_runs r
              JOIN idempotency_records i ON i.idempotency_key=r.request_key AND i.operation=?
              WHERE r.run_id=? AND r.request_key=? AND i.status='processing'
                AND EXISTS (SELECT 1 FROM chaos_run_events e WHERE e.run_id=r.run_id AND e.kind='gate_evaluated')
                AND NOT EXISTS (SELECT 1 FROM chaos_run_events e WHERE e.run_id=r.run_id
                                AND e.kind IN ('stop_recorded','expired_before_start'))
              ON CONFLICT(run_id,kind) DO NOTHING
            """, (now, OP, run_id, key)).rowcount
            if inserted != 1:
                return False
            db.execute("UPDATE chaos_runs SET lease_until=MIN(lease_until,?) WHERE run_id=?", (now, run_id))
            return True

    def complete(self, key: str, run_id: str, result: dict[str, Any]) -> bool:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            updated = db.execute("""
              UPDATE idempotency_records SET response_json=?,status='completed'
              WHERE operation=? AND idempotency_key=? AND status='processing'
                AND EXISTS (SELECT 1 FROM chaos_runs r
                            LEFT JOIN chaos_run_options o ON o.run_id=r.run_id
                            WHERE r.run_id=? AND r.request_key=? AND r.lease_until>?
                              AND (o.deadline_at IS NULL OR o.deadline_at > ?)
                              AND NOT EXISTS (SELECT 1 FROM chaos_run_events e WHERE e.run_id=r.run_id
                                              AND e.kind IN ('execution_deadline_reached','stop_recorded','expired_before_start')))
            """, (json.dumps(result), OP, key, run_id, key, now, now)).rowcount
            if updated != 1:
                return False
            db.execute("INSERT INTO chaos_run_events (run_id,kind,at) VALUES (?,?,?)", (run_id, "result_saved", now))
            return True

    def stop(self, run_id: str) -> None:
        """Record an operator fence atomically with lease closure, not process exit."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            inserted = db.execute("""
              INSERT INTO chaos_run_events (run_id,kind,at)
              SELECT r.run_id,'stop_recorded',? FROM chaos_runs r
              JOIN idempotency_records i ON i.idempotency_key=r.request_key AND i.operation=?
              LEFT JOIN chaos_run_options o ON o.run_id=r.run_id
              WHERE r.run_id=? AND r.lease_until>? AND i.status='processing'
                AND (o.deadline_at IS NULL OR o.deadline_at > ?)
                AND NOT EXISTS (SELECT 1 FROM chaos_run_events e WHERE e.run_id=r.run_id
                                AND e.kind IN ('execution_deadline_reached','stop_recorded','expired_before_start'))
              ON CONFLICT(run_id,kind) DO NOTHING
            """, (now, OP, run_id, now, now)).rowcount
            if inserted:
                db.execute("UPDATE chaos_runs SET lease_until=0 WHERE run_id=?", (run_id,))

    def status(self, run_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN")
            row = db.execute("""
              SELECT r.lease_until,o.deadline_at,COALESCE(o.lane,'interactive') AS lane,i.status,
                     EXISTS (SELECT 1 FROM chaos_run_events e WHERE e.run_id=r.run_id
                             AND e.kind='execution_deadline_reached') AS deadline_reached,
                     EXISTS (SELECT 1 FROM chaos_run_events e WHERE e.run_id=r.run_id
                             AND e.kind='stop_recorded') AS stop_recorded,
                     EXISTS (SELECT 1 FROM chaos_run_events e WHERE e.run_id=r.run_id
                             AND e.kind='expired_before_start') AS expired_before_start
              FROM chaos_runs r
              JOIN idempotency_records i ON i.idempotency_key=r.request_key AND i.operation=?
              LEFT JOIN chaos_run_options o ON o.run_id=r.run_id
              WHERE r.run_id=?
            """, (OP, run_id)).fetchone()
            if row is None:
                return None
            now = self.clock()
            open_window = (
                not row["deadline_reached"]
                and row["lease_until"] > now
                and (row["deadline_at"] is None or row["deadline_at"] > now)
            )
            execution = "result_saved" if row["status"] == "completed" else (
                "lease_open" if open_window else "needs_reconciliation"
            )
            if row["stop_recorded"] and row["status"] != "completed":
                execution = "stop_recorded"
            if row["expired_before_start"] and row["status"] != "completed":
                execution = "expired_before_start"
            events = db.execute("SELECT seq,kind,at FROM chaos_run_events WHERE run_id=? ORDER BY seq", (run_id,))
            return {"run_id": run_id, "execution": execution, "delivery": "unknown",
                    "lease_until": row["lease_until"], "deadline_at": row["deadline_at"],
                    "lane": row["lane"], "events": [dict(e) for e in events],
                    "mode": "synthetic"}
