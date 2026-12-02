# KALKI Incremental Drive Sync Contract

Status: Sync engine implemented in `backend/drive_indexer.py`; the provider adapter and user OAuth flow are not included.

## Goal

Apply Google Drive file changes to the local evidence catalog without re-indexing unchanged files, losing source provenance, or advancing a checkpoint past an incomplete batch.

## Contract

- A provider returns ordered `DriveChange` records and a next sync token. It owns authentication, pagination, export/text extraction, MIME filtering, and source modification metadata.
- The engine namespaces document IDs as `drive:<file_id>`, tags records as `source_system=google_drive`, and assigns a configured content namespace.
- New or changed content is SHA-256 checked and committed with its metadata; unchanged records are no-ops. Removed-file events delete the matching catalog and FTS rows.
- The checkpoint advances only after every change in the batch has applied. If processing fails, retrying the previous token is safe because index, update, and delete operations are idempotent.
- Sync tokens are isolated by content namespace. A full-snapshot reconciliation deletes only stale documents tagged as Google Drive in that same namespace. It must never delete other namespaces or local evidence sources.
- The provider must not ingest files without an allowed extraction and rights policy. The engine does not infer truth, permission, or trust from Drive metadata.

## Acceptance

- Replaying a batch does not duplicate or corrupt records.
- A failed batch leaves its checkpoint unchanged and can be safely replayed.
- Snapshot reconciliation removes only stale Drive-owned entries.
- Tests use a fake provider; no OAuth token, client secret, or private Drive data is committed.
