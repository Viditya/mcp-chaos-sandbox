import { isRunUuid } from "./runReference";

export class RunTransportError extends Error {
  constructor(readonly reason: "timeout" | "interrupted") {
    super(reason);
  }
}

export async function withRunDeadline<T>(
  operation: (signal: AbortSignal) => Promise<T>, timeoutMs = 10_000,
): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const result = await operation(controller.signal);
    if (controller.signal.aborted) throw new RunTransportError("timeout");
    return result;
  } catch (error) {
    if (controller.signal.aborted) throw new RunTransportError("timeout");
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

type RunTarget = { apiBasePath: string; runId: string; token: string };
type RunFetch = typeof fetch;

function runResource({ apiBasePath, runId }: RunTarget): string {
  if (!isRunUuid(runId)) throw new Error("Invalid run ID.");
  return apiBasePath + "/api/v1/runs/" + runId.toLowerCase();
}

function trackedRequest<T>(
  url: string, init: RequestInit, consume: (response: Response) => T | Promise<T>,
  fetcher: RunFetch, timeoutMs: number,
): Promise<T> {
  return withRunDeadline(async signal => {
    let response: Response;
    try { response = await fetcher(url, { ...init, signal }); }
    catch { throw new RunTransportError("interrupted"); }
    return consume(response);
  }, timeoutMs);
}

export async function readTrackedRun<T>(
  target: RunTarget, consume: (response: Response) => T | Promise<T>,
  fetcher: RunFetch = fetch, timeoutMs = 10_000,
): Promise<T> {
  // Opening a known run has no execution capability and carries no fixture key.
  return trackedRequest(runResource(target), {
    method: "GET", cache: "no-store", redirect: "error",
    headers: { Authorization: "Bearer " + target.token.trim() },
  }, consume, fetcher, timeoutMs);
}

export async function stopTrackedSyntheticRun<T>(
  target: RunTarget, consume: (response: Response) => T | Promise<T>,
  fetcher: RunFetch = fetch, timeoutMs = 10_000,
): Promise<T> {
  return trackedRequest(runResource(target) + "/stop", {
    method: "POST", cache: "no-store", redirect: "error", body: "{}",
    headers: { Authorization: "Bearer " + target.token.trim(), "Content-Type": "application/json" },
  }, consume, fetcher, timeoutMs);
}


export const initialRunNetwork = { offline: false, generation: 0 };
export function createRunNetwork(readOffline: () => boolean, getTarget: () => EventTarget) {
  let snapshot = initialRunNetwork;
  function update(offline: boolean) {
    if (offline !== snapshot.offline) {
      snapshot = { offline, generation: snapshot.generation + Number(offline) };
    }
  }
  function getSnapshot() {
    update(readOffline());
    return snapshot;
  }
  function subscribe(notify: () => void) {
    const target = getTarget();
    // An offline→online pair can arrive before React renders either event.
    const lost = () => { update(true); notify(); };
    const restored = () => { update(false); notify(); };
    target.addEventListener("offline", lost);
    target.addEventListener("online", restored);
    return () => {
      target.removeEventListener("offline", lost);
      target.removeEventListener("online", restored);
    };
  }
  function isCurrent(generation: number) {
    const current = getSnapshot();
    return !current.offline && current.generation === generation;
  }
  return { getSnapshot, subscribe, isCurrent };
}

// This route reports the limits of a synthetic run, never an external receipt.
export function readSyntheticDeliveryDate(
  target: RunTarget, fetcher: RunFetch = fetch, timeoutMs = 10_000,
): Promise<void> {
  const url = runResource(target) + "/delivery-answer?lang=hi&field=date";
  return trackedRequest(url, {
    method: "GET", cache: "no-store", redirect: "error",
    headers: { Authorization: "Bearer " + target.token.trim() },
  }, async response => {
    if (!response.ok) throw new Error("Delivery answer unavailable.");
    const value = await response.json();
    if (!value || value.run_id !== target.runId.toLowerCase() || value.field !== "date"
      || value.lang !== "hi" || value.delivery !== "unknown" || value.answer !== "अज्ञात"
      || value.reason !== "synthetic_no_external_receipt")
      throw new Error("Unexpected delivery evidence.");
  }, fetcher, timeoutMs);
}
