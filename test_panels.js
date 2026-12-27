"use strict";
// Regression tests for PR #15 review: a slow response for one client must never
// replace the panel (or CSV export) of a client selected later.
const test = require("node:test");
const assert = require("node:assert");
const { makePanelLoader, resetPanels, makeDailyLoader } = require("./static/panels.js");

function deferredApi() {
  const pending = [];
  const api = url => new Promise((resolve, reject) => pending.push({ url, resolve, reject }));
  return { api, pending };
}
const body = client => ({ clients: [{ client_id: client, variants: [client + "-row"] }] });
const flush = () => new Promise(r => setImmediate(r));

for (const key of ["shopify", "ssk", "calculated"]) {
  test(`${key}: out-of-order responses after a client switch keep the selected client`, async () => {
    const state = { client: "muravai", panelRequests: {} };
    const { api, pending } = deferredApi();
    let renders = 0;
    const load = makePanelLoader(state, api, key, "/api/x", () => renders++);
    load();                                   // Muravai request
    state.client = "puravita";
    resetPanels(state, [key]);                // what the client dropdown does
    load();                                   // PuraVita request
    pending[1].resolve(body("puravita"));     // PuraVita answers first...
    await flush();
    pending[0].resolve(body("muravai"));      // ...Muravai answers last
    await flush();
    assert.deepStrictEqual(state[key].map(c => c.client_id), ["puravita"]);
    assert.strictEqual(renders, 1);
    assert.match(pending[0].url, /client_id=muravai$/);
  });
}

test("a stale failure does not overwrite newer data", async () => {
  const state = { client: "muravai", panelRequests: {} };
  const { api, pending } = deferredApi();
  const load = makePanelLoader(state, api, "shopify", "/api/x", () => {});
  load();
  load();                                     // repeat refresh, same client
  pending[1].resolve(body("muravai"));
  await flush();
  pending[0].reject(new Error("timeout"));
  await flush();
  assert.strictEqual(state.shopifyError, null);
  assert.deepStrictEqual(state.shopify.map(c => c.client_id), ["muravai"]);
});

test("rows for another client in a response are dropped", async () => {
  const state = { client: "muravai", panelRequests: {} };
  const load = makePanelLoader(state, async () => ({
    clients: [{ client_id: "muravai" }, { client_id: "onset" }] }), "ssk", "/api/x", () => {});
  await load();
  assert.deepStrictEqual(state.ssk.map(c => c.client_id), ["muravai"]);
});

test("switching clients clears old data immediately", () => {
  const state = { client: "puravita", panelRequests: {}, shopify: [{ client_id: "muravai" }], shopifyError: "x" };
  resetPanels(state, ["shopify"]);
  assert.strictEqual(state.shopify, null);
  assert.strictEqual(state.shopifyError, null);
});

test("daily check: polls while running, then shows the result", async () => {
  const state = { client: "muravai", panelRequests: {} };
  const answers = [{ status: "running", orders_read: 25 }, { status: "done", result: { client_id: "muravai", rows: [] } }];
  const urls = [];
  const check = makeDailyLoader(state, async url => { urls.push(url); return answers.shift(); }, () => {}, async () => {});
  await check("2026-09-01");
  assert.strictEqual(state.daily.status, "done");
  assert.strictEqual(urls.length, 2);
  assert.match(urls[0], /client_id=muravai&date=2026-09-01$/);
});

test("daily check: a client switch stops polling and drops the old answer", async () => {
  const state = { client: "muravai", panelRequests: {} };
  const { api, pending } = deferredApi();
  const check = makeDailyLoader(state, api, () => {}, async () => {});
  const run = check("2026-09-01");
  state.client = "puravita";
  resetPanels(state, ["daily"]);
  pending[0].resolve({ status: "done", result: { client_id: "muravai", rows: [] } });
  await run;
  assert.strictEqual(state.daily, null);
  assert.strictEqual(pending.length, 1);
});

test("daily check: a result for another client is never shown", async () => {
  const state = { client: "muravai", panelRequests: {} };
  const check = makeDailyLoader(state, async () => ({ status: "done", result: { client_id: "puravita" } }), () => {}, async () => {});
  await check("2026-09-01");
  assert.strictEqual(state.daily.status, "failed");
  assert.strictEqual(state.daily.result, undefined);
});

