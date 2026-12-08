const storageKey = "kalki.chaos.fixture.v1";
const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i;

export type RunReference = { key: string; runId?: string };
type TabStorage = Pick<Storage, "getItem" | "setItem">;

export function isRunUuid(value: unknown): value is string {
  return typeof value === "string" && uuid.test(value);
}

function canonicalReference(input: unknown): RunReference {
  if (!input || typeof input !== "object" || Array.isArray(input)) {
    throw new Error("Invalid saved run reference.");
  }
  const { key, runId } = input as Partial<RunReference>;
  if (!isRunUuid(key) || (runId !== undefined && !isRunUuid(runId))) {
    throw new Error("Invalid saved run reference.");
  }
  // No arbitrary fields can cross the persistence boundary.
  return runId === undefined ? { key } : { key, runId };
}

export function loadRunReference(storage: TabStorage): RunReference | null {
  const raw = storage.getItem(storageKey);
  if (raw === null) return null;
  const reference = canonicalReference(JSON.parse(raw));
  const clean = JSON.stringify(reference);
  if (raw !== clean) storage.setItem(storageKey, clean);
  return reference;
}

export function saveRunReference(storage: TabStorage, reference: RunReference): void {
  storage.setItem(storageKey, JSON.stringify(canonicalReference(reference)));
}
