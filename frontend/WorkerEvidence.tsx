import { isRunEvent, type RunEvent } from "./RunReceipt";

type Evidence =
  | { kind: "none" | "invalid" }
  | { kind: "started"; started: RunEvent }
  | { kind: "returned"; started: RunEvent; returned: RunEvent };

const known = new Set(["claimed", "gate_evaluated", "worker_started", "worker_returned", "result_saved"]);
const terminalKinds = new Set(["execution_deadline_reached", "stop_recorded", "expired_before_start"]);
const workerPrefix = ["claimed", "gate_evaluated", "worker_started", "worker_returned"];

// The status endpoint returns an already ordered run history. Never sort,
// repair, or fill missing milestones using the execution or lease state.
export function getWorkerEvidence(events: readonly unknown[]): Evidence {
  let previousSeq = 0;
  let terminalSeq: number | null = null;
  let expiredBeforeStart = false;
  const milestones = new Map<string, RunEvent>();
  for (const event of events) {
    if (!isRunEvent(event) || event.seq <= previousSeq) return { kind: "invalid" };
    previousSeq = event.seq;
    if (terminalKinds.has(event.kind)) {
      if (terminalSeq === null) terminalSeq = event.seq;
      if (event.kind === "expired_before_start") expiredBeforeStart = true;
      continue;
    }
    if (!known.has(event.kind)) continue;
    if (milestones.has(event.kind)) return { kind: "invalid" };
    milestones.set(event.kind, event);
  }

  const started = milestones.get("worker_started");
  const returned = milestones.get("worker_returned");
  if (!started && !returned) return { kind: "none" };
  if (expiredBeforeStart) return { kind: "invalid" };
  if (terminalSeq !== null && ((started && terminalSeq < started.seq) || (returned && terminalSeq < returned.seq))) {
    return { kind: "invalid" };
  }

  const expected = workerPrefix.slice(0, returned ? 4 : 3);
  if (returned && milestones.has("result_saved")) expected.push("result_saved");
  const observed = [...milestones.keys()];
  if (!started || observed.length !== expected.length || observed.some((kind, index) => kind !== expected[index])) {
    return { kind: "invalid" };
  }

  return returned ? { kind: "returned", started, returned } : { kind: "started", started };
}

function Milestone({ event, label }: { event: RunEvent; label: string }) {
  const timestamp = new Date(event.at * 1000);
  return <li>{label}. Server event #{event.seq} ·{" "}
    <time dateTime={timestamp.toISOString()}>{timestamp.toLocaleString()}</time>
  </li>;
}

export function WorkerEvidence({ evidence }: { evidence: Evidence }) {
  const summary = {
    none: "No worker milestones recorded.",
    invalid: "Worker evidence not confirmed.",
    started: "Worker entry recorded; return not recorded.",
    returned: "Worker return recorded.",
  }[evidence.kind];
  return <section aria-labelledby="worker-evidence-heading">
    <h3 id="worker-evidence-heading">Synthetic worker evidence</h3>
    <p>{summary} This is not a live worker status.</p>
    {(evidence.kind === "started" || evidence.kind === "returned") && <ol>
      <Milestone event={evidence.started} label="Entry recorded" />
      {evidence.kind === "returned" && <Milestone event={evidence.returned} label="Return recorded" />}
    </ol>}
  </section>;
}
