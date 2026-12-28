import { useRef, useState, useSyncExternalStore } from "react";
import { getSavedReceipt, getStopReceipt, isRunEvent, RunReceipt, type RunEvent } from "./RunReceipt";
import { getWorkerEvidence, WorkerEvidence } from "./WorkerEvidence";

import { isRunUuid, loadRunReference, saveRunReference, type RunReference } from "./runReference";
import { createRunNetwork, initialRunNetwork, readSyntheticDeliveryDate, readTrackedRun, RunTransportError, stopTrackedSyntheticRun, withRunDeadline } from "./runTransport";

const initialNetworkSnapshot = () => initialRunNetwork;

export function getRunIdForInspection(response: Pick<Response, "ok" | "status" | "headers">): string | null {
  if (!response.ok && response.status !== 409 && response.status !== 504) return null;
  const id = response.headers.get("X-KALKI-Run-ID");
  return isRunUuid(id) ? id : null;
}

type Run = {
  run_id: string;
  execution: "lease_open" | "result_saved" | "needs_reconciliation" | "stop_recorded" | "expired_before_start";
  delivery: "unknown";
  mode: "synthetic";
  events: RunEvent[];
};
const runExecutions = new Set(["lease_open", "result_saved", "needs_reconciliation", "stop_recorded", "expired_before_start"]);

export function parseTrackedRun(input: unknown, expectedId: string): Run {
  const run = input as Partial<Run> | null;
  if (!run || run.run_id !== expectedId || run.mode !== "synthetic" || !run.execution
    || !runExecutions.has(run.execution) || run.delivery !== "unknown"
    || !Array.isArray(run.events) || !run.events.every(isRunEvent)) {
    throw new Error("Unexpected run status response.");
  }
  const tracked = run as Run;
  const kinds = tracked.events.map(event => event.kind);
  const deadlines = kinds.filter(kind => kind === "execution_deadline_reached").length;
  const expiredCount = kinds.filter(kind => kind === "expired_before_start").length;
  const consistent = tracked.execution === "stop_recorded" ? !!getStopReceipt(tracked)
    : tracked.execution === "result_saved" ? !!getSavedReceipt(tracked)
    : tracked.execution === "expired_before_start"
      ? expiredCount === 1 && deadlines === 0 && !kinds.includes("stop_recorded") && !kinds.includes("result_saved")
        && !kinds.includes("gate_evaluated") && !kinds.includes("worker_started") && !kinds.includes("worker_returned")
    : expiredCount === 0 && !kinds.includes("stop_recorded") && !kinds.includes("result_saved")
      && deadlines <= (tracked.execution === "lease_open" ? 0 : 1);
  if (!consistent) throw new Error("Run evidence is inconsistent. Check this run again.");
  return tracked;
}

export function getRunStatusLabel(run: Pick<Run, "execution" | "events">): string {
  if (run.execution === "result_saved") return getSavedReceipt(run)
    ? "Result saved by server." : "Result save evidence is incomplete. Check this run again.";
  if (run.execution === "stop_recorded") return getStopReceipt(run)
    ? "Stop recorded by server. No result can be saved for this run." : "Stop evidence is incomplete. Check this run again.";
  if (run.execution === "expired_before_start") {
    const expired = run.events.filter(event => event.kind === "expired_before_start");
    const invalid = !run.events.every(isRunEvent) || expired.length !== 1
      || run.events.some(event => event.kind === "result_saved" || event.kind === "stop_recorded"
        || event.kind === "execution_deadline_reached" || event.kind === "gate_evaluated"
        || event.kind === "worker_started" || event.kind === "worker_returned");
    return invalid ? "Execution status unconfirmed. Check this run again."
      : "Run expired before start. No gate or tool execution ran.";
  }
  const deadlines = run.events.filter(event => event.kind === "execution_deadline_reached");
  const conflicting = !run.events.every(isRunEvent)
    || run.events.some(event => event.kind === "result_saved" || event.kind === "stop_recorded"
      || event.kind === "expired_before_start")
    || deadlines.length > (run.execution === "lease_open" ? 0 : 1);
  if (conflicting) return "Execution status unconfirmed. Check this run again.";
  if (run.execution === "lease_open") return "Lease open at last check. This does not confirm a live worker.";
  return deadlines.length === 1
    ? "Server recorded the execution deadline. Needs reconciliation; not proof the worker stopped."
    : "Lease expired at last check with no recorded deadline. Needs reconciliation; worker health unknown.";
}

