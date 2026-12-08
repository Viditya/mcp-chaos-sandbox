# KALKI Chaos run status, first slice

This is for the existing synthetic Chaos route only. It does not dispatch MCP tools, resume paid work, or confirm chat/audio delivery.

1. POST the existing body to `/api/v1/chaos/execute`. Keep the idempotency key stable across a network retry.
2. Copy `X-KALKI-Run-ID` from the response. A successful replay returns the same identifier and response body. A 409 for the same incomplete request also returns the identifier when one exists; a different payload returns 409 without revealing the identifier.
3. GET `/api/v1/runs/{run_id}` with the existing operator bearer token. This is a single-operator sandbox, not a tenant isolation boundary. Only run metadata and event kinds/times are returned. Existing pre-migration requests can replay but have no run ID.

`lease_open` means a claim exists and its 30-second lease has not expired; it is not a heartbeat. `result_saved` means the result and its evidence event committed together, not that the user saw it or that a simulated response had no error. `needs_reconciliation` means the lease expired without a committed result, and retry will not repeat execution. No automated reclaim or reconciliation UI exists in this first slice. Delivery is always `unknown`.

Rollback: stop writes and drain the synthetic worker before redeploying the old version. SQLite tables are additive; the shared idempotency rows preserve completed replays and fail closed for incomplete runs.

## Monitor evidence boundary

Baseline: draft durable-run implementation at `033413b`. The legacy SSE
route plays fixed sample events and does not call MCP or the run ledger.
The Monitor must label it a simulation, not claim identity verification,
live guardrail status, recovery, or pass@1. Remove inputs that don't affect
the sample. Completion is an explicit SSE event; a disconnect is not
completion. Close the stream when leaving the tab. Do not change the
authenticated execute/status contracts or treat this demo as readiness.
Rollback: revert Monitor and additive SSE event together.

### Remaining release gates (not delivered by the Monitor)

1. **Durable status in the real user flow:** initiate a synthetic run with a
   stable request key, retain its returned run ID across reloads, read the
   authenticated status route and distinguish saved results from delivery.
2. **Dependency readiness:** the current MCP readiness boolean is set during
   startup, without a client handshake or tool call. Validate an actual MCP
   initialize/list/read-only call against a synthetic fixture.
3. **External effect reconciliation:** test an interrupted, sandboxed Drive
   adapter where the write succeeds before the reply is lost. Reconcile on
   restart, prove one object and one index row, and keep delivery separate.
   The synthetic run ledger alone is not evidence of this.