// #111 step 1A: a withheld balance is a dash on the page, never 0, and says what is proven.
const fs = require("node:fs");
const vm = require("node:vm");
function page(names, globals) {
  const source = fs.readFileSync(require("node:path").join(__dirname, "static/workspace.js"), "utf8");
  const code = names.map(name => {
    const start = source.search(new RegExp(`^(async )?function ${name}\\(`, "m"));
    return source.slice(start, source.indexOf("\n}\n", start) + 2);
  }).join("\n");
  const cells = {};
  const $ = id => cells[id] = cells[id] || { innerHTML: "", textContent: "", hidden: false };
  const context = vm.createContext({ $, esc: v => String(v ?? ""), clientName: c => c, date: v => String(v), clearTimeout() {}, setTimeout() {}, ...globals });
  vm.runInContext(code, context);
  return { context, cells };
}
const through = d => ({ date: d, moment: "end of day" });
const numbers = html => [...html.matchAll(/<td>(?:<strong>)?([^<]*)/g)].map(m => m[1]);
const balance = change => ({ sku: "S1", label: "", basis: "APPROVED", status: "INCOMPLETE", reasons: ["No rows for 09/05"], notes: [],
  baseline: { quantity: 100, date: "2026-09-03", timing: "after_processing", approved_by: "A" }, calculated: null, usage: null,
  receipts: null, adjustments: null, calculated_through: null, required_through: through("2026-09-06"), proven_through: through("2026-09-04"), ...change });
const calculatedPage = clients => {
  const { context, cells } = page(["renderCalculated"], { state: { calculated: clients } });
  context.renderCalculated();
  return cells;
};

test("a withheld balance shows dashes, the reason and both dates", () => {
  const html = calculatedPage([{ client_id: "c", skus: [balance({})] }])["calculated-rows"].innerHTML;
  assert.deepStrictEqual(numbers(html).slice(1), ["100", "—", "—", "—", "—"]);
  for (const text of ["INCOMPLETE", "No rows for 09/05", "2026-09-06", "2026-09-04"]) assert.ok(html.includes(text), text);
  assert.ok(calculatedPage([{ client_id: "c", skus: [balance({ proven_through: null })] }])["calculated-rows"].innerHTML.includes("unknown"));
});

test("a real zero is shown as 0 with the day it covers", () => {
  const row = balance({ calculated: 0, usage: 100, receipts: 0, adjustments: 0, status: "REVIEW", calculated_through: through("2026-09-06") });
  const html = calculatedPage([{ client_id: "c", skus: [row] }])["calculated-rows"].innerHTML;
  assert.deepStrictEqual(numbers(html).slice(1), ["100", "100", "0", "0", "0"]);
  assert.ok(html.includes("through 2026-09-06 (end of day)"));
});

test("a source that failed shows an incomplete row, not an empty table", () => {
  const cells = calculatedPage([{ client_id: "c", error_code: "unavailable", error: "No answer.", status: "INCOMPLETE" }]);
  assert.ok(cells["calculated-rows"].innerHTML.includes("INCOMPLETE") && cells["calculated-rows"].innerHTML.includes("—"));
  assert.ok(cells["calculated-error"].innerHTML.includes("No answer."));
});

test("the evidence view shows a dash and the proven day for a withheld balance", async () => {
  const off = { state: "UNAVAILABLE", reason: "off" };
  const row = { sku: "S1", label: "", sheet: off, ssk: off, issues: [], count_known: true, incoming_note: "", physical_on_hand: { reason: "" },
    calculated: { state: "PROVISIONAL_CALCULATION", value: null, ledger_status: "INCOMPLETE", basis: "APPROVED", data_through: "2026-09-07",
      calculated_through: null, required_through: through("2026-09-06"), proven_through: through("2026-09-04"), read_at: "now" } };
  const { context, cells } = page(["loadEvidence"], { state: { client: "c" }, api: async () => ({ skus: [row], sources: {} }) });
  await context.loadEvidence();
  const html = cells["evidence-rows"].innerHTML;
  assert.ok(/<td>—<small>/.test(html) && html.includes("2026-09-04") && html.includes("2026-09-06"), html);
  assert.ok(!html.includes("2026-09-07"), "the newest sales day must not look like the covered day");
});

test("the evidence view keeps the needed and proven days when a whole source failed", async () => {
  const off = { state: "UNAVAILABLE", reason: "off" };
  const calculated = { ...off, reason: "Google did not answer.", value: null, ledger_status: "INCOMPLETE", required_through: through("2026-09-06"), proven_through: null };
  const row = { sku: "S1", label: "", sheet: off, ssk: off, issues: [], count_known: false, incoming_note: "", physical_on_hand: { reason: "" }, calculated };
  const { context, cells } = page(["loadEvidence"], { state: { client: "c" }, api: async () => ({ skus: [row], sources: {} }) });
  await context.loadEvidence();
  const cell = cells["evidence-rows"].innerHTML.split("<td>")[5];
  for (const text of ["—", "Incomplete", "Google did not answer.", "needed through 2026-09-06 (end of day)", "proven through unknown"]) assert.ok(cell.includes(text), text + " in " + cell);
  calculated.required_through = null;      // ledger not connected at all: nothing invented, nothing "undefined"
  await context.loadEvidence();
  assert.ok(!/undefined|null|through/.test(cells["evidence-rows"].innerHTML.split("<td>")[5]));
});
