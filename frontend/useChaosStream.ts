import { useCallback, useEffect, useRef, useState } from "react";


export type FaultCategory = "none" | "crash" | "omission" | "value";
export type TriggerStrategy = "single" | "persistent" | "intermittent" | "burst";


export interface TelemetryEventPayload {
  session_id: string;
  call_counter: number;
  fire_counter: number;
  fault_injected: boolean;
  fault_category: FaultCategory;
  strategy: TriggerStrategy;
  http_status: number;
  finish_reason: "stop" | "length" | "tool_calls" | "error" | "fallback_routed";
  token_utilization_ratio: number;
  gatekeeper_action:
    | "proceed"
    | "fallback_low_confidence"
    | "fallback_loop_breaker"
    | "halt_keyword";
  recovered: boolean;
  detail: string;
}


export function useChaosStream(apiBasePath: string, sessionId: string) {
  const [events, setEvents] = useState<TelemetryEventPayload[]>([]);
  const [status, setStatus] = useState<"idle" | "playing" | "complete" | "interrupted">("idle");
  const source = useRef<EventSource | null>(null);

  useEffect(() => () => {
    source.current?.close();
    source.current = null;
  }, [apiBasePath, sessionId]);

  const start = useCallback(() => {
    if (source.current) return;
    setEvents([]);
    setStatus("playing");
    const stream = new EventSource(
      `${apiBasePath}/api/v1/chaos/stream?session_id=${encodeURIComponent(sessionId)}`
    );
    source.current = stream;
    function finish(next: "complete" | "interrupted") {
      if (source.current !== stream) return;
      stream.close();
      source.current = null;
      setStatus(next);
    }
    stream.onmessage = (event) => {
      if (source.current !== stream) return;
      try {
        const sample: TelemetryEventPayload = JSON.parse(event.data);
        setEvents((prev) => [...prev, sample]);
      } catch {
        finish("interrupted");
      }
    };
    stream.addEventListener("demo-complete", () => finish("complete"));
    stream.onerror = () => finish("interrupted");
  }, [apiBasePath, sessionId]);

  return { events, status, start };
}
