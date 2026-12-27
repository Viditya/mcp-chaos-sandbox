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

## Reopen a run from the dashboard

Baseline: the merged synthetic run ledger; the Monitor previously offered
only scripted playback. Add a separate, authenticated fixed-fixture run
panel. Store only a random request key and the server run ID in per-tab
session storage (survives reload, not tab closure). Save the key before
submitting. If the response or run ID is lost, the only retry is the exact
same fixture/key; there is no automatic retry. After obtaining a run ID,
"Check saved run" uses read-only GET, not POST. A fresh run is explicit and
only offered after a stored result is confirmed. If storage is unavailable,
do not start new work. Credentials are never written to storage. Display
the server's execution evidence separately from its delivery state.
Rollback: remove the panel; no server or database migration involved.

Acceptance: repeat a POST whose response was lost and obtain the same run
ID with one result; reload and check via GET; interrupt a claimed fixture
and surface reconciliation, not completion. This is not a multi-agent
board, an MCP integration test, or a delivery receipt.

### Comparison used for this review

- Dot: an earlier voice call delivered no usable answer before disconnect.
  A final result and its delivery are different facts. The panel therefore
  reports server execution evidence and explicitly leaves delivery unverified.
- [Grok Bot](https://x.ai/bot): xAI documents parallel teammates and a shared
  work experience. This was a documentation comparison, not a hands-on
  benchmark. KALKI has no verified cross-device resume or per-worker board
  in this slice; the panel shows one server run, not invented worker progress.
- For a future board: require worker assignment, actual lifecycle events,
  blockers and artifact evidence tied to a persistent parent run before
  labeling anything as running or complete.

### Batch 6: dashboard receipt, not external delivery

Render a local-save receipt only when the same authenticated synthetic run
reports `result_saved` and exactly one valid `result_saved` event. Include
the server event number and time. A mismatch stays unconfirmed and does not
offer a fresh run. External delivery remains unverified; HTTP success,
a lease, a model answer or a browser storage entry cannot verify it.
Use the existing status route; no API changes, migrations or external calls.

### Batch 8: real process restart check

A loopback-only test starts the FastAPI server, saves one synthetic run, then
forces process exit after another run claims its ID but before result commit.
A second process opens the same isolated database. The saved result is
replayable with the same ID; the interrupted request's retry returns its ID
but does not repeat execution. After the fixture's short lease expires it
reports `needs_reconciliation` with no save event. Neither status verifies
delivery. No live tools, provider credentials, or production startup changes.

### Batch 9: overlapping client requests across two processes

Run two loopback FastAPI processes with one temporary SQLite database.
Hold one synthetic operation before its first commit. Eight simultaneous
same-key copies sent to the other process must return the same open run ID
without executing a second time. Changing the payload under that key must
return a conflict without the ID. After release, requests across both
processes replay the same saved result; event counts remain one claim and one
save. This checks shared SQLite only, not a cross-host or live-tool guarantee.

### Batch 10: confirmed milestone versus open lease

Baseline: `924b40a`. Record `gate_evaluated` only after the synthetic
request gate returns, only for the matching active claim and without
extending its lease. The event contains only its kind, sequence and
timestamp. Display it as a finished step, not a running worker, heartbeat,
successful tool call or delivery. Retrying the same request must not add
another milestone. Older runs can legitimately lack this event.
A crashed worker can leave a confirmed gate step but no saved result;
the lease still expires to reconciliation. No scheduler or deployment change.
Rollback: revert the route and label; historical event rows remain readable.

### Batch 11: typed evidence for the inline synthetic worker

Baseline: `24ab00f`. Add ordered `worker_started` and `worker_returned`
milestones scoped to the matching active claim, after the gate and only
inside the synthetic callback. Reject a duplicate, expired, or out-of-order
milestone without changing the lease. A gate-only fallback has no worker
events. A worker return precedes synthetic fault evaluation and is neither
a successful result, a heartbeat, a real tool invocation, nor delivery.
Keep stored statuses, older event histories and idempotent replay compatible.
Acceptance: a forced process exit after worker entry leaves only the start
milestone; restart/retry does not rerun it. No production or live tools.
Rollback: revert the callback instrumentation; keep additive event rows.

### Batch 12: show recorded worker milestones in the run panel

Baseline: `be96e8a`. In the authenticated synthetic run panel, distinguish
no recorded worker milestones, worker entry recorded without a recorded
return, and worker return recorded. Show each confirmed milestone's server
event number and time. Never turn that history into a live worker state,
successful result, or external delivery; keep the save receipt separate.
Older runs and gate-only fallbacks may legitimately have no worker events.
If a history contains invalid events, duplicate sequence IDs or duplicate
known milestones, or lacks the required claim → gate → start → return
ordering, leave the worker state unconfirmed. Use database event sequence,
not wall-clock timestamps, for ordering. Ignore otherwise valid unknown
event kinds for forward compatibility. An interrupted run may show entry
or return as past evidence without claiming success. No API or schema
changes. Acceptance: render each state, and reject return-only, mislabeled,
duplicated or out-of-order evidence. Rollback: remove the UI section only.

### Batch 13: cooperative deadline, not a browser stop

Baseline: `68194f8`. Bound the inline synthetic harness await to five
seconds inside the existing request task so its task-local counters still
work. At expiry request cooperative cancellation, discard any result
returned after expiry, and return HTTP 504 with the existing run ID only
after recording `execution_deadline_reached` and closing that claim's lease
in one SQLite transaction. The deadline event also fences late writes if
the wall clock moves backward. A ledger failure cannot produce a confirmed
deadline receipt. Authenticated GET must show reconciliation, no saved
result, and unknown delivery. The same request may look up the run but
must never execute again. A timeout raised by a dependency before the
deadline is not proof the server timer fired.

The run panel follows the 504's ID to authenticated status and labels the
server event. Browser timeout/disconnect is still only a transport error.
This does not prove external cancellation, bound synchronous blocking
code or non-cooperative cleanup, or provide a manual Stop API. No live
execution or routing change. Rollback: revert the route/UI; closed leases
remain closed and legacy readers still report reconciliation.

### Batch 14: verify the local MCP transport without claiming live readiness

Baseline: `0bda426`. FastAPI process startup is not evidence of an MCP
session; the HTTP health route must not report `mcp_session_ready=true`
without a real connection. Keep the legacy key (false), and describe the
separate stdio entry point as not checked by HTTP. Keep process liveness
and optional-service readiness independent.

Add an offline smoke command that starts the existing Memory OS stdio
server against a new temporary synthetic SQLite database. Negotiate
MCP initialize, enumerate tools, then call only `search_documents` with
a fixed namespace and data. Validate server identity, tool contract and
the returned document ID, namespace and content hash. Fail closed on
missing or mismatched evidence; bound the round trips. Do not launch
tools from metadata, use ambient database settings, call paid providers,
integrate a remote connector or promote fixture success into HTTP health.
Rollback: the probe can be removed independently; retain truthful health.

### Batch 15: least privilege at the local stdio boundary

Baseline: `ff2c69c`. A default Memory OS MCP session may search documents,
read pinned memory, recall memory and search an already configured graph.
It must not advertise or dispatch document writes/deletes, memory
proposals/updates, graph writes, or private-chat analysis. A trusted local
launcher may explicitly opt into the previous full tool set by setting
`KALKI_MCP_PROFILE=local_operator`; unsupported profiles fail before
opening the database. No tool argument or metadata can change the profile.
The default profile must not create a Qdrant collection at startup.

This is tool-call permission, not user/tenant authentication or read-only
filesystem enforcement. Local startup can initialize SQLite schema, and
reads may return private project data from the selected database: only
launch this trusted local process against a permitted database. Keep the
HTTP approval and auth contracts unchanged. Connect no remote services.
Acceptance: list tools through the real stdio client, enforce default
denial of writes, verify authorized operator tools remain available,
and rerun the isolated read-only smoke test. Rollback: trusted local
writers may explicitly select the operator profile; do not widen defaults.

### Batch 16: bounded validation responses and token-free resume storage

Baseline: `e3cb4ce`. Replace request-validation responses with a fixed
error envelope and `Cache-Control: no-store`. Field paths, submitted data,
exception contexts and free-text validator messages are not response fields.
Keep HTTP 422 and a detail list; successful responses and explicitly
authored domain errors retain their contract. The input remains available
to request processing; this is not a provider/logging/retention audit.

Keep browser tokens in component memory. The resume helper stores only the
random request key and optional server run UUID. Parse both fields
strictly; scrub additional fields from an otherwise recoverable legacy
object, or block submission if the reference cannot be safely recovered. If storage is
blocked, do not start work. The Studio pilot
stores only a UUID, not a token, and is unchanged. Use synthetic regression
fixtures for request validation and browser-storage serialization. Browser
credential managers and actual mobile behavior are outside this check.

### Batch 18: reconnect after a slow or dropped browser response

Baseline: `63b945f`. Keep the same request key when a response is delayed
or lost. Browser offline means no new submission; an online event alone
must not resend anything. Show timeout and transport interruption separately
from a server run state. Use an AbortController watchdog for fetch and response
reading rather than relying on static AbortSignal.timeout support. After reload
the token is empty; if the run ID is known, check it with GET only.
Prevent overlapping taps while an action is in flight and keep controls
visible and large enough to tap on a narrow screen.

Acceptance: on a 360 px browser viewport, keep the run controls within the
viewport, with 44 px buttons. Delay the real synthetic POST response after
the server commits, observe timeout, then simulate offline and reconnect.
No additional requests without a tap. Reload, enter the token, retry the
same key, and lose a GET response. Recover the saved run with GET only
and confirm exactly one stored result and no delivery claim. No hosted
models or external tools. This is browser emulation, not a physical phone
or background resume test. Rollback: keep the same resume storage key.

Run the browser check after building the frontend:
`PYTHON_BIN=.venv/bin/python node scripts/check_small_screen_reconnect.mjs`.
It needs Playwright and Chromium installed separately and starts its own
temporary loopback server; it cannot target a deployed instance.

## Operator lookup across browsers and synthetic Stop

Baseline `490869a`. From a separate browser on the same sandbox, re-enter its
existing bearer token and paste a known run UUID. Open by GET only. No run
listing, cross-tenant access, token transfer, or automatic replay. Opening a
run does not overwrite the local fixture's request key.

Stop is a separate authenticated POST for an existing synthetic run whose
lease is open. SQLite serializes it against completion. If Stop wins, record
one `stop_recorded` event, zero the lease, and refuse future milestones,
deadlines, saves and retries. If completion or a deadline won, return the
existing status without overwriting it. Repeat Stop is idempotent. A lost
response means unknown until GET is checked; no automatic POST retry. The
event fences saves; it does not prove a worker process was killed or undo
external effects. This applies only to synthetic execution and requires an
already known run UUID. No changes to production, model providers or delivery.

Verification: two actual HTTP processes sharing disposable SQLite race
Stop against a blocked commit; replay/restart must not resave. A clean
mobile-width browser context opens the known run with token and GET only.
Rollback is compatible with the existing tables: previous code will see
the stopped run as needing reconciliation (lease zero), not as stopped.

### Stop versus deadline regression coverage

Test both write orders and a simultaneous race through independent SQLite
connections. The first committed terminal event wins: Stop remains
`stop_recorded`, while a prior deadline remains `needs_reconciliation`
with its original deadline event. Reopening and retrying must preserve that
event, reject a late worker result, and leave delivery unknown. This tests
the local ledger, not process cancellation or external delivery.

### Lost Stop response recovery

A loopback acceptance test kills the Stop server after the SQLite fence
commits but before it sends HTTP headers. A fresh server reads that same
run with an authenticated GET before any retry. The read confirms one
Stop event, no saved result, and unknown delivery. Neither reissuing Stop
nor retrying the original execution adds work. The dropped response alone
does not confirm Stop. This is a synthetic HTTP test, not a device test.

### Operator Stop after an already-saved result

If the Execute connection dies after the save transaction, a lost reply
does not mean the work is still running. A fresh authenticated status
read shows the original local receipt. Concurrent Stop requests from
independent servers preserve that receipt and add no Stop event. Exact
execution retries return the original result; a changed request using the
same key still conflicts. No external delivery is inferred.

### Pre-Stop rollback rehearsal

Use a disposable database only. The current server seeds one saved result,
one Stop fence and one deadline fence. The pinned pre-Stop HTTP server
must replay the saved result, keep both fences closed, expose the stopped
run as needing reconciliation, and leave all three ledger tables unchanged.
Returning to current code must restore the original Stop classification and
the original receipts. The fixture does not test the deadline timer, deploy
a rollback, or claim compatibility with other historical releases.

```sh
git worktree add --detach /tmp/kalki-pre-stop 490869a71c0282ca68b0cb0198ec8c4c181ec68a
KALKI_PRE_STOP_CHECKOUT=/tmp/kalki-pre-stop python -m pytest -q backend/test_restart_http.py -k pre_stop_rollback
git worktree remove /tmp/kalki-pre-stop
```

Without the pinned checkout, this opt-in test is explicitly skipped.

### Opening a known run is read-only

The same-tab Check and cross-tab Open actions fetch a single authenticated
GET for a known UUID. The read transport takes no fixture key or body,
rejects redirects, and does not fall back to Execute or Stop on errors
or on a browser timeout. Stop uses a separate POST transport and is an
explicit operator action. A key-only reference still requires the user to
choose Retry same fixture. Request-level regression tests inspect the
method, path and body and verify no extra request on HTTP errors,
interruption and timeout; this is not a device or browser interaction test.

### Batch 14: synthetic run lookup boundary

Status, Stop, and delivery-answer require the sandbox operator token. A
loopback test starts two processes with different tokens and SQLite files.
An authenticated lookup through the other sandbox returns the same generic
not-found response as an unknown UUID. Missing or wrong credentials see the
same refusal for existing and unknown runs; neither process lists runs.
This verifies the tested configuration only: a shared operator token and
ledger do not provide per-user authorization or production tenant isolation.

### Batch 15: reconnect does not resume a run automatically

The run panel retains saved references across network changes. A browser
offline event makes the displayed observation stale and hides its receipt
and Stop button until a fresh, explicit status read. A reply spanning the
disconnect does not establish current evidence. If an already-submitted
fixture returns a run ID, retain it but do not automatically read or retry
after the disconnect. Browser connectivity is just a hint; tests simulate
events and transport and do not certify Android behavior.

### Batch 16: Stop status and receipt

When Stop is activated, focus moves to the persistent live status before
the button disappears. Pending confirmation and confirmed Stop have
different wording. A Stop receipt requires one valid Stop event, with
no conflicting save or deadline event; the receipt exposes its server
event number and timestamp without claiming local save or delivery.
Automated checks cover markup and evidence; keyboard and TalkBack
behavior still need a browser/device check.

### Batch 17: why a delivery answer is unknown

The authenticated synthetic delivery-answer route reports the reason
`synthetic_no_external_receipt`. This is not a provider lookup and does
not assert that delivery failed. The dashboard only shows the Hindi
unknown date after one read-only response from the same run matches the
expected field, language, status and reason. Old or mismatched responses
show an unavailable status rather than implying external confirmation.

### Batch 18: dispatch is not delivery

The server-side answer function accepts separate dispatch and delivery
facts. Dispatch alone does not verify delivery or supply its date.
A confirmed receipt can verify delivery without recording a date. Tests
cover each case in Hindi and English. The synthetic HTTP route still
provides no external evidence: text and query metadata are not receipts,
and its public response shape is unchanged.

### Batch 30: execution window is not worker health

The last checked synthetic run status distinguishes an open lease, a
recorded execution deadline, and lease expiry without a deadline event.
The dashboard does not infer worker liveness, a stall, or process exit
from any of them. Worker milestones remain separate. Contradictory
terminal or duplicate deadline events in a reconciliation snapshot
fall back to an unconfirmed status. No polling or replay is added.

### Batch 31: reject contradictory status snapshots at the boundary

Before rendering either receipt or enabling Stop, the dashboard verifies
that the authenticated GET or Stop reply names the requested synthetic
run and that its terminal event matches its execution status. A deadline
can be present only in reconciliation; repeated deadlines, premature
save events, and incompatible stop or save receipts are not accepted.
An uncertain read clears the observation and does not replay the run.

### Spec R4 / Gate G5: bounded ingress, pre-start deadlines, and retry-storm guard

`chaos_runs` now carries additive immutable `deadline_at` (optional Unix epoch
seconds) and `lane` (`interactive | async`, default `interactive`) enforced by
a SQLite `BEFORE UPDATE OF deadline_at, lane` trigger. Existing databases
migrate in place via `ALTER TABLE`. Requests omitting `lane` and `deadline_at`
hash identically to pre-Spec-R4 payloads for replay and rollback parity.

`expired_before_start` is a terminal event/execution state. Before invoking the
gatekeeper or synthetic worker, `/api/v1/chaos/execute` calls
`RunLedger.expire_before_start()`; if `now >= deadline_at`, it records
`expired_before_start`, sets `lease_until=0`, and returns HTTP 504 with
`X-KALKI-Run-ID` and zero gate/tool execution. Subsequent retries, milestones,
deadlines, Stop, or saves are fenced closed.

`backend/admission.py` adds a non-queueing `AdmissionController` configured via:

- `KALKI_MAX_IN_FLIGHT` (default `32`): excess concurrent requests fail fast
  with HTTP `503` and a jittered `Retry-After` header.
- `KALKI_MAX_RETRIES_PER_KEY` (default `8`) within `KALKI_RETRY_WINDOW_SECONDS`
  (default `60`): duplicate retries for an open/terminal non-replay run return
  `409` + `Retry-After` until budget exhaustion, then HTTP `429` +
  `Retry-After` using exponential backoff with full jitter
  (`KALKI_RETRY_BACKOFF_BASE_SECONDS=0.25`, `KALKI_RETRY_BACKOFF_MAX_SECONDS=5.0`).
- `KALKI_MAX_TRACKED_FINGERPRINTS` (default `1024`): bounds retry tracker memory.

Scope boundary: this guards the single-process synthetic Chaos route only. It
does not implement distributed queueing, cross-process rate limiting, or live
provider retries. Rollback: additive columns/triggers leave older readers
compatible with `lane` and `deadline_at` ignored; an `expired_before_start` run
has `lease_until=0` so legacy code treats it as `needs_reconciliation`.

