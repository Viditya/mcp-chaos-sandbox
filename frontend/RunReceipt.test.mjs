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
