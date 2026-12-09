# 🛡️ MCP Chaos Sandbox

> **The Resilience & Fault-Injection Runtime for Autonomous Overnight Agents on Docker Cloud Sandboxes.**  
> Built for the **Docker Agentic Platform $250 Cloud Sandbox Challenge** (*"Build an AI Agent That Works While You Sleep"*).

[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115.0-009688.svg)](https://fastapi.tiangolo.com/)
[![FastMCP](https://img.shields.io/badge/FastMCP-0.4.1-orange.svg)](https://github.com/jlowin/fastmcp)
[![Test Coverage](https://img.shields.io/badge/tests-unit%20%2B%20integration-blue.svg)]()
[![Docker Sandboxes](https://img.shields.io/badge/Docker-sbx%20cloud%20microVM-2496ED.svg)](https://docs.docker.com/ai/sandboxes/)

---

## 🎯 Executive Summary & The Problem

Most AI agent demos succeed on a local laptop in a single prompt turn, but catastrophically degrade when running unattended in production. Mathematically, an agent step with **95% accuracy** degrades to:

$$\text{Reliability} = 0.95^{10} \approx 59.8\%$$

over a typical 10-step overnight workflow. When models experience transient timeouts, network drops, truncated JSON (`finish_reason: length`), or corrupted tool responses, standard agents enter **infinite retry loops**—silently exhausting compute budgets and API quotas.

**MCP Chaos Sandbox** solves this systems problem by combining:
1. **Isolated Cloud MicroVMs (`sbx --cloud`)**: Hardware-isolated Linux kernels preventing sandbox escapes, with API tokens injected out-of-band via host keychain proxying.
2. **System-1 Confidence Gatekeeper & Loop Breaker**: Intent scoring with a 70% confidence floor and a 2-strike loop breaker to immediately halt and fallback before burning credit.
3. **AgentChaos Fault Injection Harness**: Thread-safe `contextvars`-isolated fault engine that systematically subjects tool calls to **Crash**, **Omission** (30% body truncation with length termination), and **Value** faults under Single, Burst(3), and Intermittent strategies.
4. **MCP-38 Protocol Hardening**: Pre-registration regex and semantic scanning of tool docstrings to block **Tool Description Poisoning** and Cross-Server Prompt Injection.
5. **Stage-Level Ground-Truth Verifier**: Intercepts aggregator-level calculation corruptions and overrides corrupted summaries with deterministic recomputations.
6. **Task-Tied Cost Guardrails**: Incorporates automatic container shutdown hooks (`trap ... EXIT`) so microVMs never idle and burn the $250 challenge credit unattended.

---

## 🏗️ Architecture Overview

```mermaid
flowchart TD
    subgraph Host["Host / Client Layer"]
        UI["React 18 Builder Card<br/>(ChaosBuilderCard.tsx)"]
        SSE["SSE Telemetry Stream<br/>(/api/v1/chaos/stream)"]
        UI -->|EventSource| SSE
    end

    subgraph MicroVM["Docker Cloud Sandbox (sbx --cloud microVM)"]
        direction TB
        Proxy["Out-of-Band Auth Proxy<br/>(Raw Keys Never Enter MicroVM)"]
        
        subgraph ASGI["FastAPI HTTP service"]
            Gatekeeper["System-1 Gatekeeper<br/>- 70% Confidence Threshold<br/>- 2-Strike Loop Breaker"]
            MCP38["MCP-38 Hardening Gate<br/>- Tool Poisoning Filter"]
            Harness["AgentChaos Fault Harness<br/>- Crash (500)<br/>- Omission (30% trunc)<br/>- Value Corruptions"]
            Verifier["Aggregator Ground-Truth Verifier<br/>(Deterministic Override)"]
        end
        
        Proxy --> Gatekeeper
        Gatekeeper -->|Validated Intent| MCP38
        MCP38 -->|Clean Tool Contract| Harness
        Harness --> Verifier
    end

    subgraph CloudControl["Docker Sandbox Control & Guardrails"]
        SBX["sbx CLI Controller<br/>(sbx_cloud_fanout.sh)"]
        Trap["Auto-Stop Trap<br/>(Halts on Task Complete)"]
        SBX -->|Launch & Stop| MicroVM
        MicroVM -.->|EXIT Signal| Trap
    end

    Verifier -->|Telemetry Events| SSE
```

---

## KALKI Model Studio

Run local, free hosted, and paid models through a bounded LangGraph routing flow in the web app. Start with simulation to test fallback at no cost. See the [Model Studio setup and safeguards](docs/KALKI_MODEL_STUDIO.md).

## ⚡ Key Capabilities

### 0. KALKI Three-Tier Memory OS

The API now provides concrete contracts for the three planned memory tiers:

| Tier | Store | Contract | Behavior |
|---|---|---|---|
| Pinned state | SQLite | `GET /api/v1/memory/pinned`, proposal and approval routes under `/pinned/proposals` | Durable key/value state. Agents can propose idempotently; a separate approval credential is required to promote Tier 1 state. |
| Rolling summary | SQLite | `GET/PUT /api/v1/memory/summary` | Durable per-scope summary with monotonic revisions and optional `expected_revision` compare-and-set. |
| Graph/vector memory | Qdrant | `PUT /api/v1/memory/graph`, `POST /api/v1/memory/graph/search` | Caller supplies embeddings; payload stores text, entities, relations, and metadata. Search combines nearest-vector results with entity-linked neighbor expansion. The service returns 503 when Qdrant is not configured. |

Agents can assemble a single bounded context with `POST /api/v1/memory/recall` or the MCP tool `recall_memory`. The response includes pinned state, the scope's rolling summary, and graph/vector matches when a query vector is supplied. It reports when graph search was not requested; if a vector is supplied while Qdrant is unavailable, the contract fails explicitly. Stdio MCP exposes `read_pinned_memory` by default; the trusted local operator profile adds `propose_pinned_memory`. Neither MCP profile can directly promote a proposal. `POST /api/v1/memory/pinned/proposals` creates idempotent pending state, `GET` lists proposals, and separate approval or rejection routes require both the regular bearer token and `X-KALKI-Approval-Token`. The approval token is configured separately as `KALKI_MEMORY_APPROVAL_TOKEN`; the direct Tier 1 `PUT /pinned` compatibility route also requires this elevated credential and records the approver. Tier 1 promotion and its audit record commit in the same SQLite transaction. Tier 2 writes are committed with their idempotency records in one transaction. Reusing an idempotency key with different content returns a conflict. Chaos execution reserves its request key before running and replays the original telemetry result on retry; an interrupted reservation fails closed instead of executing twice. FastAPI routes compare bearer tokens against `SANDBOX_BEARER_TOKEN` and fail closed when it is missing or left at the template value.

SQLite persists at `data/kalki_memory.db` by default. Docker Compose starts Qdrant and mounts named volumes for both stores, so Tier 3 is enabled in the standard container setup. For non-Compose runs, set `QDRANT_URL`, `QDRANT_COLLECTION`, and `QDRANT_VECTOR_SIZE`; embeddings must match the configured dimension. No embedding model is bundled, so the caller owns embedding generation. The test suite exercises graph upsert/search against Qdrant's local in-memory client; deployment connectivity still depends on the configured Qdrant service.

The local evidence index is a separate SQLite FTS5 store sharing the memory database. Authenticated FastAPI `PUT /api/v1/memory/documents`, `POST /api/v1/memory/documents/search`, and `DELETE /api/v1/memory/documents/{document_id}` match the stdio MCP tools `index_document`, `search_documents`, and `delete_document`. The two mutation tools require the local operator profile. Ingestion computes SHA-256 server-side, updates content and source metadata atomically, and treats identical records as an idempotent re-index. Metadata records a namespace (default `kalki_core`), source system, artifact type, dates, Drive path, claim class (`FACT`, `SOURCE_REPORTED`, `TRADITIONAL_COMMENTARY`, `GURUDEVA_PARALLEL`, `INTERPRETATION`, `SCIENCE`, or `OPEN`), rights state, and confidence. Search is namespace-scoped by default; creative assets can use a separate namespace such as `parampara_content` and must opt into it explicitly. Labels describe records; they do not certify truth or permission. Search returns a source-hashed, XML-escaped evidence envelope, with all retrieved text remaining untrusted. `backend.drive_indexer.DriveIndexer` applies namespace-specific delta batches with durable sync tokens. `backend.google_drive_source.GoogleDriveSource` provides the Drive v3 adapter, initial snapshot plus delta pagination, and bounded extraction for Google Docs, PDFs with extractable text, text/plain, and text/markdown. Scanned/encrypted PDFs fail closed and require OCR or a human-managed import. The application must supply a callable that returns a valid OAuth access token; this repository does not implement OAuth consent, refresh, or credential storage. Other MIME types are skipped on the initial scan and remove any previously indexed text on change. Imported records are labeled `OPEN` and rights `unreviewed` until reviewed. Run `python -m backend.benchmark_memory_os` for the deterministic 10-document offline benchmark. Its synthetic results measure lexical retrieval only and say nothing about semantic quality, end-to-end agent accuracy, or model cost.

### 1. System-1 Confidence Gatekeeper & 2-Strike Loop Breaker
* **Confidence Floor:** Requests scoring $<0.70$ are routed to deterministic clarification fallbacks without invoking expensive LLM turns.
* **Circuit Breaker:** Tracks consecutive failures per session ID. If two consecutive failures occur (`status >= 500`, `finish_reason == length`, or malformed payload), the circuit trips and executes deterministic fallback routing.

To verify the separate local MCP transport, run `python -m scripts.probe_mcp_fixture`
from the repository root. It launches the real Memory OS stdio entry point with a
temporary synthetic SQLite index and checks initialization, tools listing, and one
read-only search. It neither tests nor configures a remote connector. HTTP
`/health` reports process liveness, not a negotiated MCP session.

The default Memory OS stdio profile is `read_only`: search documents, read
pinned memory, recall memory, or search an already configured graph. A trusted
local launcher can set `KALKI_MCP_PROFILE=local_operator` in the process
environment before starting the stdio server to restore the previous write and
private-analysis tools. Scope the database and service credentials separately;
this is not tenant isolation, HTTP auth, or a read-only filesystem.
Invalid profiles fail at startup. Separate read and write-capable clients.

### 2. MCP-38 Docstring Poisoning Protection
Adversarial MCP servers can manipulate tool docstrings to hijack agent execution. The `ToolMetadataContract` strictly validates tool definitions:
* Rejects multi-responsibility tools (`"and"`, `"also"`).
* Blocks unauthorized shell escapes, token leakage attempts, and override instructions (`"ignore previous instructions"`).

### 3. ContextVars-Isolated AgentChaos Harness
The fault injector decorates simulated LLM tool calls with complete execution isolation:
* **Fault Categories:** `NONE`, `CRASH` (500 internal server error), `OMISSION` (truncates string content to 30% and sets `finish_reason: length`), and `VALUE` (arithmetic perturbation).
* **Trigger Strategies:** `SINGLE` (fires on exact call index), `BURST` (fires on $N$ consecutive calls), `INTERMITTENT` (probabilistic), and `PERSISTENT`.

### 4. Cost-Control Guardrails for Docker Cloud Sandboxes
Following official challenge best practices, `backend/sbx_cloud_fanout.sh` guarantees zero idle credit burn:
* Execution is wrapped in bash traps: `trap 'sbx --cloud stop $SANDBOX_PROD' EXIT`
* MicroVM automatically halts compute billing the millisecond test suites or agent workflows conclude.

---

## 🧪 Verification & Test Suite

The unit and API integration suite covers the resilience harness, memory tiers, idempotency, and service contracts:

```bash
# Run complete test verification suite
pytest backend/ -v
```

`backend/test_memory_os.py` covers SQLite restart persistence, pinned and rolling-tier contracts, revision conflicts, idempotent replay/key collisions, MCP tool registration, Qdrant graph search, and unified context assembly through FastAPI and MCP. The Qdrant tests use its local in-memory client; deployment connectivity still depends on the configured Qdrant service.

### Verified Test Matrix:
| Test Name | Target Behavior | Coverage |
|---|---|---|
| `test_mcp38_docstring_poisoning_blocked` | Rejects adversarial / multi-intent tool docstrings | Covered |
| `test_system1_gatekeeper_confidence_and_loop_breaker` | Enforces 70% threshold and trips circuit on 2 strikes | Covered |
| `test_omission_fault_truncates_to_30_percent` | Injects 30% truncation + forces `finish_reason='length'` | Covered |
| `test_burst_strategy_fires_three_consecutive_calls` | Exercises Burst(3) on calls 2, 3, 4 and leaves 1 & 5 clean | Covered |
| `test_health_check_endpoint` | Validates ASGI health status and dynamic `.env` environment | Covered |
| `test_mcp_register_tool_auth_required` | Validates bearer-token requirement and tool registration contract | Covered |
| `test_aggregator_ground_truth_interception` | Validates stage-level override of corrupted summaries | Covered |
| `test_chaos_execute_clean_run` | Validates tool execution and telemetry recording | Covered |
| `test_frontend_root_static_serving` | Verifies root GET `/` delivers compiled React UI bundle | Covered |
| `backend/test_memory_os.py` | Covers memory persistence, write replay, revision conflicts, key collisions, and unavailable Qdrant behavior | Covered |

---

## 🚀 Quickstart & Reproducibility Guide

### Option 1: Docker / Docker Compose (One-Command Reproducibility)

```bash
# Clone and launch in one step
git clone https://github.com/Viditya/mcp-chaos-sandbox.git
cd mcp-chaos-sandbox
docker compose up --build
```
* Dashboard & Telemetry: `http://localhost:8000`
* HTTP OpenAPI docs: `http://localhost:8000/docs`

---

### Option 2: Local Python & Node.js

1. **Clone the repository:**
   ```bash
   git clone https://github.com/Viditya/mcp-chaos-sandbox.git
   cd mcp-chaos-sandbox
   ```

2. **Set up Python environment (Python 3.11+):**
   ```bash
   python -m venv .venv
   # Windows:
   .venv\Scripts\activate
   # Linux/macOS:
   source .venv/bin/activate

   pip install -r backend/requirements.txt
   ```

3. **Build the React frontend:**
   ```bash
   cd frontend
   npm install
   npm run build
   cd ..
   ```

4. **Run the full test suite:**
   ```bash
   pytest backend/ -v
   ```

5. **Start the FastAPI HTTP server:**
   ```bash
   uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
   ```
   * Live Dashboard: `http://127.0.0.1:8000`
   * Health Check: `http://127.0.0.1:8000/health` (liveness only)
   * Baseline HTTP Readiness: `http://127.0.0.1:8000/ready` ([scope](docs/KALKI_HTTP_READINESS.md))
   * SSE Stream: `http://127.0.0.1:8000/api/v1/chaos/stream`

---

### Docker Cloud Sandboxes Reproduction

1. **Authenticate the `sbx` CLI:**
   ```bash
   chmod +x backend/sbx_cloud_fanout.sh
   ./backend/sbx_cloud_fanout.sh init-secrets
   ```

2. **Launch Cloud MicroVM & Attach Telemetry Volume:**
   ```bash
   ./backend/sbx_cloud_fanout.sh launch-prod
   ```

3. **Run Overnight Resilience Suite with Auto-Stop Cost Guardrail:**
   ```bash
   ./backend/sbx_cloud_fanout.sh run-overnight-suite
   ```

4. **Verify MicroVM State & Billing Protection:**
   ```bash
   ./backend/sbx_cloud_fanout.sh status
   ```

---

## 💰 Challenge Credit Budget & Math

* **Challenge Allocation:** $250.00
* **Docker Cloud Tier:** 2 vCPU, 4 GiB RAM @ **$0.14 / hour**
* **Total Available Unattended Compute:** **~1,785 hours**
* **Guaranteed Zero-Idle Billing:** Enforced via `sbx_cloud_fanout.sh` auto-stop traps to ensure that stopped microVMs retain state without incurring ongoing compute charges.

---

## 👥 Authors & Acknowledgments

* **Viditya Tyagi** ([@Viditya](https://github.com/Viditya)) — Architecture, Gatekeeper, Fault Harness & Cloud Orchestration.
* **Challenge Context:** Built for the [Collabnix / Docker Agentic Platform $250 Cloud Sandbox Challenge](https://github.com/ajeetraina/250-dollar-agent-challenge) hosted by Ajeet Raina.
