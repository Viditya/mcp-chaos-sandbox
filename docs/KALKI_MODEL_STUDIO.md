# KALKI Model Studio

Model Studio is a text-only, authenticated workbench in the MCP Chaos Sandbox React app. The original Chaos Monitor is a separate tab. Model Studio has no MCP tool binding, shell execution, autonomous loop, or access to personal memory.

## Run the web app

Requirements: Python 3.12 and Node 20+.

```bash
python3.12 -m venv .venv
. .venv/bin/activate
pip install -r backend/requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
export SANDBOX_BEARER_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. In another terminal that shares the environment, retrieve the token, or print it in the original terminal before starting the server. Enter it in Model Studio. Do not send it to someone or commit it. The browser keeps it in memory only.

1. Select **Simulation**. The default route exercises the real graph with deterministic fixtures, using no provider keys.
2. Check **Local SLM** under **Simulate an outage**, then **Simulate consent for hosted providers**. Run it to see the graph skip local and select free.
3. Also mark the free lane down and enable simulated paid consent to see the paid fallback. Simulation never reserves money.
4. **Check providers & budget** shows enabled live routes and reservations. A missing provider is not silently replaced when a specific route is selected.

For Docker, use the root Dockerfile. Keep the app behind private access and TLS. Existing Docker Compose's named volume persists the budget ledger with the SQLite memory database; do not scale across separate SQLite databases and assume the caps are global. Model Studio is not a multi-tenant/public login surface.

## Local SLM quick start: Qwen2.5-0.5B Instruct

Use the open-weight [official Qwen GGUF](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/blob/main/qwen2.5-0.5b-instruct-q4_k_m.gguf) (Apache 2.0). The Q4_K_M file is about 491 MB and is not bundled. Download it once; inference then runs locally. With [llama.cpp](https://github.com/ggml-org/llama.cpp) installed, serve that file in a second terminal:

```bash
llama-server -m ./qwen2.5-0.5b-instruct-q4_k_m.gguf \
  --alias qwen2.5-0.5b-instruct --host 127.0.0.1 --port 8001 -c 2048
```

Export these in the app's terminal before starting Uvicorn:

```bash
export KALKI_LOCAL_MODEL=qwen2.5-0.5b-instruct
export KALKI_LOCAL_BASE_URL=http://127.0.0.1:8001/v1
```

In Model Studio select **Live providers** and leave hosted consent off. No provider API key or GPU is required for this CPU baseline. It is a general-purpose starter model, not a KALKI-trained or quality-benchmarked one.

## Live setup

| Route | Server configuration | Behavior |
| --- | --- | --- |
| Local | `KALKI_LOCAL_MODEL`, `KALKI_LOCAL_BASE_URL` (default `http://127.0.0.1:8001/v1`), optional `KALKI_LOCAL_API_KEY` | Connect to a trusted OpenAI-compatible Ollama or vLLM endpoint you run. Only literal loopback hosts 127.0.0.1 and ::1 are accepted. A container's loopback refers to that container, not its host. |
| Free hosted | `KALKI_FREE_MODEL` (exact OpenRouter model ID ending in `:free`), `KALKI_FREE_API_KEY` | Explicit remote consent each run. No fallback by request to a different model. Provider quotas still apply. |
| Paid hosted | `KALKI_PAID_MODEL`, `KALKI_PAID_API_KEY`, `KALKI_PAID_ENABLED=1`, and all three positive reservation settings below | OpenAI Chat Completions. Explicit remote and paid consent each run. Off by default. Start with a supported chat model and a separate project/key. |

