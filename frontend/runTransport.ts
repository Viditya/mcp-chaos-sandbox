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
