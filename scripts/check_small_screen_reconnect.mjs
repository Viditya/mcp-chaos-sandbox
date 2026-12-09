// Browser integration check. Requires built frontend, backend deps, and Playwright Chromium.
// Optional: PYTHON_BIN, CHROMIUM_EXECUTABLE or NODE_PATH for a separate Playwright install.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, rm } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
const { chromium } = createRequire(import.meta.url)("playwright");

const root = fileURLToPath(new URL("../", import.meta.url));
const scratch = await mkdtemp(join(tmpdir(), "kalki-browser-reconnect-"));
const token = "synthetic-browser-fixture-token-not-a-secret";
const server = spawn(process.env.PYTHON_BIN || "python", [
  "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", "0", "--no-access-log",
], { cwd: root, env: {
  PATH: process.env.PATH, HOME: scratch, SANDBOX_BEARER_TOKEN: token,
  KALKI_MEMORY_DB: join(scratch, "fixture.sqlite"), KALKI_PAID_ENABLED: "0", KALKI_OBSERVABILITY: "off",
}, stdio: ["ignore", "ignore", "pipe"] });

const origin = new Promise((resolve, reject) => {
  let log = "";
  const timer = setTimeout(() => reject(new Error("Fixture server did not start.")), 16_000);
  server.stderr.on("data", bytes => {
    log += bytes.toString();
    const url = log.match(/Uvicorn running on (http:\/\/127\.0\.0\.1:\d+)/)?.[1];
    if (url) { clearTimeout(timer); resolve(url); }
  });
  server.once("exit", () => { clearTimeout(timer); reject(new Error(log)); });
  server.once("error", error => { clearTimeout(timer); reject(error); });
});

let browser, releaseReply;
try {
  const url = await origin;
  browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE || undefined });
  const context = await browser.newContext({
    viewport: { width: 360, height: 800 }, isMobile: true, hasTouch: true,
  });
  const page = await context.newPage();
  await page.clock.install();
  const POST = "**/api/v1/chaos/execute";
  const GET = "**/api/v1/runs/*";
  const postKeys = [], postRunIds = [];
  const getStatuses = [];
  let firstResponse;
  const firstPosted = new Promise(resolve => { firstResponse = resolve; });
  const holdReply = new Promise(resolve => { releaseReply = resolve; });

  await page.route(POST, async route => {
    postKeys.push(route.request().postDataJSON().idempotency_key);
    const reply = await route.fetch({ maxRetries: 0, timeout: 6000 });
    postRunIds.push(reply.headers()["x-kalki-run-id"]);
    if (postKeys.length === 1) {
      firstResponse(reply.status());
      await holdReply;
      await route.abort().catch(() => {});
    } else {
      await route.fulfill({ response: reply });
    }
  });
  await page.route(GET, async route => {
    const reply = await route.fetch({ maxRetries: 0, timeout: 6000 });
    getStatuses.push(await reply.json());
    if (getStatuses.length === 1) await route.abort("failed");
    else await route.fulfill({ response: reply });
  });

  await page.goto(url);
  const monitor = page.getByRole("button", { name: "Chaos Monitor" });
  await monitor.click();
  const region = page.getByRole("region", { name: "Tracked synthetic run" });
  const input = region.getByLabel("Run sandbox token");
  const status = region.getByRole("status");
  const start = region.getByRole("button", { name: "Start tracked fixture" });
  const action = await start.boundingBox();
  assert.ok(action && action.height >= 44 && action.x >= 0 && action.x + action.width <= 360.5);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 360);

  await input.fill(token);
  await start.click();
  assert.equal(await Promise.race([
    firstPosted, new Promise((_, reject) => {
      const timer = setTimeout(() => reject(new Error("Synthetic POST did not return.")), 6500);
      timer.unref();
    }),
  ]), 200);
  await page.clock.fastForward(10_100);
  await status.filter({ hasText: /Browser request timed out.*Server run status is unknown/ }).waitFor();
  releaseReply();
  assert.equal(postKeys.length, 1);

  await context.setOffline(true);
  await status.filter({ hasText: /Browser reports offline/ }).waitFor();
  assert.equal(await region.getByRole("button", { name: "Retry same fixture" }).isDisabled(), true);
  await context.setOffline(false);
  await status.filter({ hasText: /Browser request timed out/ }).waitFor();
  assert.equal(postKeys.length, 1);

  await page.reload();
  await monitor.click();
  assert.equal(await input.inputValue(), "");
  await input.fill(token);
  await region.getByRole("button", { name: "Retry same fixture" }).click();
  await status.filter({ hasText: /Connection interrupted.*Server run status is unknown/ }).waitFor();
  assert.deepEqual(postKeys, [postKeys[0], postKeys[0]]);
  assert.ok(postRunIds[0]);
  assert.deepEqual(postRunIds, [postRunIds[0], postRunIds[0]]);

  // Reopen again after the failed GET; the known run ID, but not token, must survive.
  await page.reload();
  await monitor.click();
  assert.equal(await input.inputValue(), "");
  await input.fill(token);
  await region.getByRole("button", { name: "Check saved run" }).click();
  await region.getByText("Local save: verified.", { exact: true }).waitFor();
  await region.getByText("External delivery: not verified.", { exact: true }).waitFor();
  assert.equal(postKeys.length, 2);
  assert.equal(getStatuses.length, 2);
  assert.equal(getStatuses[1].events.filter(event => event.kind === "result_saved").length, 1);
  assert.equal(getStatuses[1].delivery, "unknown");
  await region.getByRole("button", { name: "डिलीवरी की स्थिति देखें" }).click();
  await region.getByText("डिलीवरी की पुष्टि नहीं हुई। तारीख: अज्ञात।", { exact: true }).waitFor();
  assert.equal(postKeys.length, 2);
  const second = await browser.newContext({ viewport: { width: 360, height: 760 } });
  const fresh = await second.newPage();
  const freshRequests = [];
  fresh.on("request", request => {
    if (new URL(request.url()).pathname.startsWith("/api/v1/")) {
      freshRequests.push([request.method(), new URL(request.url()).pathname]);
    }
  });
  await fresh.goto(url);
  await fresh.getByRole("button", { name: "Chaos Monitor" }).click();
  const freshRegion = fresh.getByRole("region", { name: "Tracked synthetic run" });
  assert.equal(await freshRegion.getByLabel("Run sandbox token").inputValue(), "");
  await freshRegion.getByLabel("Run sandbox token").fill(token);
  await freshRegion.getByLabel("Existing run ID").fill(postRunIds[0]);
  await freshRegion.getByRole("button", { name: "Open existing run" }).click();
  await freshRegion.getByText("Local save: verified.", { exact: true }).waitFor();
  assert.deepEqual(freshRequests.filter(([,path]) => path.startsWith("/api/v1/runs/")
    || path === "/api/v1/chaos/execute"), [["GET", "/api/v1/runs/" + postRunIds[0]]]);
  await second.close();
  console.log(JSON.stringify({ hindi_delivery: "unknown", second_context_read_only: true, viewport_css_px: 360, tap_target_css_px: action.height, post_attempts: 2,
    get_attempts: 2, durable_result_events: 1, same_run: true, token_persisted: false, delivery: "unknown" }));
} finally {
  releaseReply?.();
  if (browser) await browser.close();
  if (server.exitCode === null && server.signalCode === null && server.pid) {
    const stopped = once(server, "exit");
    server.kill();
    await stopped;
  }
  await rm(scratch, { recursive: true, force: true });
}