For the paid lane, amounts are microdollars (1 USD = 1,000,000). Set `KALKI_PAID_RESERVE_USD_MICROS` conservatively based on the selected model's pricing and input/output limits, `KALKI_5H_USD_MICROS` for the rolling five-hour limit and `KALKI_WEEK_USD_MICROS` for the rolling seven-day limit. SQLite atomically admits/reserves each unique paid run ID before dispatch: a retry using the same ID cannot purchase a second call. A timeout may still incur a charge, so it does not release the reservation. This is admission control using operator-configured reserves, **not invoice reconciliation or a provider-side hard cap**. Set independent limits with your provider before enabling real spending. 2,048 character prompts, 256 requested output tokens, one attempt per tier and no SDK retries. Auto advances when the previous lane is unavailable or fails to produce complete text (including a length cutoff). It does not certify that a completed answer is factually correct. A CPU browser smoke test returned the correct result for a simple arithmetic prompt, but this small Qwen baseline missed a Hindi factual question; require language-specific evals before using it for quality routing.

### Observability and evaluations

[LangGraph](https://docs.langchain.com/oss/python/langgraph/overview) owns the route; [LangChain's ChatOpenAI integration](https://docs.langchain.com/oss/python/integrations/chat/openai) provides model adapters. Local run result includes the selected tier, timing and reason for each attempt. No prompts or answers are retained by the Studio persistence layer. Remote model providers have their own privacy policies.

Set `KALKI_OBSERVABILITY=langsmith` with `LANGSMITH_API_KEY` or `KALKI_OBSERVABILITY=langfuse` with `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY`. These are mutually exclusive and default off. They send only the selected tier, attempt timings/statuses and reserved amount for live runs. Ambient LangSmith graph tracing is disabled on this path so it cannot export prompt/answer state. Review the vendor and destination before enabling. No hosted trace is needed to run the app.

```bash
python -m pytest -q backend
```

Tests cover route ordering, fail-closed consent, provider request format with mock transport, budget windows, concurrent reservations, replay protection, metadata output and existing API regressions. No real paid/free API calls are made by the tests. Live provider credentials, provider-side spend limits, and hosted tracing credentials are not required for or exercised by this build. Model training, quality-based routing, and integrating Memory OS into model prompts are separate work.

## Optional local prompt pilot

See [the canary spec and rollback instructions](KALKI_PROMPT_CANARY.md).
The pilot is off by default. Simulation proves assignment, not answer quality.

### Batch 17: enforce local routing and budget boundaries

Baseline `9a3fda7`. Live Local SLM means a literal same-host loopback
address (127.0.0.1 or ::1), not a LAN host or a remote URL labeled local.
Reject other local endpoint configurations without sending a prompt,
and show a typed skip reason. Auto may move to Free only with explicit
hosted consent, and Paid requires both consent flags and a durable
reservation. Consent flags must be JSON booleans, not coercible strings
or numbers. Fixed routes do not fall back.

Capture the budget clock after taking the SQLite write lock. Round integer
reservation timestamps upward, so the five-hour and seven-day windows do
not release budget early when a reservation starts between whole seconds.
The UI reports new reservations, not lifetime billed amounts. Verify with
synthetic transport, a controlled clock, and existing timeout/replay and
concurrency tests. No live provider calls, provider billing changes, canary
changes or rollout. Rollback does not release existing reservations.

### Free-form answers are not evidence

The run response sets `answer_verification` to `not_performed` for every
successful request, including simulation and responses declaring themselves
verified. A model reply is text, not a receipt, a tool result, or a correctness
check. The UI labels answer text accordingly. Provider output is never parsed
for this field. No receipt endpoint, routing, budget, or rollout changes.

### Route checks versus generation attempts

`routing_metrics` reports tiers checked and generation attempts started as
separate counts. A simulated selection or skipped route starts zero
generations. An attempted local generation that times out still counts as
one attempt; an attempt is not a successful reply or proof of network delivery.
Reservations remain a separate admission-control measure, not a provider bill.

### Trace export boundary

The optional LangSmith and Langfuse sinks receive the same explicitly
constructed summary: selected tier, at most one attempt per supported
tier, and the new reservation amount. Each attempt contains only the
tier, a known status (otherwise `unknown`), and numeric duration. Invalid
numeric values are omitted. Unknown attempt keys, provider error text,
prompt, answer, model identifier and request/session IDs are not exported
by this summary. This does not govern provider request bodies or deploy-time
logging. Test with fake sink objects, without hosted credentials or traffic.
