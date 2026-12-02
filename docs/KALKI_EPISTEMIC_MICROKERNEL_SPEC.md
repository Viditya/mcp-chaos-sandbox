# KALKI Epistemic Microkernel: Local Retrieval and Evaluation

Status: Phase 1 local retrieval is merged; Phase 2 evidence provenance is implemented locally and proposed for review.

## Reason

The repository now has durable pinned state, rolling summaries, Qdrant graph recall, FastAPI/MCP contracts, and idempotent writes. It still has no local document index, no source-hash checked retrieval path, and no benchmark for recall quality. The project checklist names memory recall accuracy and routing reliability as its weekly objective; the independent architecture review calls for a reproducible local-corpus benchmark instead of unsupported architecture claims.

## Direction

An agent can retrieve bounded, ranked passages from an incrementally indexed local corpus, retain source provenance, and replay the evaluation deterministically without model credentials or network access.

## Clarity: first three priorities

1. **Index** bounded text documents in SQLite FTS5 with a SHA-256 digest and a stable source identifier. Re-indexing identical content must be a no-op; changed content must replace the prior indexed version atomically.
2. **Retrieve** through the same implementation exposed by FastAPI and stdio MCP. Return document ID, source URI, content hash, rank score, and bounded evidence text. Reject malformed queries and out-of-range limits.
3. **Measure** a checked-in fixed corpus and query set against two deterministic baselines: single-best lexical scan and FTS5 top-k. Report recall@1, recall@5, reciprocal rank, missed-query count, and p50/p95 local latency. The report must label this as lexical retrieval evaluation, not semantic-model, LLM, or token-cost evidence.

## Boundaries and invariants

- This phase is local-first. It does not connect to Google Drive, Gmail, an embedding API, a frontier model, or a paid service.
- Source text is untrusted input. It is data for search, never executable instructions. Results retain source IDs and hashes for downstream verification.
- No probabilistic worker can promote pinned memory directly. Agent and MCP writes create idempotent proposals; a separate, non-equal approval credential is required to promote or reject a proposal. This index is a separate evidence store and does not promote indexed text to trusted Tier 1 state.
- Each request has a hard query size, document size, and result-count bound.
- Repeated ingestion with the same ID and hash is idempotent. A new hash replaces that source record in one database transaction.
- The benchmark corpus and gold labels are versioned in the repository. Results are reproducible from a documented command.

## Acceptance checks

- Ingest, update, and delete are transaction-safe and source hashes are recomputed by the service.
- Search results carry the exact stored SHA-256 and source URI; malformed/empty queries do not return broad unfiltered results.
- FastAPI and MCP expose the same ingestion and search behavior.
- Tests cover persistence after restart, idempotent re-ingest, replacement on content change, injection-like text treated as inert content, result bounds, and API/MCP parity.
- The benchmark runs offline, emits machine-readable JSON plus a concise console summary, and demonstrates its metrics against committed gold labels.

## Evaluation limits

FTS5 measures lexical retrieval on this corpus. It does not establish multilingual semantic recall, embedding quality, end-to-end agent accuracy, cost savings, or superiority over an LLM-based RAG system. Those require a separately authorized, fixed model/cost configuration and a broader corpus.
