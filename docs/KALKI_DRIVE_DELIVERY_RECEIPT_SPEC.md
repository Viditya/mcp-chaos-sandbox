# Drive outbound evidence contract

Scope: offline design and validation only. No OAuth, external writes, or API promotion.

Record these checkpoints separately:

| Record | Required evidence | Not evidence of |
| --- | --- | --- |
| Intent | Run ID, stable operation ID, authorized account/folder IDs, exact upload-byte SHA-256, expected evidence namespace | A write or successful delivery |
| Provider observation | Explicit source (fixture or separately authorized real adapter), lookup time, operation binding, stable object ID, actual account/folder IDs, independently observed byte digest | A local index commit |
| Local index observation | Persisted document ID and namespace, operation/object binding, exact indexed-text digest and source-byte digest, committed time | A live Drive write |

Use SHA-256 values with explicit meaning: hashes of uploaded bytes and indexed text may
differ after extraction. A request hash, write response, queue state or folder
display name cannot stand in for observed evidence.

Proof states: `submitted` is a durable intent, `unknown` means missing,
ambiguous, unavailable or discordant proof, `confirmed_fixture` is offline proof,
and `confirmed_live` requires independently verified live evidence from an
approved adapter. Source is selected by trusted runtime code, not prompt, API
payload or provider metadata. Even an exact fixture match never proves live
delivery. Do not route these records into API answers until a verifier checks
all bindings and source boundaries. Verification time is not the delivery date;
a single file also does not establish an unrelated delivered-item count.

## Offline binding

Batch 2 validates proof states and source labels. Batch 3 adds a pure offline
verifier: require an exact match of operation, account, folder and byte digest
between durable intent and the discovered provider object. Require an exact
match of run, operation, object ID, byte digest, index namespace, document ID and
indexed-text digest between that evidence and the persisted index readback.
A missing or ambiguous observation is unknown; matching fixture input yields
fixture confirmation only. This helper does not independently retrieve the
observations or verify their timestamps, and is not wired into the API.
Live delivery remains unknown. Validate durable readback with fake providers
before wiring a live adapter separately.

## Offline lost-acknowledgement matrix

The test injects failures immediately before/after fake provider and SQLite
commit boundaries, then reopens both stores. A lost response with no provider
match remains submitted, with zero retries to the provider. A committed object
is reused, never recreated. Once the receipt is committed, replay returns the
recorded object without reading the provider or indexing again. The matrix
tests sequential recovery only; concurrent contenders and process termination
need separate coverage. No Google Drive calls are made.

## Offline concurrent recovery and worker death

In the synthetic test, two contenders both read the pending operation before
provider lookup. Before a provider commit, neither starts a new write. After a
provider commit, both return the existing object ID; only one index write
changes SQLite. The same recovery works when the original worker process is
killed before both contenders start. This tests controlled local interleavings,
not guarantees for server-side live Drive, contention across separate databases,
or eventual consistency.

## Offline inconclusive lookup

A pending operation's reconciliation stops without creating or indexing when
lookup is unavailable, has zero matches, has multiple matches (even repeats of
one ID), returns a malformed object, or disagrees with the intended payload
digest. These cases have distinct machine-readable reasons. A later healthy
lookup may recover the same object and index it once; the reason is not a
permanent failure or a live delivery acknowledgement. Do not pick a winner
from contradictory evidence or treat malformed responses as a missing file.

## Scope preflight with synthetic grants

An offline preflight models explicit create and read-back capabilities for an
exact account and folder. A read grant is not a write grant. Empty, expired,
revoked, wildcard, ambiguous, or mismatched grants cannot authorize the
fixture. The real provider path is deliberately absent; this does not verify
Google scope strings or credentials. The next offline rehearsal must check
the appropriate grant before each effect, including after restart. A live
rehearsal needs separate consent and a dedicated staging destination.

## Local staging rehearsal and separate live gate

The rehearsal only selects a fixed fake account and folder. It rechecks the
current grant at create/read-back, including after restart, and refuses even a
cached receipt when read permission is gone. If a create reply is lost,
read-only permission can recover the original object instead of creating it
again. If a grant expires after the initial check but before create, a pending
record may remain, but no file or index entry is written.

Before a live experiment, separately approve exactly one synthetic file in
one named test account/folder, with permission to create that file and read it
back. No secrets in this repo, no production/shared-drive access, and no
automatic retries. A live adapter and evidence binding still need implementation
and verification. Run read-only preflight, then create once, verify by
independent object read-back and index receipt; halt on ambiguous evidence.
Clean up only if the approval covers cleanup. No live mode exists here.

### Hard-exit checkpoint coverage (local fixture only)

Exercise two interruption boundaries with an abrupt child-process exit:
after the fake provider commits but before indexing, and after the local
index commits but before the receipt. Before recovery, check the persisted
outbox, index, and fake object independently. A fresh process must reconcile
the same operation without another create, confirm the original object, and
leave exactly one searchable row with the expected digest. This fixture does
not establish production recovery or authorize a live Drive write.
