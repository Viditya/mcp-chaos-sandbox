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

Batch 2 implements state/source validation only. Batch 3 must bind evidence to
the exact run, operation, destination, object and index before producing a
confirmed receipt. Until then, live delivery remains unknown.
