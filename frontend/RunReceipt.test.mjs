import { after, test } from "node:test";
import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const vite = await createServer({ configFile: false, server: { middlewareMode: true, hmr: false, watch: null } });
after(() => vite.close());
const { getSavedReceipt, RunReceipt } = await vite.ssrLoadModule("/RunReceipt.tsx");
const saved = { seq: 2, kind: "result_saved", at: 1760000000 };
const claim = { seq: 1, kind: "claimed", at: 1759999999 };
const run = { execution: "result_saved", events: [claim, saved] };
const render = value => renderToStaticMarkup(createElement(RunReceipt, { receipt: getSavedReceipt(value) }));

test("server result and save event yield a local receipt, not a delivery confirmation", () => {
  assert.equal(getSavedReceipt(run), saved);
  const html = render(run);
  assert.match(html, /Local save: verified/);
  assert.match(html, /Server event #2/);
  assert.match(html, /External delivery: not verified/);
});

test("no evidence, lease, interrupted execution or duplicate evidence cannot show verified", () => {
  for (const input of [
    { ...run, events: [claim] },
    { ...run, execution: "lease_open" },
    { ...run, execution: "needs_reconciliation" },
    { ...run, events: [saved, { ...saved, seq: 3 }] },
    { ...run, events: [{ ...saved, at: Infinity }] },
    { ...run, events: [{ ...saved, seq: 0 }] },
    { ...run, events: [{ ...claim, text: "result_saved" }], answer: "Delivery verified" },
  ]) {
    assert.equal(getSavedReceipt(input), null);
    const html = render(input);
    assert.match(html, /Local save: not confirmed/);
    assert.doesNotMatch(html, /Local save: verified/);
    assert.match(html, /External delivery: not verified/);
  }
});

const { getWorkerEvidence, WorkerEvidence } = await vite.ssrLoadModule("/WorkerEvidence.tsx");
const gate = { seq: 4, kind: "gate_evaluated", at: claim.at + 1 };
const started = { seq: 8, kind: "worker_started", at: claim.at + 2 };
const returned = { seq: 9, kind: "worker_returned", at: claim.at + 2 };
const savedAfterRun = { ...saved, seq: 12 };
const renderWorker = events =>
  renderToStaticMarkup(createElement(WorkerEvidence, { evidence: getWorkerEvidence(events) }));

test("renders only confirmed worker milestones, with accessible timestamps", () => {
  assert.match(renderWorker([claim, gate, savedAfterRun]), /No worker milestones recorded/);
  const startHtml = renderWorker([claim, gate, started]);
  assert.match(startHtml, /Worker entry recorded; return not recorded/);
  assert.match(startHtml, /Server event #8/);
  assert.match(startHtml, /<time datetime=/i);
  const returnedWithoutCommit = [claim, gate, started, returned];
  const html = renderWorker(returnedWithoutCommit);
  assert.match(html, /Worker return recorded/);
  assert.match(html, /Server event #9/);
  assert.match(html, /not a live worker status/);
  assert.doesNotMatch(html, /verified|saved|success/i);
  assert.equal(getSavedReceipt({ execution: "needs_reconciliation", events: returnedWithoutCommit }), null);
  assert.equal(getSavedReceipt({ execution: "result_saved", events: [...returnedWithoutCommit, savedAfterRun] }), savedAfterRun);
});

test("worker milestones fail closed for contradictory or malformed histories", () => {
  for (const events of [
    [claim, gate, returned],
    [claim, started, returned],
    [gate, started, returned],
    [claim, gate, started, { ...returned, seq: started.seq }],
    [claim, gate, started, { ...started, seq: 9 }],
    [claim, gate, started, returned, { ...returned, seq: 10 }],
    [claim, gate, returned, started],
    [claim, gate, started, { ...returned, at: Infinity }],
    [claim, gate, started, { ...saved, seq: 12 }, { ...returned, seq: 13 }],
    [claim, gate, started, savedAfterRun],
  ]) {
    const html = renderWorker(events);
    assert.match(html, /Worker evidence not confirmed/);
    assert.doesNotMatch(html, /Worker (entry|return) recorded/);
  }
  assert.doesNotMatch(renderWorker([claim, gate, { ...returned, kind: "WORKER_RETURNED" }]), /Worker return recorded/);
});

test("sequence, not the wall clock, orders evidence and tolerates unknown later events", () => {
  const input = [claim, gate, started, { ...returned, at: started.at - 1 }, { ...returned, seq: 14, kind: "future_event" }];
  assert.match(renderWorker(input), /Worker return recorded/);
  assert.doesNotMatch(renderWorker(input), /future_event/);
});

test("a 504 only provides a handle to inspect; it does not provide a save receipt", async () => {
  const { getRunIdForInspection } = await vite.ssrLoadModule("/ChaosRunPanel.tsx");
  const id = "a11e4ccd-cc12-4bfa-8032-2433f6c91042";
  const reply = (status, value) => new Response(null, { status, ...(value && {
    headers: { "X-KALKI-Run-ID": value },
  }) });
  assert.equal(getRunIdForInspection(reply(504, id)), id);
  assert.equal(getRunIdForInspection(reply(504)), null);
  assert.equal(getRunIdForInspection(reply(504, "invalid")), null);
  assert.equal(getRunIdForInspection(reply(503, id)), null);
  const deadline = { seq: 3, kind: "execution_deadline_reached", at: saved.at + 5 };
  assert.equal(getSavedReceipt({ execution: "needs_reconciliation", events: [claim, deadline] }), null);
  assert.equal(getSavedReceipt({ ...run, events: [claim, saved, deadline] }), null);
});

test("resume storage keeps only the request and run IDs and scrubs extra fields", async () => {
  const { loadRunReference, saveRunReference } = await vite.ssrLoadModule("/runReference.ts");
  const key = "a11e4ccd-cc12-4bfa-8032-2433f6c91042";
  const runId = "dbaec6b2-bda2-4fbe-a136-342d9562f719";
  const expected = { key, runId };
  const withExtras = { ...expected, token: "synthetic-token", prompt: "synthetic-private-text" };
  let raw = JSON.stringify(withExtras);
  const storage = { getItem: () => raw, setItem: (_, value) => { raw = value; } };
  assert.deepEqual(loadRunReference(storage), expected);
  assert.equal(raw, JSON.stringify(expected));
  saveRunReference(storage, withExtras);
  assert.equal(raw, JSON.stringify(expected));
  raw = JSON.stringify({ key, runId: "invalid", token: "synthetic-token" });
  assert.throws(() => loadRunReference(storage), /Invalid saved run reference/);
  raw = JSON.stringify(withExtras);
  assert.throws(() => loadRunReference({
    getItem: () => raw, setItem: () => { throw new Error("Storage blocked"); },
  }), /Storage blocked/);
});

test("the browser watchdog aborts slow transport and does not start another operation", async () => {
  const { withRunDeadline } = await vite.ssrLoadModule("/runTransport.ts");
  let invocations = 0;
  await assert.rejects(withRunDeadline(signal => new Promise((resolve, reject) => {
    invocations++;
    signal.addEventListener("abort", () => reject(new Error("transport aborted")), { once: true });
  }), 8), { reason: "timeout" });
  assert.equal(invocations, 1);
  assert.equal(await withRunDeadline(async () => "done", 100), "done");
});

test("opening a known run issues one GET and cannot submit a fixture or Stop", async () => {
  const { readTrackedRun, stopTrackedSyntheticRun } = await vite.ssrLoadModule("/runTransport.ts");
  const runId = "dbaec6b2-bda2-4fbe-a136-342d9562f719";
  const target = { apiBasePath: "/sandbox", runId: runId.toUpperCase(), token: " synthetic-auth ",
    key: "must-not-be-sent", body: { unexpected: true } };
  const requests = [];
  const fetcher = async (url, init) => {
    requests.push({ url, ...init });
    return Response.json({ run_id: runId });
  };
  const decode = response => response.json();
  const url = "/sandbox/api/v1/runs/" + runId;
  assert.deepEqual(await readTrackedRun(target, decode, fetcher), { run_id: runId });
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, url);
  assert.equal(requests[0].method, "GET");
  assert.equal(requests[0].body, undefined);
  assert.equal(requests[0].cache, "no-store");
  assert.equal(requests[0].redirect, "error");
  assert.deepEqual(requests[0].headers, { Authorization: "Bearer synthetic-auth" });
  await stopTrackedSyntheticRun(target, decode, fetcher);
  assert.deepEqual(requests.map(r => [r.method, r.url, r.body]), [
    ["GET", url, undefined], ["POST", url + "/stop", "{}"],
  ]);
});

test("failed, offline, or timed-out reads never fall back to POST or retry", async () => {
  const { readTrackedRun } = await vite.ssrLoadModule("/runTransport.ts");
  const target = { apiBasePath: "", runId: "dbaec6b2-bda2-4fbe-a136-342d9562f719", token: "test" };
  const consume = response => {
    if (!response.ok) throw new Error("Read rejected");
    return response.json();
  };
  for (const status of [403, 404, 409, 500]) {
    const calls = [];
    await assert.rejects(readTrackedRun(target, consume, async (_, init) => {
      calls.push(init.method);
      return new Response(null, { status });
    }), /Read rejected/);
    assert.deepEqual(calls, ["GET"]);
  }
  const calls = [];
  const interrupted = async (_, init) => { calls.push(init.method); throw new TypeError("offline"); };
  await assert.rejects(readTrackedRun(target, consume, interrupted), { reason: "interrupted" });
  await assert.rejects(readTrackedRun({ ...target, runId: "../execute" }, consume, interrupted), /Invalid run ID/);
  await assert.rejects(readTrackedRun(target, consume, async (_, init) => {
    calls.push(init.method);
    return new Promise((_, reject) => init.signal.addEventListener("abort", reject, { once: true }));
  }, 10), { reason: "timeout" });
  await assert.rejects(readTrackedRun(target, consume, async (_, init) => {
    calls.push(init.method);
    const body = new ReadableStream({
      start(controller) {
        init.signal.addEventListener("abort", () => controller.error(new DOMException("Aborted", "AbortError")));
      },
    });
    return new Response(body);
  }, 10), { reason: "timeout" });
  assert.deepEqual(calls, ["GET", "GET", "GET"]);
});

test("offline then online invalidates the previous observation even before a render", async () => {
  const { createRunNetwork } = await vite.ssrLoadModule("/runTransport.ts");
  const target = new EventTarget();
  let offline = false, notifications = 0;
  const network = createRunNetwork(() => offline, () => target);
  const first = network.getSnapshot();
  const dispose = network.subscribe(() => notifications++);
  offline = true;
  target.dispatchEvent(new Event("offline"));
  offline = false;
  target.dispatchEvent(new Event("online"));
  assert.equal(notifications, 2);
  assert.equal(network.getSnapshot().offline, false);
  assert.equal(network.isCurrent(first.generation), false);
  const restored = network.getSnapshot();
  assert.equal(network.isCurrent(restored.generation), true);
  assert.equal(network.getSnapshot(), restored);
  dispose();
  target.dispatchEvent(new Event("offline"));
  assert.equal(notifications, 2);
});

test("a reply spanning a connection loss needs a fresh explicit read", async () => {
  const { createRunNetwork, readTrackedRun } = await vite.ssrLoadModule("/runTransport.ts");
  let offline = false;
  const target = new EventTarget();
  const network = createRunNetwork(() => offline, () => target);
  const dispose = network.subscribe(() => {});
  const generation = network.getSnapshot().generation;
  let release;
  const calls = [];
  const fetcher = (_url, req) => {
    calls.push(req.method);
    return calls.length === 1 ? new Promise(resolve => { release = resolve; }) : Promise.resolve(new Response("{}"));
  };
  const ref = { apiBasePath: "", runId: "a11e4ccd-cc12-4bfa-8032-2433f6c91042", token: "fixture" };
  const consume = response => response.json();
  const pending = readTrackedRun(ref, consume, fetcher);
  offline = true;
  target.dispatchEvent(new Event("offline"));
  assert.equal(network.isCurrent(generation), false);
  offline = false;
  target.dispatchEvent(new Event("online"));
  release(new Response("{}"));
  await pending;
  assert.equal(network.isCurrent(generation), false);
  assert.deepEqual(calls, ["GET"]);
  const current = network.getSnapshot().generation;
  await readTrackedRun(ref, consume, fetcher);
  assert.equal(network.isCurrent(current), true);
  assert.deepEqual(calls, ["GET", "GET"]);
  dispose();
});

test("Stop receipt exposes a timestamp without claiming a saved result or external delivery", async () => {
  const { getStopReceipt } = await vite.ssrLoadModule("/RunReceipt.tsx");
  const stop = { ...saved, kind: "stop_recorded" };
  const stopped = { execution: "stop_recorded", events: [claim, stop] };
  assert.equal(getStopReceipt(stopped), stop);
  const html = renderToStaticMarkup(createElement(RunReceipt, { receipt: null, stopReceipt: getStopReceipt(stopped) }));
  assert.match(html, /Stop recorded by server/);
  assert.match(html, /<time dateTime=/i);
  assert.match(html, /No result can be saved for this run/);
  assert.match(html, /External delivery: not verified/);
  assert.doesNotMatch(html, /Local save: verified/);
  for (const input of [
    { ...stopped, execution: "lease_open" },
    { ...stopped, events: [claim] },
    { ...stopped, events: [claim, stop, { ...stop, seq: 3 }] },
    { ...stopped, events: [claim, stop, { ...saved, seq: 3 }] },
    { ...stopped, events: [claim, stop, { ...saved, seq: 3, kind: "execution_deadline_reached" }] },
    { ...stopped, events: [claim, { ...stop, at: NaN }] },
  ]) {
    assert.equal(getStopReceipt(input), null);
  }
});

test("run panel renders a persistent focusable live status", async () => {
  const { ChaosRunPanel } = await vite.ssrLoadModule("/ChaosRunPanel.tsx");
  const html = renderToStaticMarkup(createElement(ChaosRunPanel, { apiBasePath: "" }));
  assert.match(html, /<p role="status" aria-live="polite" aria-atomic="true" tabindex="-1">/i);
  assert.match(html, /You can still open an existing run by ID/);
  assert.match(html, /Open existing run/);
});

test("delivery-date read binds unknown to the exact run and explicit absence of external evidence", async () => {
  const { readSyntheticDeliveryDate } = await vite.ssrLoadModule("/runTransport.ts");
  const ref = { apiBasePath: "/sandbox", runId: "a11e4ccd-cc12-4bfa-8032-2433f6c91042", token: " fixture " };
  const receipt = { run_id: ref.runId, field: "date", lang: "hi", delivery: "unknown",
    reason: "synthetic_no_external_receipt", answer: "अज्ञात" };
  const calls = [];
  const fetcher = (value, status = 200) => async (url, init) => {
    calls.push({ url, method: init.method, cache: init.cache, redirect: init.redirect, body: init.body,
      headers: init.headers });
    return Response.json(value, { status });
  };
  await readSyntheticDeliveryDate(ref, fetcher(receipt));
  assert.deepEqual(calls, [{ url: "/sandbox/api/v1/runs/" + ref.runId + "/delivery-answer?lang=hi&field=date",
    method: "GET", cache: "no-store", redirect: "error", body: undefined,
    headers: { Authorization: "Bearer fixture" } }]);
  for (const wrong of [{ reason: undefined }, { run_id: "different-run" }, { field: "verified" },
    { lang: "en" }, { delivery: "verified" }, { answer: "2026-04-09" }]) {
    await assert.rejects(readSyntheticDeliveryDate(ref, fetcher({ ...receipt, ...wrong })), /Unexpected delivery evidence/);
  }
  await assert.rejects(readSyntheticDeliveryDate(ref, fetcher(receipt, 403)), /Delivery answer unavailable/);
  assert.equal(calls.length, 8); // one GET per attempt, no fallback
});

test("run status distinguishes the execution window from worker health", async () => {
  const { getRunStatusLabel } = await vite.ssrLoadModule("/ChaosRunPanel.tsx");
  const deadline = { seq: 10, kind: "execution_deadline_reached", at: started.at + 2 };
  const events = [claim, gate, started];
  const state = (execution, events) => getRunStatusLabel({ execution, events });
  assert.match(state("lease_open", events), /Lease open at last check/);
  assert.match(state("lease_open", events), /does not confirm a live worker/);
  assert.match(state("needs_reconciliation", events), /Lease expired at last check/);
  assert.match(state("needs_reconciliation", [...events, returned]), /Lease expired at last check/);
  assert.match(state("needs_reconciliation", [claim, gate]), /Lease expired at last check/);
  assert.match(state("needs_reconciliation", [...events, deadline]), /Server recorded the execution deadline/);
  for (const inconsistent of [
    [...events, deadline, { ...deadline, seq: 11 }],
    [...events, { ...deadline, at: Infinity }],
    [...events, savedAfterRun],
    [...events, { ...deadline, kind: "stop_recorded" }],
  ]) {
    assert.match(state("needs_reconciliation", inconsistent), /Execution status unconfirmed/);
  }
  assert.match(state("lease_open", [...events, deadline]), /Execution status unconfirmed/);
  assert.match(state("needs_reconciliation", [...events, deadline]), /not proof the worker stopped/);
});

test("dashboard rejects terminal evidence that contradicts authenticated run status", async () => {
  const { parseTrackedRun } = await vite.ssrLoadModule("/ChaosRunPanel.tsx");
  const id = "a11e4ccd-cc12-4bfa-8032-2433f6c91042";
  const base = { run_id: id, mode: "synthetic", delivery: "unknown", events: [claim] };
  const deadline = { seq: 3, kind: "execution_deadline_reached", at: saved.at + 1 };
  const stop = { ...deadline, kind: "stop_recorded" };
  for (const [execution, events] of [
    ["lease_open", [claim]],
    ["needs_reconciliation", [claim]],
    ["needs_reconciliation", [claim, deadline]],
    ["stop_recorded", [claim, stop]],
    ["result_saved", [claim, saved]],
  ]) {
    const response = { ...base, execution, events };
    assert.equal(parseTrackedRun(response, id), response);
  }
  for (const [execution, events] of [
    ["lease_open", [claim, deadline]], ["lease_open", [claim, saved]],
    ["needs_reconciliation", [claim, saved]], ["needs_reconciliation", [claim, stop]],
    ["needs_reconciliation", [claim, deadline, { ...deadline, seq: 4 }]],
    ["result_saved", [claim]], ["result_saved", [claim, saved, deadline]],
    ["stop_recorded", [claim]], ["stop_recorded", [claim, stop, deadline]],
  ]) {
    assert.throws(() => parseTrackedRun({ ...base, execution, events }, id), /inconsistent/i);
  }
  const open = { ...base, execution: "lease_open" };
  assert.throws(() => parseTrackedRun(open, "different-run"), /Unexpected run status response/);
  assert.throws(() => parseTrackedRun({ ...open, delivery: "verified" }, id), /Unexpected run status response/);
});

test("expired_before_start is accepted only without gate, worker, save, deadline, or stop evidence", async () => {
  const { parseTrackedRun, getRunStatusLabel } = await vite.ssrLoadModule("/ChaosRunPanel.tsx");
  const id = "33333333-3333-4333-8333-333333333333";
  const claim = { seq: 1, kind: "claimed", at: 1 };
  const expired = { seq: 2, kind: "expired_before_start", at: 2 };
  const base = { run_id: id, execution: "expired_before_start", delivery: "unknown", mode: "synthetic" };

  const valid = parseTrackedRun({ ...base, events: [claim, expired] }, id);
  assert.match(getRunStatusLabel(valid), /expired before start/i);
  assert.match(getRunStatusLabel(valid), /No gate or tool execution ran/i);

  for (const events of [
    [claim],
    [claim, expired, { seq: 3, kind: "expired_before_start", at: 3 }],
    [claim, { seq: 2, kind: "gate_evaluated", at: 2 }, { seq: 3, kind: "expired_before_start", at: 3 }],
    [claim, expired, { seq: 3, kind: "worker_started", at: 3 }],
    [claim, expired, { seq: 3, kind: "worker_returned", at: 3 }],
    [claim, expired, { seq: 3, kind: "result_saved", at: 3 }],
    [claim, expired, { seq: 3, kind: "stop_recorded", at: 3 }],
    [claim, expired, { seq: 3, kind: "execution_deadline_reached", at: 3 }],
  ]) {
    assert.throws(() => parseTrackedRun({ ...base, events }, id), /inconsistent/i);
  }
  assert.throws(
    () => parseTrackedRun({ ...base, execution: "lease_open", events: [claim, expired] }, id),
    /inconsistent/i,
  );
  assert.match(getRunStatusLabel({ execution: "expired_before_start", events: [claim, expired, { seq: 3, kind: "worker_returned", at: 3 }] }), /unconfirmed/i);
  const { getStopReceipt } = await vite.ssrLoadModule("/RunReceipt.tsx");
  assert.equal(getSavedReceipt({ execution: "result_saved", events: [claim, savedAfterRun, { ...expired, seq: 15 }] }), null);
  assert.equal(getStopReceipt({ execution: "stop_recorded", events: [claim, { seq: 3, kind: "stop_recorded", at: 3 }, { ...expired, seq: 4 }] }), null);
  assert.equal(getWorkerEvidence([claim, gate, { seq: 5, kind: "stop_recorded", at: 5 }, { ...started, seq: 6 }]).kind, "invalid");
  assert.equal(getWorkerEvidence([claim, gate, { ...expired, seq: 5 }, { ...started, seq: 6 }]).kind, "invalid");
  assert.equal(getWorkerEvidence([claim, gate, started, { seq: 9, kind: "execution_deadline_reached", at: 9 }, { ...returned, seq: 10 }]).kind, "invalid");
});
