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
