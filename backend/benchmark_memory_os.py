"""Offline lexical benchmark; no model calls, network, or external corpus."""
from __future__ import annotations

import json
import statistics
import tempfile
import time
from pathlib import Path

from backend.knowledge_index import LocalKnowledgeIndex


def summarize(ranks: list[int | None], latencies: list[float]) -> dict:
    ordered = sorted(latencies)
    percentile = lambda p: ordered[min(len(ordered) - 1, int((len(ordered) - 1) * p))] * 1000
    return {
        "recall_at_1": sum(r == 1 for r in ranks) / len(ranks),
        "recall_at_5": sum(r is not None and r <= 5 for r in ranks) / len(ranks),
        "mean_reciprocal_rank": statistics.mean(0 if r is None else 1 / r for r in ranks),
        "missed_queries": sum(r is None for r in ranks),
        "latency_ms_p50": percentile(0.50),
        "latency_ms_p95": percentile(0.95),
    }


def main() -> None:
    fixture = json.loads((Path(__file__).parent / "fixtures/memory_benchmark.json").read_text())
    with tempfile.TemporaryDirectory() as directory:
        index = LocalKnowledgeIndex(Path(directory) / "benchmark.db")
        for doc in fixture["documents"]:
            index.index(doc["id"], doc["uri"], doc["text"])
        baseline_ranks, fts_ranks, baseline_times, fts_times = [], [], [], []
        docs = fixture["documents"]
        for item in fixture["queries"]:
            relevant = set(item["relevant"])
            terms = set(item["query"].lower().split())
            start = time.perf_counter()
            lexical = sorted(docs, key=lambda d: (-sum(term in d["text"].lower() for term in terms), d["id"]))
            baseline_times.append(time.perf_counter() - start)
            bpos = next((i + 1 for i, d in enumerate(lexical) if d["id"] in relevant and any(t in d["text"].lower() for t in terms)), None)
            baseline_ranks.append(bpos)
            start = time.perf_counter()
            fts = index.search(item["query"], limit=5)
            fts_times.append(time.perf_counter() - start)
            fpos = next((i + 1 for i, d in enumerate(fts) if d["document_id"] in relevant), None)
            fts_ranks.append(fpos)
        report = {
            "scope": "synthetic fixed corpus; lexical retrieval only; no semantic or model quality claims",
            "documents": len(docs), "queries": len(fixture["queries"]),
            "single_best_lexical_scan": summarize(baseline_ranks, baseline_times),
            "sqlite_fts5_top5": summarize(fts_ranks, fts_times),
        }
        print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