export function ChaosRunPanel({
  apiBasePath,
  token: sharedToken,
  onTokenChange,
}: {
  apiBasePath: string;
  token?: string;
  onTokenChange?: (value: string) => void;
}) {
  const [initial] = useState(() => {
    try { return { pending: loadRunReference(sessionStorage), unavailable: false }; }
    catch { return { pending: null, unavailable: true }; }
  });
  const [pending, setPending] = useState<RunReference | null>(initial.pending);
  const [overlapId, setOverlapId] = useState("");
  const [lane, setLane] = useState<"interactive" | "async">("interactive");
  const [localToken, setLocalToken] = useState("");
  const token = sharedToken ?? localToken;
  const setToken = (value: string) => {
    if (onTokenChange) onTokenChange(value);
    else setLocalToken(value);
  };
  const [busy, setBusy] = useState(false);
  const [stopPending, setStopPending] = useState(false);
  const statusRef = useRef<HTMLParagraphElement>(null);
  const inFlight = useRef(false);
  const [network] = useState(() => createRunNetwork(() => navigator.onLine === false, () => window));
  const { offline, generation } = useSyncExternalStore(network.subscribe, network.getSnapshot, initialNetworkSnapshot);
  const [observed, setObserved] = useState<{ value: Run; generation: number } | null>(null);
  const run = !offline && observed?.generation === generation ? observed.value : null;
  const [hindiDelivery, setHindiDelivery] = useState(false);
  const [deliveryError, setDeliveryError] = useState(false);
  const [message, setMessage] = useState("");
  const [storageWarning, setStorageWarning] = useState("");
  const receipt = run ? getSavedReceipt(run) : null;
  const stopReceipt = run ? getStopReceipt(run) : null;

  function request<T>(path: string, body: object | undefined, consume: (response: Response) => T | Promise<T>) {
    return withRunDeadline(async signal => {
      let response: Response;
      try {
        response = await fetch(apiBasePath + path, {
          method: body ? "POST" : "GET",
          cache: "no-store",
          headers: { Authorization: "Bearer " + token.trim(), ...(body && { "Content-Type": "application/json" }) },
          signal,
          ...(body && { body: JSON.stringify(body) }),
        });
      } catch {
        throw new RunTransportError("interrupted");
      }
      if (response.status === 401 || response.status === 403) throw new Error("Check your sandbox token.");
      if (response.status === 429 || response.status === 503) {
        const retryAfter = response.headers.get("Retry-After");
        const waitHint = retryAfter && /^\d+$/.test(retryAfter) ? ` Wait at least ${retryAfter}s before retrying.` : "";
        throw new Error(
          (response.status === 429 ? "Retry budget reached (HTTP 429)." : "Ingress capacity reached (HTTP 503).") +
          waitHint + " Nothing retries automatically."
        );
      }
      return consume(response);
    });
  }
  function requireSameConnection(requestGeneration: number) {
    if (!network.isCurrent(requestGeneration)) throw new RunTransportError("interrupted");
  }
  async function inspect(runId: string, requestGeneration: number, stop = false) {
    requireSameConnection(requestGeneration);
    const canonicalId = runId.toLowerCase();
    const target = { apiBasePath, runId: canonicalId, token };
    const result = await (stop ? stopTrackedSyntheticRun : readTrackedRun)(target, async reply => {
      if (reply.status === 401 || reply.status === 403) throw new Error("Check your sandbox token.");
      if (!reply.ok) throw new Error("Saved run status is unavailable. No new run was started.");
      try { return await reply.json(); }
      catch { throw new Error("Unable to read saved run status. Check this run again."); }
    });
    const tracked = parseTrackedRun(result, canonicalId);
    requireSameConnection(requestGeneration);
    setObserved({ value: tracked, generation: requestGeneration });
  }
  async function openExisting(runId: string, stop = false) {
    if (!isRunUuid(runId) || inFlight.current || !network.isCurrent(generation)) return;
    const requestGeneration = generation;
    inFlight.current = true;
    if (stop) {
      // The clicked button disappears. Move focus before removing it.
      statusRef.current?.focus();
      setStopPending(true);
    }
    setBusy(true);
    setMessage("");
    setObserved(null);
    setHindiDelivery(false);
    setDeliveryError(false);
    setOverlapId(runId);
    try {
      await inspect(runId, requestGeneration, stop);
    } catch {
      setMessage(stop
        ? "Stop not confirmed. Open this run again to check server status. Nothing retries automatically."
        : !network.isCurrent(requestGeneration)
          ? "Connection changed. Open the same run again to check status."
          : "Could not open this run. Check the run ID and sandbox token. No new run was started.");
    } finally {
      if (stop) setStopPending(false);
      inFlight.current = false;
      setBusy(false);
    }
  }
  async function checkHindiDelivery(runId: string) {
    if (inFlight.current || !network.isCurrent(generation)) return;
    const requestGeneration = generation;
    inFlight.current = true;
    setBusy(true);
    setHindiDelivery(false);
    setDeliveryError(false);
    try {
      await readSyntheticDeliveryDate({ apiBasePath, runId, token });
      requireSameConnection(requestGeneration);
      setHindiDelivery(true);
    } catch {
      setDeliveryError(true);
    } finally {
      setBusy(false);
      inFlight.current = false;
    }
  }
  async function act(startNew = false) {
    if (inFlight.current || !network.isCurrent(generation)) return;
    const requestGeneration = generation;
    inFlight.current = true;
    setBusy(true);
    setMessage("");
    setObserved(null);
    setHindiDelivery(false);
    setDeliveryError(false);
    try {
      if (!startNew && pending?.runId) {
        await inspect(pending.runId, requestGeneration);
        return;
      }
      const saved = startNew || !pending ? { key: crypto.randomUUID() } : pending;
      try { saveRunReference(sessionStorage, saved); }
      catch { throw new Error("Cannot save the request key in this tab. Nothing was submitted."); }
      setPending(saved);
      const runId = await request("/api/v1/chaos/execute", {
        session_id: saved.key,
        idempotency_key: saved.key,
        intent_query: "KALKI dashboard fixed synthetic fixture v1",
        intent_confidence: 1,
        target_sandbox: "chaos-harness",
        ...(lane === "async" ? { lane } : {}),
      }, getRunIdForInspection);
      if (!runId)
        throw new Error("No run ID confirmed. Use the same request key to check or submit again.");
      const opened = { key: saved.key, runId };
      setPending(opened);
      try { saveRunReference(sessionStorage, opened); }
      catch { setStorageWarning("Run ID could not be saved in this tab. After reload, use the same request key."); }
      await inspect(runId, requestGeneration);
    } catch (error) {
      if (error instanceof RunTransportError) {
        const note = error.reason === "timeout" ? "Browser request timed out." : "Connection interrupted.";
        setMessage(note + " Server run status is unknown. Use the saved reference to check; nothing retries automatically.");
      } else {
        setMessage(error instanceof Error ? error.message : "Run status unavailable. Check the saved reference.");
      }
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  return <section className="ks-card" aria-labelledby="durable-run-title">
    <h2 id="durable-run-title">Tracked synthetic run</h2>
    <p className="ks-note">Runs a fixed fixture through the KALKI backend. No external tools or model calls.</p>
    <div className="ks-run-form">
      <div className="ks-run-row-lane ks-run-actions">
        <label>Run sandbox token<input type="password" autoComplete="off" disabled={busy}
          value={token} onChange={e => {setToken(e.target.value); setObserved(null); setMessage(""); setHindiDelivery(false); setDeliveryError(false);}} /></label>
        <label>Lane<select value={lane} disabled={busy} onChange={e => setLane(e.target.value as "interactive" | "async")}>
          <option value="interactive">interactive</option>
          <option value="async">async</option>
        </select></label>
        <button type="button" disabled={!token.trim() || busy || offline || initial.unavailable}
          onClick={() => void act()}>
          {pending?.runId ? "Check saved run" : pending ? "Retry same fixture" : "Start tracked fixture"}
        </button>
      </div>
      <div className="ks-run-row ks-run-actions">
        <label>Existing run ID<input value={overlapId} disabled={busy} placeholder="Paste run UUID…"
          onChange={e => setOverlapId(e.target.value)} autoComplete="off" /></label>
        <button type="button" className="ks-secondary" disabled={busy || offline || !token.trim() || !isRunUuid(overlapId.trim())}
          onClick={() => void openExisting(overlapId.trim().toLowerCase())}>Open existing run</button>
      </div>
      {((receipt && !storageWarning) || run?.execution === "lease_open") && (
        <div className="ks-actions ks-run-actions">
          {receipt && !storageWarning && <button type="button"
            disabled={busy || offline || !token.trim()} onClick={() => void act(true)}>Start new fixture</button>}
          {run?.execution === "lease_open" && <button type="button" className="ks-secondary" disabled={busy || offline || !token.trim()}
            onClick={() => void openExisting(run.run_id, true)}>Stop synthetic run</button>}
        </div>
      )}
    </div>
    <p ref={statusRef} role="status" aria-live="polite" aria-atomic="true" tabIndex={-1}>
      {offline ? "Browser reports offline. Reconnect to continue; nothing retries automatically." :
        stopPending ? "Stop requested. Waiting for server confirmation." :
        busy ? "Waiting for server. This does not confirm a live run." : message || (run ? getRunStatusLabel(run) :
          generation > 0 && (pending || overlapId) ? "Connection restored. Check the same run before taking another action." : pending ?
          "Saved reference found. Enter the token to check." : initial.unavailable ?
          "Saved references unavailable in this tab. You can still open an existing run by ID." : "No tracked run in this tab.")}
    </p>
    {storageWarning && <p role="alert" className="ks-error">{storageWarning}</p>}
    {(run?.run_id || pending?.runId) && <div className="ks-run-meta"><span>Run ID:</span><code>{run?.run_id || pending?.runId}</code></div>}
    {run && <div className="ks-stack" style={{ marginTop: 12 }}>
      <WorkerEvidence evidence={getWorkerEvidence(run.events)} />
      <RunReceipt receipt={receipt} stopReceipt={stopReceipt} />
      <div className="ks-actions">
        <button lang="hi" type="button" className="ks-secondary" disabled={busy || offline || !token.trim()}
          onClick={() => void checkHindiDelivery(run.run_id)}>डिलीवरी की स्थिति देखें</button>
      </div>
      {hindiDelivery && <p lang="hi" aria-live="polite">तारीख: अज्ञात। इस टेस्ट रन में बाहरी डिलीवरी की रसीद नहीं है।</p>}
      {deliveryError && <p lang="hi" role="alert" className="ks-error">डिलीवरी की स्थिति नहीं पढ़ सके। फिर से जाँचें।</p>}
      <ol>{run.events.filter(event => event.kind !== "worker_started" && event.kind !== "worker_returned").map(event => <li key={event.seq}>{event.kind === "claimed" ? "Claim recorded" :
        event.kind === "gate_evaluated" ? "Synthetic request gate evaluated" :
        event.kind === "execution_deadline_reached" ? "Server execution deadline recorded" :
        event.kind === "expired_before_start" ? "Expired before start (no execution)" :
        event.kind === "stop_recorded" ? "Server stop recorded" :
        event.kind === "result_saved" ? (receipt ? "Result committed" : "Unconfirmed save event") : "Other server event"}
        {" · "}{new Date(event.at * 1000).toLocaleString()}</li>)}</ol>
    </div>}
  </section>;
}
