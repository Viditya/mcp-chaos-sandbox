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
  if (run.events.some(event => event.kind === "execution_deadline_reached" || event.kind === "stop_recorded")) return null;
  const saves = run.events.filter(event => event.kind === "result_saved");
  return saves.length === 1 ? saves[0] : null;
}

export function RunReceipt({ receipt }: { receipt: RunEvent | null }) {
  return <dl aria-label="Run receipt">
    <dt>Local result</dt>
    <dd>{receipt ? <>
      <strong>Local save: verified.</strong> Server event #{receipt.seq} ·{" "}
      <time dateTime={new Date(receipt.at * 1000).toISOString()}>
        {new Date(receipt.at * 1000).toLocaleString()}
      </time>
    </> : "Local save: not confirmed."}</dd>
    <dt>External delivery</dt>
    <dd>External delivery: not verified.</dd>
  </dl>;
}
