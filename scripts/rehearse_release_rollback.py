"""Exercise synthetic run receipts across a local application rollback."""
import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from backend.test_restart_http import ROOT, server


START = r"""
import asyncio
import sys

import uvicorn
from backend import main

if sys.argv[1] == "candidate":
    real_harness = main.execute_with_chaos_harness
    call_count = 0

    async def synthetic_deadline(worker):
        global call_count
        call_count += 1
        result = await real_harness(worker)
        if call_count == 2:
            await asyncio.sleep(main.SYNTHETIC_DEADLINE_SECONDS + 1)
        return result

    main.execute_with_chaos_harness = synthetic_deadline

uvicorn.run("backend.main:app", host="127.0.0.1", port=0, log_level="info", access_log=False)
"""
EXECUTE = "/api/v1/chaos/execute"


def payload(key):
    return {"session_id": key, "idempotency_key": key,
            "intent_query": "Synthetic release rehearsal", "intent_confidence": 1,
            "target_sandbox": "chaos-harness"}


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def rehearse(previous: Path):
    check(previous != ROOT and (previous / "backend/main.py").is_file(),
          "Provide a separate, trusted previous KALKI checkout.")
    token = uuid4().hex + uuid4().hex
    opener = build_opener(ProxyHandler({}))

    def call(origin, path, data=None):
        request = Request(origin + path,
                          data=json.dumps(data).encode() if data is not None else None,
                          headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            response = opener.open(request, timeout=12)
        except HTTPError as exc:
            response = exc
        with response:
            return response.code, response.headers.get("X-KALKI-Run-ID"), json.load(response)

    def health(origin):
        code, _, body = call(origin, "/health")
        check(code == 200 and body.get("mcp_session_ready") is False,
              "Loopback health stopped distinguishing HTTP from verified MCP readiness.")

    def receipt(origin, rid, execution, terminal):
        code, _, body = call(origin, f"/api/v1/runs/{rid}")
        kinds = [event["kind"] for event in body.get("events", [])]
        check(code == 200 and body.get("execution") == execution and body.get("delivery") == "unknown"
              and kinds == ["claimed", "gate_evaluated", "worker_started", "worker_returned", terminal],
              f"Unexpected {execution} receipt or delivery evidence: {code}, {kinds}")
        return body

    with TemporaryDirectory(prefix="kalki-release-rehearsal-") as directory:
        scratch = Path(directory)
        env = {"PATH": os.defpath, "SANDBOX_BEARER_TOKEN": token,
               "KALKI_MEMORY_DB": str(scratch / "synthetic.sqlite"),
               "KALKI_PAID_ENABLED": "0", "KALKI_PROMPT_CANARY_PERCENT": "0",
               "KALKI_OBSERVABILITY": "off"}
        complete, timeout, during = map(payload, ("candidate-complete", "candidate-timeout", "during-rollback"))
        with server(scratch, env, "candidate", start=START) as (_, origin):
            health(origin)
            saved = call(origin, EXECUTE, complete)
            check(saved[0] == 200 and saved[1], "Candidate did not save the fixture.")
            expired = call(origin, EXECUTE, timeout)
            check(expired[0] == 504 and expired[1], "Candidate did not exercise the deadline.")
            saved_state = receipt(origin, saved[1], "result_saved", "result_saved")
            timeout_state = receipt(origin, expired[1], "needs_reconciliation", "execution_deadline_reached")

        def verify(origin):
            health(origin)
            check(call(origin, EXECUTE, complete) == saved, "Saved run changed on replay.")
            check(call(origin, EXECUTE, timeout)[:2] == (409, expired[1]), "Timed-out run retried or changed ID.")
            check(receipt(origin, saved[1], "result_saved", "result_saved") == saved_state, "Saved receipt changed.")
            check(receipt(origin, expired[1], "needs_reconciliation", "execution_deadline_reached") == timeout_state,
                  "Timed-out receipt changed.")

        with server(scratch, env, "rollback", root=previous, start=START) as (_, origin):
            verify(origin)
            previous_saved = call(origin, EXECUTE, during)
            check(previous_saved[0] == 200 and previous_saved[1], "Previous build could not save a fresh result.")
            previous_state = receipt(origin, previous_saved[1], "result_saved", "result_saved")
        with server(scratch, env, "restored", start=START) as (_, origin):
            verify(origin)
            check(call(origin, EXECUTE, during) == previous_saved, "Fresh rollback result changed on restore.")
            check(receipt(origin, previous_saved[1], "result_saved", "result_saved") == previous_state,
                  "Fresh rollback receipt changed on restore.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous_checkout", type=Path)
    args = parser.parse_args()
    rehearse(args.previous_checkout.resolve())
    print("PASS: candidate → previous → restored; 2 saved receipts replay once each, "
          "deadline needs reconciliation, external delivery unknown.")


if __name__ == "__main__":
    main()
