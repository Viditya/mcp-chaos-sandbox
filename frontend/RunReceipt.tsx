export type RunEvent = { seq: number; kind: string; at: number };
type RunEvidence = { execution: string; events: RunEvent[] };

export function isRunEvent(event: unknown): event is RunEvent {
  if (!event || typeof event !== "object") return false;
  const value = event as Partial<RunEvent>;
  return typeof value.seq === "number" && Number.isSafeInteger(value.seq) && value.seq > 0
    && typeof value.kind === "string" && typeof value.at === "number" && value.at > 0
    && Number.isFinite(new Date(value.at * 1000).getTime());
}

export function getSavedReceipt(run: RunEvidence): RunEvent | null {
  if (run.execution !== "result_saved" || !run.events.every(isRunEvent)) return null;
  if (run.events.some(event => event.kind === "execution_deadline_reached" || event.kind === "stop_recorded" || event.kind === "expired_before_start")) return null;
  const saves = run.events.filter(event => event.kind === "result_saved");
  return saves.length === 1 ? saves[0] : null;
}

export function getStopReceipt(run: RunEvidence): RunEvent | null {
  if (run.execution !== "stop_recorded" || !run.events.every(isRunEvent)) return null;
  if (run.events.some(event => event.kind === "execution_deadline_reached" || event.kind === "result_saved" || event.kind === "expired_before_start")) return null;
  const stops = run.events.filter(event => event.kind === "stop_recorded");
  return stops.length === 1 ? stops[0] : null;
}

export function RunReceipt({ receipt, stopReceipt = null }: { receipt: RunEvent | null; stopReceipt?: RunEvent | null }) {
  const saved = stopReceipt ? null : receipt;
  const stopped = receipt ? null : stopReceipt;
  return <dl aria-label="Run receipt">
    {stopped && <>
      <dt>Stop</dt>
      <dd><strong>Stop recorded by server.</strong> Server event #{stopped.seq} ·{" "}
        <time dateTime={new Date(stopped.at * 1000).toISOString()}>
          {new Date(stopped.at * 1000).toLocaleString()}
        </time>
      </dd>
    </>}
    <dt>Local result</dt>
    <dd>{saved ? <>
      <strong>Local save: verified.</strong> Server event #{saved.seq} ·{" "}
      <time dateTime={new Date(saved.at * 1000).toISOString()}>
        {new Date(saved.at * 1000).toLocaleString()}
      </time>
    </> : stopped ? "No result can be saved for this run." : "Local save: not confirmed."}</dd>
    <dt>External delivery</dt>
    <dd>External delivery: not verified.</dd>
  </dl>;
}
