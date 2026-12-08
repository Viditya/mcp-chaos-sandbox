# KALKI Chaos run status, first slice

This is for the existing synthetic Chaos route only. It does not dispatch MCP tools, resume paid work, or confirm chat/audio delivery.

1. POST the existing body to `/api/v1/chaos/execute`. Keep the idempotency key stable across a network retry.
2. Copy `X-KALKI-Run-ID` from the response. A successful replay returns the same identifier and response body. A 409 for the same incomplete request also returns the identifier when one exists; a different payload returns 409 without revealing the identifier.
3. GET `/api/v1/runs/{run_id}` with the existing operator bearer token. This is a single-operator sandbox, not a tenant isolation boundary. Only run metadata and event kinds/times are returned. Existing pre-migration requests can replay but have no run ID.

`lease_open` means a claim exists and its 30-second lease has not expired; it is not a heartbeat. `result_saved` means the result and its evidence event committed together, not that the user saw it or that a simulated response had no error. `needs_reconciliation` means the lease expired without a committed result, and retry will not repeat execution. No automated reclaim or reconciliation UI exists in this first slice. Delivery is always `unknown`.

Rollback: stop writes and drain the synthetic worker before redeploying the old version. SQLite tables are additive; the shared idempotency rows preserve completed replays and fail closed for incomplete runs.
