# KALKI Evidence Provenance Contract

Status: Phase 2 specification; no Drive credentials or private source content are stored in this repository.

## Goal

Make local evidence search preserve the source and epistemic status needed by KALKI's research and story pipelines. The local index remains an evidence store, not a trust or truth engine.

## Required metadata

- Stable document ID and source URI
- An explicit namespace (`kalki_core` by default) to prevent unrelated content pipelines sharing recall
- Service-computed SHA-256 over the indexed text
- Source system, artifact type, source title, Drive path, and source modification time when known
- Claim class: `FACT`, `SOURCE_REPORTED`, `TRADITIONAL_COMMENTARY`, `GURUDEVA_PARALLEL`, `INTERPRETATION`, `SCIENCE`, or `OPEN`
- Rights state: `original`, `licensed`, `citation_only`, `unknown`, `unreviewed`, or `restricted`
- Optional confidence in [0, 1], kept distinct from claim class

Missing or unknown metadata must remain explicitly unknown; indexing must not infer that a claim is verified. The values describe the source record and do not establish factual truth or legal permission.

## Retrieval boundary

- FastAPI and MCP use the same validation and persistence implementation.
- Search is scoped to one namespace and does not fall back across namespaces.
- The index hashes content and metadata independently; source edits are transactional, repeated identical records are no-ops, and content changes update FTS atomically.
- Retrieved text is returned inside an XML-escaped `<retrieved_doc>` envelope with source ID, URI, hash, and claim class. Consumers must still treat the entire envelope as untrusted data.
- This phase defines the catalog and retrieval contract. It does not implement Google OAuth, Drive crawling, embedding generation, or automatic fact verification.

## Acceptance

- Legacy SQLite databases migrate in place without dropping indexed documents.
- API and MCP reject unknown metadata keys and invalid class, rights, confidence, and date values.
- Search returns persisted metadata, source hash, and escaped evidence envelope.
- Tests cover metadata migration, metadata-only changes, content changes, bounds, and FastAPI/MCP parity.

## Compact search for agent context

HTTP and MCP callers may explicitly set `include_metadata=false` when they
only need the ranking, bounded excerpt and its provenance. Results retain
the document ID, source URI, hash, class, rights state and namespace, but
omit the detailed metadata object (including any Drive path). Default
results are unchanged. Compact mode does not redact excerpts or URIs, does
not change indexing or ranking, and is not an authorization boundary.
Namespaces select a corpus within the trusted single-operator sandbox;
they do not authorize access, and this contract does not apply to graph or
pinned memory.

## Review expiry and supersession

Optional lifecycle metadata fields are validated on write:
`reviewed_at`, `review_expires_at` (ISO 8601, `review_expires_at >= reviewed_at`),
`superseded_by`, and `supersedes` (distinct document IDs, no self-reference).
`LocalKnowledgeIndex.supersede()` (HTTP `POST /api/v1/memory/documents/{id}/supersede`)
atomically records `superseded_by` / `supersedes` within the same namespace and
rejects missing documents, cross-namespace links, re-targeting, and direct cycles.

`search()` excludes expired (`review_expires_at <= as_of`, UTC-normalized) and
superseded records by default before applying `limit`, and reports
`provenance_status` (`active`, `expired`, `superseded`, or
`expired_and_superseded`) on each result and `<retrieved_doc>` envelope.
Callers may explicitly pass `include_expired=true` and/or
`include_superseded=true` for audit queries.

