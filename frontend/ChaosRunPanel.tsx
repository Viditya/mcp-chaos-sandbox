import { useState } from "react";
import { getSavedReceipt, isRunEvent, RunReceipt, type RunEvent } from "./RunReceipt";
import { getWorkerEvidence, WorkerEvidence } from "./WorkerEvidence";

const storageKey = "kalki.chaos.fixture.v1";
const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i;
export function getRunIdForInspection(response: Pick<Response, "ok" | "status" | "headers">): string | null {
  if (!response.ok && response.status !== 409 && response.status !== 504) return null;
  const id = response.headers.get("X-KALKI-Run-ID");
  return id && uuid.test(id) ? id : null;
}

type Pending = { key: string; runId?: string };
type Run = {
  run_id: string;
  execution: "lease_open" | "result_saved" | "needs_reconciliation";
  delivery: "unknown";
  mode: "synthetic";
  events: RunEvent[];
};
function load(): Pending | null {
  const raw = sessionStorage.getItem(storageKey);
  if (raw === null) return null;
  const parsed = JSON.parse(raw);
  if (!parsed || typeof parsed.key !== "string" || !uuid.test(parsed.key) ||
    (parsed.runId !== undefined && (typeof parsed.runId !== "string" || !uuid.test(parsed.runId)))) {
    throw new Error("Invalid saved run reference.");
  }
  return { key: parsed.key, runId: parsed.runId };
}

export function ChaosRunPanel({ apiBasePath }: { apiBasePath: string }) {
  const [initial] = useState(() => {
    try { return { pending: load(), unavailable: false }; }
    catch { return { pending: null, unavailable: true }; }
  });
  const [pending, setPending] = useState(initial.pending);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [run, setRun] = useState<Run | null>(null);
  const [message, setMessage] = useState("");
  const [storageWarning, setStorageWarning] = useState("");
  const receipt = run ? getSavedReceipt(run) : null;
  const labels = {
    lease_open: "Lease open. This does not confirm a live worker.",
    result_saved: receipt ? "Result saved by server." : "Result save evidence is incomplete. Check this run again.",
    needs_reconciliation: "Interrupted or unconfirmed. Needs reconciliation.",
  };

  async function request(path: string, body?: object) {
    return fetch(apiBasePath + path, {
      method: body ? "POST" : "GET",
      cache: "no-store",
      headers: { Authorization: "Bearer " + token.trim(), ...(body && { "Content-Type": "application/json" }) },
      signal: AbortSignal.timeout(10000),
      ...(body && { body: JSON.stringify(body) }),
    });
  }
  async function inspect(runId: string) {
    const response = await request("/api/v1/runs/" + runId);
    if (response.status === 401 || response.status === 403) throw new Error("Check your sandbox token.");
    if (!response.ok) throw new Error("Saved run status is unavailable. No new run was started.");
    const result: Run = await response.json();
    if (!result || result.run_id !== runId || result.mode !== "synthetic" || !Object.prototype.hasOwnProperty.call(labels, result.execution)
      || result.delivery !== "unknown" || !Array.isArray(result.events) || !result.events.every(isRunEvent)) throw new Error("Unexpected run status response.");
    setRun(result);
  }
  async function act(startNew = false) {
    setBusy(true);
    setMessage("");
    setRun(null);
    try {
      if (!startNew && pending?.runId) {
        await inspect(pending.runId);
        return;
      }
      const saved = startNew || !pending ? { key: crypto.randomUUID() } : pending;
      try { sessionStorage.setItem(storageKey, JSON.stringify(saved)); }
      catch { throw new Error("Cannot save the request key in this tab. Nothing was submitted."); }
      setPending(saved);
      const response = await request("/api/v1/chaos/execute", {
        session_id: saved.key,
        idempotency_key: saved.key,
        intent_query: "KALKI dashboard fixed synthetic fixture v1",
        intent_confidence: 1,
        target_sandbox: "chaos-harness",
      });
      if (response.status === 401 || response.status === 403) throw new Error("Check your sandbox token.");
      const runId = getRunIdForInspection(response);
      if (!runId)
        throw new Error("No run ID confirmed. Use the same request key to check or submit again.");
      const opened = { key: saved.key, runId };
      setPending(opened);
      try { sessionStorage.setItem(storageKey, JSON.stringify(opened)); }
      catch { setStorageWarning("Run ID could not be saved in this tab. After reload, use the same request key."); }
      await inspect(runId);
    } catch (error) {
      setMessage(error instanceof Error && error.name === "Error" ? error.message :
        "Connection interrupted. Check the saved run or use the same request key. Nothing is retried automatically.");
    } finally { setBusy(false); }
  }

  return <section aria-labelledby="durable-run-title">
    <h2 id="durable-run-title">Tracked synthetic run</h2>
    <p>Runs a fixed fixture through the KALKI backend. No external tools or model calls.</p>
    <div className="ks-actions">
      <label>Run sandbox token<input type="password" autoComplete="off" disabled={busy}
        value={token} onChange={e => {setToken(e.target.value); setRun(null); setMessage("");}} /></label>
      <button type="button" disabled={!token.trim() || busy || initial.unavailable}
        onClick={() => void act()}>
        {pending?.runId ? "Check saved run" : pending ? "Retry same fixture" : "Start tracked fixture"}
      </button>
      {receipt && !storageWarning && <button type="button"
        disabled={busy || !token.trim()} onClick={() => void act(true)}>Start new fixture</button>}
    </div>
    <p role="status">{initial.unavailable ? "Run references unavailable in this tab. Nothing was submitted." :
      busy ? "Checking server…" : message || (run ? labels[run.execution] : pending ?
        "Saved reference found. Enter the token to check." : "No tracked run in this tab.")}</p>
    {storageWarning && <p role="alert">{storageWarning}</p>}
    {pending?.runId && <p>Run ID: <code style={{ overflowWrap: "anywhere" }}>{pending.runId}</code></p>}
    {run && <>
      <WorkerEvidence evidence={getWorkerEvidence(run.events)} />
      <RunReceipt receipt={receipt} />
      <ol>{run.events.filter(event => event.kind !== "worker_started" && event.kind !== "worker_returned").map(event => <li key={event.seq}>{event.kind === "claimed" ? "Claim recorded" :
        event.kind === "gate_evaluated" ? "Synthetic request gate evaluated" :
        event.kind === "execution_deadline_reached" ? "Server execution deadline recorded" :
        event.kind === "result_saved" ? (receipt ? "Result committed" : "Unconfirmed save event") : "Other server event"}
        {" · "}{new Date(event.at * 1000).toLocaleString()}</li>)}</ol>
    </>}
  </section>;
}
