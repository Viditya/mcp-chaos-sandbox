# KALKI Incremental Drive Sync Contract

Status: Replay-safe sync engine and Google Drive v3 provider adapter are implemented. OAuth consent, token refresh/storage, and live-account validation remain outside the repository.

## Goal

Apply Google Drive file changes to the local evidence catalog without re-indexing unchanged files, losing source provenance, or advancing a checkpoint past an incomplete batch.

## Contract

- `GoogleDriveSource` accepts an injected bearer-token callback, captures a start token before taking an initial paginated snapshot, and then returns ordered change batches with a next sync token.
- The adapter extracts Google Docs as `text/plain` exports, extracts embedded text from PDFs, and accepts `text/plain` and `text/markdown` files, bounded by a configurable byte limit and a 250-page PDF cap. Scanned PDFs without text and encrypted PDFs fail closed; OCR is not implemented. Unsupported MIME types are skipped at initial import and treated as deletions on update so stale extracted text is removed.
- OAuth consent, token refresh, secret storage, Office extraction and actual Drive-account validation remain deployment responsibilities. PDF OCR remains a follow-up for scanned documents. No credentials or private source content belong in this repository.
- The engine namespaces document IDs as `drive:<file_id>`, tags records as `source_system=google_drive`, and assigns a configured content namespace.
- New or changed content is SHA-256 checked and committed with its metadata; unchanged records are no-ops. Removed-file events delete the matching catalog and FTS rows.
- The checkpoint advances only after every change in the batch has applied. If processing fails, retrying the previous token is safe because index, update, and delete operations are idempotent.
- Sync tokens are isolated by content namespace. A full-snapshot reconciliation deletes only stale documents tagged as Google Drive in that same namespace. It must never delete other namespaces or local evidence sources.
- Imported text is marked `claim_class=OPEN` and `rights_status=unreviewed`. The engine does not infer truth, permission, or trust from Drive metadata.

## Acceptance

- Replaying a batch does not duplicate or corrupt records.
- A failed batch leaves its checkpoint unchanged and can be safely replayed.
- Snapshot reconciliation removes only stale Drive-owned entries.
- Tests use a fake provider; no OAuth token, client secret, or private Drive data is committed.
- HTTP adapter behavior is covered with mocked Drive API responses; live-account testing still requires a configured OAuth flow.
