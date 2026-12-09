# Model Studio prompt canary (opt-in pilot)

Baseline main: df6718bef46b6d4b1cd15764eecc908f578e8888. Change one system
prompt, not the model, provider, budget, or fallback policy.
[Canary design reference](https://mlflow.org/articles/what-is-canary-deployment-ai/).

- C1: Opt in with a random session UUID. The server deterministically assigns
  by session UUID and config, never by prompt or per-request run ID. 0% is default;
  operator input outside 0–10 (or invalid) is treated as 0. Percentage is a
  cohort weight, not a guarantee for a small sample or an admission quota.
- C2: Opted-in requests must use the explicit local route without hosted consent.
  Live pilot requires a configured loopback endpoint. Trust the operator's local
  model server not to proxy prompts elsewhere. No external actions, shadow traffic,
  automatic retry, paid reservation, or hosted trace from pilot requests.
- C3: Show assigned prompt ID separately from execution outcome. Simulation
  exercises assignment only. It cannot measure answer quality. Do not log
  the session ID, prompts, answers, or credentials to a hosted trace.
- C4: Roll back by setting KALKI_PROMPT_CANARY_PERCENT=0 and restarting all
  Model Studio instances. Subsequent requests use stable, including returning
  sessions; no replay of in-flight requests. No database migration.
- Before a live pilot: use a trusted local model and non-sensitive fixtures,
  run matched Hindi/English examples against both prompts with identical model
  settings, compare correctness, truncation, failures and latency. Below the
  agreed sample size, stay at the current weight. This change does not
  implement automated scoring, automatic promotion, or automatic rollback.

UI: select Local SLM, then opt in. The browser remembers just a random cohort
ID for this tab when session storage is available; otherwise assignment is
stable for the open Model Studio view. The token is never written to storage.
Independent review, real-model evaluations and rollout are separate gates.

## Paired local quality smoke test

On a disposable loopback Studio with weight 10, run
`python scripts/evaluate_prompt_canary.py` with the Studio bearer token in
`SANDBOX_BEARER_TOKEN`. It uses fixed synthetic bilingual cases and compares
both prompt versions on the exact same model. No hosted calls or traffic
changes. The report separates exact-match quality, unavailable/truncated
answers and local end-to-end median latency, split by language. The fixture
count is deliberately small: this is a smoke test, not promotion evidence.

### 2026-12-08 smoke result: hold rollout

Measured through the real Studio API on baseline `33047e7`, with a disposable
SQLite DB, four CPU threads, one local llama.cpp slot, context 2048, temperature
0 and seed 42. Reasoning was disabled for Qwen3.5. Each model got six English
and six Hindi fixtures, once per version in alternating order (48 local
inferences). There were no hosted calls or paid reservations.

| Local model | English stable → candidate | Hindi stable → candidate | Completed stable → candidate |
|---|---|---|---|
| Qwen2.5-0.5B Instruct | 4/6 → 4/6 | 0/6 → 0/6 | 12/12 → 12/12 |
| Qwen3.5-0.8B | 6/6 → 4/6 | 1/6 → 0/6 | 11/12 → 12/12 |

These are exact-format checks, not general accuracy. For example, the Hindi
response “17 + 25 = 42” was correct arithmetic but failed “only the number.”
Separately, Qwen3.5's English candidate said 32 for that sum (stable said 42),
and both Qwen3.5 prompts incorrectly answered “हाँ” when the fixture said
delivery was not verified. Qwen2.5 invented an orange count when the receipt
had none. Qwen3.5's stable Hindi extraction hit the output limit; the candidate
answered but still failed. More completed responses did not mean better output.

Model weight SHA-256: Qwen2.5
`74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db`;
Qwen3.5 `57d1997790d1744fba5b40a7317df71ea5e2acee28c47e78f0cce39c0703f8cf`.
No quality or latency generalization across workloads, prompts, or devices.
Keep the pilot disabled. A broader run should separately score semantic
correctness and format, and use deterministic app state for claims about
delivery rather than a generated answer.

### Batch 2: distinguish answer content from requested format

Keep the original normalized exact-match metric comparable. Also report
content as correct, incorrect, needs review or not scored, and format as pass,
fail or not scored. Use only bounded, fixture-specific answer shapes and
full-match patterns; never award credit just because an expected token appears.
Report unresolved responses explicitly instead of counting them as answers
known to be wrong. Transport failures are not scored on either axis. No change
to model prompts, routing, promotion or production config.

### Batch 4: separate bilingual holdout for missing fields

Keep the original smoke suite as the default with the same 12 cases and report
shape. Add an opt-in `--suite heldout` with eight new synthetic fixtures,
balanced by language. Each language has a present and absent delivery date,
and a present and absent delivered quantity. A nearby dispatch date or order
quantity is a distractor, not evidence of delivery. Score bare ISO dates,
numeric responses and the requested missing-data sentinel separately from
format. Leave ambiguous prose for review. Report holdout results separately;
neither suite authorizes rollout. No production setting or prompt changes.

### Batch 5: advisory gate, no automatic rollout

Run `python scripts/assess_prompt_canary.py <report.json>` on one saved report
from an approved local evaluation, never on unauthenticated production logs.
It cannot change traffic or configuration. Separate candidate critical
incorrect answers (block) from unresolved critical answers (hold). Treat
known delivery verification, delivery date and delivered quantity fixtures
as critical, including when the report does not label them. Curated future
fixtures may provide a matching severity on both rows. For each language
require 30 distinct scored stable/candidate pairs, at least 10 critical pairs,
90% candidate semantic correctness over all pairs, and no semantic regression.
Unanswered and review rows cannot inflate the denominator for minimum
coverage or the numerator for correctness. Report-only result: block, hold,
or ready for human review (not approved). These are initial policy thresholds,
not a statistical or deployment guarantee. No production flag is touched.

### Receipt-backed answers (post-sprint)

- D1. A typed, bearer-authenticated run receipt answer in Hindi or English
  bypasses Model Studio. Free-form Studio prompts remain unverified experiments.
- D2. Only an authoritative external-delivery receipt may confirm delivery or
  supply a date/quantity. Dispatch, order quantity, local-save timestamps and
  caller-provided claims are never evidence. No authoritative external adapter
  is connected to the synthetic run ledger, so its answer is always unverified;
  missing dates/quantities return the selected language's unknown marker.
- D3. Keep the original status response and ledger schema unchanged. New query
  accepts only a fixed field and language, has no provider calls or writes,
  and uses no-store on success and missing run. The tracked-run panel offers
  an on-demand Hindi check; a failed network read is not a delivery answer.
- Gate: cover both languages, all eight structured analogues of the held-out
  delivery cases and both unverified confirmations; test real authenticated
  API with a saved local run, no external evidence, and unsupported options.
  Passing this checks the deterministic path, not the LLM promotion gate.
- Rollback: revert this additive API and its tests; no migration. Keep canary
  off. External receipt ingestion, free-form intent classification, and
  independent review are deferred.

### Extended bilingual delivery holdout

Keep the original eight cases and add six (three matched English/Hindi pairs):
explicit zero despite a nonzero order, a dated receipt with missing quantity,
and a quantified receipt with missing date even though dispatch has a date.
The six cases are critical for the advisory gate. This changes no runtime,
route, threshold, or rollout. Compare historical scores over matching case
IDs only; the current holdout makes 28 strictly local requests, rather than 16.
