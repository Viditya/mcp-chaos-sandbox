"""Synthetic data only; no real provider or tool calls."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from memory_os import SQLiteMemory
from run_ledger import RunLedger


class TestRunLedger(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = str(Path(self.directory.name) / "run.db")
        SQLiteMemory(self.path)
        self.now = 100.0
        self.ledger = RunLedger(self.path, lambda: self.now)

    def test_concurrent_claim_once_and_replay(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            claims = list(pool.map(lambda _: self.ledger.claim("key", "hash"), range(12)))
        self.assertEqual(sum(c.status == "claimed" for c in claims), 1)
        self.assertEqual({c.status for c in claims}, {"lease_open", "claimed"})
        self.assertEqual(len({c.run_id for c in claims}), 1)
        rid = claims[0].run_id
        self.assertEqual(self.ledger.claim("key", "changed").status, "conflict")
        self.assertTrue(self.ledger.complete("key", rid, {"secret": "not in status"}))
        reopened = RunLedger(self.path, lambda: self.now)
        self.assertEqual(reopened.claim("key", "hash").result, {"secret": "not in status"})
        result = reopened.status(rid)
        self.assertEqual(result["execution"], "result_saved")
        self.assertEqual(result["delivery"], "unknown")
        self.assertEqual([e["kind"] for e in result["events"]], ["claimed", "result_saved"])
        self.assertNotIn("secret", str(result))
        self.assertFalse(reopened.complete("key", rid, {}))

    def test_gate_evidence_is_bound_once_to_an_active_claim(self):
        a = self.ledger.claim("a", "hash")
        b = self.ledger.claim("b", "hash")
        self.assertFalse(self.ledger.record_gate_evaluated("b", a.run_id))
        self.now = 105
        self.assertTrue(self.ledger.record_gate_evaluated("a", a.run_id))
        self.assertFalse(self.ledger.record_gate_evaluated("a", a.run_id))
        self.now = 130
        self.assertFalse(self.ledger.record_gate_evaluated("b", b.run_id))
        first = self.ledger.status(a.run_id)
        self.assertEqual(first["execution"], "needs_reconciliation")
        self.assertEqual(first["delivery"], "unknown")
        self.assertEqual(first["lease_until"], 130)
        self.assertEqual([(e["kind"], e["at"]) for e in first["events"]],
                         [("claimed", 100), ("gate_evaluated", 105)])
        self.assertEqual([e["kind"] for e in self.ledger.status(b.run_id)["events"]], ["claimed"])

    def test_interrupted_process_is_not_replayed(self):
        subprocess.run([sys.executable, "-c",
                        "from run_ledger import RunLedger; import os,sys;"
                        "RunLedger(sys.argv[1],lambda:100).claim('key','hash');os._exit(9)",
                        self.path], cwd=Path(__file__).parent, check=False)
        rid = self.ledger.claim("key", "hash").run_id
        self.assertEqual(self.ledger.status(rid)["execution"], "lease_open")
        self.now = 131
        self.assertEqual(self.ledger.claim("key", "hash").status, "needs_reconciliation")
        self.assertEqual(self.ledger.status(rid)["execution"], "needs_reconciliation")
        self.assertFalse(self.ledger.complete("key", rid, {"late":True}))

    def test_atomic_completion_rolls_back_if_event_insert_fails(self):
        rid = self.ledger.claim("key", "hash").run_id
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TRIGGER test_reject_event BEFORE INSERT ON chaos_run_events
                       WHEN NEW.kind = 'result_saved' BEGIN SELECT RAISE(ABORT, 'test'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.ledger.complete("key", rid, {"ok":True})
        self.assertEqual(self.ledger.claim("key", "hash").status, "lease_open")
        self.assertEqual(len(self.ledger.status(rid)["events"]), 1)

    def test_legacy_replay_and_legacy_inflight(self):
        memory = SQLiteMemory(self.path)
        memory.claim_idempotency(operation="chaos_execute", idempotency_key="a", request_hash="hash")
        memory.claim_idempotency(operation="chaos_execute", idempotency_key="b", request_hash="hash")
        memory.complete_idempotency(operation="chaos_execute", idempotency_key="b", response={"old":True})
        self.assertEqual(self.ledger.claim("a", "hash").status, "needs_reconciliation")
        self.assertEqual(self.ledger.claim("b", "hash").result, {"old":True})
        self.assertIsNone(self.ledger.status("never-created"))

    def test_no_cross_run_completion(self):
        a = self.ledger.claim("a", "hash")
        b = self.ledger.claim("b", "hash")
        self.assertFalse(self.ledger.complete("b", a.run_id, {"wrong":True}))
        self.assertEqual(self.ledger.status(b.run_id)["execution"], "lease_open")

    def test_worker_evidence_is_typed_ordered_and_lease_bound(self):
        from run_ledger import WorkerEvent

        a = self.ledger.claim("a", "hash")
        b = self.ledger.claim("b", "hash")
        start, returned = WorkerEvent.STARTED, WorkerEvent.RETURNED
        with self.assertRaises(TypeError):
            self.ledger.record_worker_event("a", a.run_id, "worker_started")
        self.assertFalse(self.ledger.record_worker_event("a", a.run_id, start))
        self.assertTrue(self.ledger.record_gate_evaluated("a", a.run_id))
        self.assertFalse(self.ledger.record_worker_event("a", a.run_id, returned))
        self.assertFalse(self.ledger.record_worker_event("b", a.run_id, start))
        self.assertTrue(self.ledger.record_worker_event("a", a.run_id, start))
        self.assertFalse(self.ledger.record_worker_event("a", a.run_id, start))
        self.now = 130
        self.assertFalse(self.ledger.record_worker_event("a", a.run_id, returned))
        evidence = self.ledger.status(a.run_id)
        self.assertEqual(evidence["execution"], "needs_reconciliation")
        self.assertEqual(evidence["delivery"], "unknown")
        self.assertEqual([e["kind"] for e in evidence["events"]],
                         ["claimed", "gate_evaluated", "worker_started"])
        self.assertEqual([e["kind"] for e in self.ledger.status(b.run_id)["events"]], ["claimed"])

    def test_deadline_fences_only_its_run_even_after_clock_moves_backward(self):
        from run_ledger import WorkerEvent

        claimed = self.ledger.claim("timed", "hash")
        peer = self.ledger.claim("peer", "hash")
        rid = claimed.run_id
        self.assertFalse(self.ledger.record_deadline("timed", rid))
        self.assertTrue(self.ledger.record_gate_evaluated("timed", rid))
        self.assertTrue(self.ledger.record_worker_event("timed", rid, WorkerEvent.STARTED))
        self.assertFalse(self.ledger.record_deadline("peer", rid))
        self.now = 105
        self.assertTrue(self.ledger.record_deadline("timed", rid))
        self.now = 101
        reopened = RunLedger(self.path, lambda: self.now)
        self.assertFalse(reopened.record_deadline("timed", rid))
        self.assertFalse(reopened.record_worker_event("timed", rid, WorkerEvent.RETURNED))
        self.assertFalse(reopened.complete("timed", rid, {}))
        self.assertEqual(reopened.claim("timed", "hash").status, "needs_reconciliation")
        self.assertEqual(reopened.claim("timed", "changed").status, "conflict")
        status = reopened.status(rid)
        self.assertEqual(status["execution"], "needs_reconciliation")
        self.assertEqual(status["lease_until"], 105)
        self.assertEqual([e["kind"] for e in status["events"]].count("execution_deadline_reached"), 1)
        self.assertEqual(reopened.status(peer.run_id)["execution"], "lease_open")
        self.assertTrue(reopened.complete("peer", peer.run_id, {}))
        self.assertFalse(reopened.record_deadline("peer", peer.run_id))

    def _assert_terminal_order(self, first, *, race=False):
        from threading import Barrier
        from run_ledger import WorkerEvent

        key = "terminal-order"
        rid = self.ledger.claim(key, "hash").run_id
        self.assertTrue(self.ledger.record_gate_evaluated(key, rid))
        self.assertTrue(self.ledger.record_worker_event(key, rid, WorkerEvent.STARTED))
        self.now = 105
        peer = RunLedger(self.path, lambda: self.now)
        if race:
            ready = Barrier(2, timeout=5)

            def apply(operation):
                ready.wait()
                return operation()

            with ThreadPoolExecutor(max_workers=2) as workers:
                stop = workers.submit(apply, lambda: self.ledger.stop(rid))
                timed = workers.submit(apply, lambda: peer.record_deadline(key, rid))
                stop.result(timeout=8)
                deadline_won = timed.result(timeout=8)
        elif first == "stop":
            self.ledger.stop(rid)
            deadline_won = peer.record_deadline(key, rid)
            self.assertFalse(deadline_won)
        else:
            deadline_won = peer.record_deadline(key, rid)
            self.assertTrue(deadline_won)
            self.ledger.stop(rid)

        run_state = "needs_reconciliation" if deadline_won else "stop_recorded"
        terminal = "execution_deadline_reached" if deadline_won else "stop_recorded"
        reopened = RunLedger(self.path, lambda: self.now)
        before = reopened.status(rid)
        self.assertEqual(before["execution"], run_state)
        self.assertEqual(before["delivery"], "unknown")
        self.assertEqual(before["lease_until"], 105 if deadline_won else 0)
        self.assertEqual([e["kind"] for e in before["events"]],
                         ["claimed", "gate_evaluated", "worker_started", terminal])
        self.assertEqual(reopened.claim(key, "hash").status, run_state)
        self.assertFalse(reopened.record_deadline(key, rid))
        reopened.stop(rid)
        self.assertFalse(reopened.record_worker_event(key, rid, WorkerEvent.RETURNED))
        self.assertFalse(reopened.complete(key, rid, {"late": True}))
        self.assertEqual(reopened.status(rid), before)

    def test_stop_then_deadline_keeps_only_stop_after_reopen(self):
        self._assert_terminal_order("stop")

    def test_deadline_then_stop_never_acknowledges_stop_after_reopen(self):
        self._assert_terminal_order("deadline")

    def test_concurrent_stop_and_deadline_record_exactly_one_winner(self):
        self._assert_terminal_order(None, race=True)
