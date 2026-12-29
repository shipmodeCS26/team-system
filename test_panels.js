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
  const context = vm.createContext({ $, esc: v => String(v ?? ""), clientName: c => c, date: v => String(v), clearTimeout() {}, setTimeout() {}, clearInterval() {}, setInterval() {}, performance, ...globals });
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

// #16: a ShipSidekick quantity that is unknown is a dash on the card and UNKNOWN in the export, never 0 or blank.
const sskClient = () => ({ client_id: "c", environment: "production", fetched_at: "2026-12-21T07:01:00Z", unmatched_sheet: [], blank_skus: 0, duplicate_skus: [],
  skus: [{ sku: "S1", label: "One", ssk_skus: ["A"], basis: "", sheet_remaining: 0, status: "REVIEW", notes: ["No usable number"], vs_available: null, vs_available_committed: null,
           ssk: { available: null, committed: 0, incoming: null, damaged: 0 } },
         { sku: "S2", label: "Two", ssk_skus: [], basis: "", sheet_remaining: 5, status: "REVIEW", notes: ["Not found"], vs_available: null, vs_available_committed: null, ssk: null }],
  unmatched_ssk: [{ sku: "G", title: "Gift", available: null, committed: 0 }, { sku: "H", title: "Hat", available: 0, committed: null }], components: [{ sku: "K", title: "Kit", available: null, note: "Kit" }, { sku: "Z", title: "Zero", available: 0, note: "Kit" }] });

test("ssk card: an unknown quantity is a dash and a real zero stays 0", () => {
  const { context, cells } = page(["sskRows", "sskReviewRows", "renderSsk"], { state: { ssk: [sskClient()] } });
  context.renderSsk();
  assert.deepStrictEqual(numbers(cells["ssk-rows"].innerHTML).slice(1, 8), ["0", "—", "0", "—", "0", "—", "—"]);
  assert.ok(cells["ssk-extra"].innerHTML.includes("Gift · — available"), cells["ssk-extra"].innerHTML);
});

test("evidence: a missing ShipSidekick number and its reason stay visible when the Sheet fails", async () => {
  const reason = "ShipSidekick gave no usable number for: available, reserved";
  const row = { sku: "S1", label: "One", sheet: { state: "UNAVAILABLE", reason: "Sheet did not load" }, ssk: { state: "SOURCE_OBSERVED", available: null, committed: 0, reserved: null, read_at: "unknown" },
    calculated: { state: "UNAVAILABLE", reason: "Not connected" }, physical_on_hand: { reason: "No count" }, incoming_note: "", issues: [reason] };
  const { context, cells } = page(["loadEvidence"], { state: { client: "c" }, api: async () => ({ skus: [row], sources: {} }) });
  await context.loadEvidence();
  const html = cells["evidence-rows"].innerHTML;
  assert.ok(html.includes("— available<small>0 committed"), html);
  assert.ok(html.includes(`<small class="finding">${reason}</small>`), html);
});

test("ssk export: unknown is written UNKNOWN, zero is 0 and not applicable is blank", () => {
  let csv = "";
  const { context } = page(["sskRows", "sskReviewRows", "exportSsk"], { state: { ssk: [sskClient()] },
    Blob: class { constructor(parts) { csv = parts.join(""); } }, URL: { createObjectURL: () => "", revokeObjectURL() {} }, document: { createElement: () => ({ click() {} }) } });
  context.exportSsk();
  const rows = Object.fromEntries(csv.split("\r\n").map(line => line.slice(1, -1).split('","')).map(cells => [cells[5] || cells[3], cells.slice(6, 13)]));
  assert.deepStrictEqual(rows["A"], ["0", "UNKNOWN", "0", "UNKNOWN", "0", "", ""]);
  assert.deepStrictEqual(rows["S2"], ["5", "", "", "", "", "", ""]);
  assert.deepStrictEqual(rows["G"], ["", "UNKNOWN", "0", "", "", "", ""]);
  assert.deepStrictEqual(rows["H"], ["", "0", "UNKNOWN", "", "", "", ""]);
  assert.deepStrictEqual(rows["K"], ["", "UNKNOWN", "", "", "", "", ""]);
  assert.deepStrictEqual(rows["Z"], ["", "0", "", "", "", "", ""]);
});

// #100, plan 2: the one-day ShipSidekick comparison. The page only repeats what the server proved.
// The page's own rule wording, so a helper the page does not have can never be supplied by this test.
const ruleStatusText = vm.runInNewContext(fs.readFileSync(require("node:path").join(__dirname, "static/workspace.js"), "utf8").match(/^const ruleStatusText=.*$/m)[0] + ";ruleStatusText");
const EXPIRY = ["requestStart", "resultLimit", "timeLeft", "stopExpiry", "dropExpired", "watchExpiry", "checkExpiry"];
const comparePage = (globals, names = ["renderCompare"]) => page([...EXPIRY, ...names], { ruleStatusText, ...globals });
const fresh = held => held?.state === "done" ? { ...held, limit: { wall: Date.now(), steady: performance.now(), ms: 60000 } } : held;
const compared = change => ({ client_id: "c", date: "2026-10-08", status: "EQUAL_ON_THIS_DAY", provisional: true, reasons: [], requests: 7, rules_status: "PROPOSED", rules_version: "v1",
  checks: { dates: "PASS", paging: "PASS", identity: "PASS", store: "PASS" }, sheet_read: { from: "s1", to: "s2" }, shipsidekick_read: { from: "k1", to: "k2" },
  units: [{ sku: "S1", sheet: 3, shipsidekick: 0, difference: -3 }], rows: { sheet: 2, shipsidekick: 1, only_in_sheet: 1, only_in_shipsidekick: 0, different_items: 0 }, ...change });
const shown = (compare, client = "c") => { const { context, cells } = comparePage({ state: { client, compare: fresh(compare) } }); context.renderCompare(); return cells; };

test("comparison: equal is shown as provisional for one day, with its counts", () => {
  const cells = shown({ state: "done", result: compared({}) });
  const text = cells["compare-status"].textContent + cells["compare-rows"].innerHTML + cells["compare-extra"].innerHTML;
  for (const part of ["Equal on this day", "Provisional", "not a stock check", "S1", "proposed", "v1", "s2", "k2", "7 of 60"]) assert.ok(text.includes(part), part);
  assert.ok(!/verified|undefined|null/i.test(text), text);
  assert.ok(cells["compare-rows"].innerHTML.includes("<td>0</td>"), "a real 0 stays 0");
});

test("comparison: anything unproven shows reasons and never a number or a match", () => {
  for (const status of ["INCOMPLETE", "UNKNOWN", "REVIEW", "NO_OVERLAP", "SOMETHING_NEW"]) {
    const cells = shown({ state: "done", result: compared({ status, units: undefined, rows: undefined, shipsidekick_read: null, reasons: [{ code: "x", count: 2, text: "Pages do not agree." }], checks: { dates: "PASS", paging: "FAIL", identity: "UNKNOWN", store: "UNKNOWN" } }) });
    const text = cells["compare-status"].textContent + cells["compare-rows"].innerHTML + cells["compare-extra"].innerHTML;
    assert.ok(text.includes("Pages do not agree.") && text.includes("FAIL") && !/Equal on|undefined|null/.test(text), status + text);
    assert.ok(!/<td>-?\d/.test(cells["compare-rows"].innerHTML), status);
  }
});

test("comparison: one client is needed, and a running or failed start is named", () => {
  assert.strictEqual(shown(null, "all")["compare-start"].disabled, true);
  assert.strictEqual(shown(null)["compare-start"].disabled, false);
  assert.strictEqual(shown({ state: "running" })["compare-start"].disabled, true);
  const failed = shown({ state: "failed", error: "Switched off." });
  assert.deepStrictEqual([failed["compare-error"].hidden, failed["compare-error"].textContent, failed["compare-start"].disabled], [false, "Switched off.", false]);
});

const compareRun = (answers, state) => {
  const calls = [];
  const api = async (url, options = {}) => { calls.push([options.method || "GET", url, options.body]); const next = answers.shift(); if (next instanceof Error) throw next; return typeof next === "function" ? next() : next; };
  const { context, cells } = comparePage({ state, api }, ["renderCompare", "runCompare"]);
  return { calls, cells, run: day => context.runCompare(day, async () => {}) };
};

test("comparison: one start, then only polling", async () => {
  const state = { client: "c", panelRequests: {} };
  const running = { state: "running" }, done = { state: "done", expires_in: 1800, client_id: "c", date: "2026-10-08", result: compared({}) };
  const { calls, run } = compareRun([running, running, done], state);
  await run("2026-10-08");
  assert.deepStrictEqual(calls.map(c => c[0]), ["POST", "GET", "GET"]);
  assert.deepStrictEqual(JSON.parse(calls[0][2]), { client_id: "c", date: "2026-10-08" });
  assert.strictEqual(state.compare.state, "done");
});

test("comparison: a run that broke keeps its Incomplete result and reason on the page", async () => {
  // The server's answer after an unexpected error, then the same answer without any optional detail.
  const broke = { client_id: "c", date: "2026-10-08", status: "INCOMPLETE", provisional: true, reasons: [{ code: "failed", count: 1, text: "The comparison stopped." }], rules_status: "PROPOSED", rules_version: "v1" };
  const full = { ...broke, checks: { dates: "UNKNOWN", paging: "UNKNOWN", identity: "UNKNOWN", store: "UNKNOWN" }, requests: 1, sheet_read: { from: "s1", to: "s2" }, shipsidekick_read: null };
  for (const result of [full, broke]) {
    const state = { client: "c", panelRequests: {} };
    const { cells, run } = compareRun([{ state: "running" }, { state: "done", expires_in: 1800, client_id: "c", date: "2026-10-08", result }], state);
    await run("2026-10-08");
    assert.deepStrictEqual([state.compare.state, cells["compare-status"].textContent, cells["compare-error"].hidden], ["done", "Incomplete", true]);
    assert.ok(cells["compare-rows"].innerHTML.includes("The comparison stopped."));
    assert.ok(cells["compare-extra"].innerHTML.includes("dates UNKNOWN") && !/undefined|null|NaN/.test(cells["compare-extra"].innerHTML), cells["compare-extra"].innerHTML);
  }
});

test("comparison: a refused start is shown and nothing is polled", async () => {
  const state = { client: "c", panelRequests: {} };
  const { calls, run } = compareRun([new Error("Switched off.")], state);
  await run("2026-10-08");
  assert.deepStrictEqual([calls.length, state.compare.state, state.compare.error], [1, "failed", "Switched off."]);
});

test("comparison: a lost, foreign or late answer is never shown", async () => {
  const running = { state: "running" };
  for (const answer of [{ state: "none" }, { state: "done", expires_in: 1800, client_id: "d", date: "2026-10-08", result: compared({ client_id: "d" }) }, { state: "done", expires_in: 1800, client_id: "c", date: "2026-10-07", result: compared({ date: "2026-10-07" }) }]) {
    const state = { client: "c", panelRequests: {} };
    await compareRun([running, answer], state).run("2026-10-08");
    assert.deepStrictEqual([state.compare.state, state.compare.result], ["failed", undefined]);
  }
  const state = { client: "c", panelRequests: {} };
  const switched = () => { state.client = "d"; resetPanels(state, ["compare"]); return { state: "done", expires_in: 1800, client_id: "c", date: "2026-10-08", result: compared({}) }; };
  await compareRun([running, switched], state).run("2026-10-08");
  assert.strictEqual(state.compare, null);
});

// #16, Slice 1: the ShipSidekick stock check. The page only repeats what the server proved.
const AMOUNTS = { on_hand: 70, available: 0, committed: null, reserved: 5, damaged: -3, safety_stock: 2, quality_control: 1, incoming: 400 };
const stocked = change => ({ client_id: "c", status: "REVIEW", provisional: true, reasons: [{ code: "not_approved", count: 1, text: "SKU mapping not approved." }], requests: 3, rules_status: "PROPOSED", rules_version: "v1",
  checks: { store: "PASS", complete: "PASS", identity: "PASS", links: "PASS", kit_labels: "FAIL" }, fields: Object.fromEntries(Object.keys(AMOUNTS).map(k => [k, k === "committed" ? "FAIL" : "PASS"])), read: { from: "k1", to: "k2" },
  skus: [{ sku: "S1", label: "One", quantities: AMOUNTS, notes: ["quantity"] }, { sku: "S2", label: "", quantities: null, notes: ["absent"] }], ...change });
const stockPage = (stock, client = "c") => { const { context, cells } = comparePage({ state: { client, stock: fresh(stock) } }, ["renderStock"]); context.renderStock(); return cells; };
const stockText = cells => cells["stock-status"].textContent + cells["stock-rows"].innerHTML + cells["stock-extra"].innerHTML;

test("stock: each quantity is shown separately, unknown is a dash and zero stays 0", () => {
  const cells = stockPage({ state: "done", result: stocked({}) });
  assert.deepStrictEqual(numbers(cells["stock-rows"].innerHTML), ["S1", "70", "0", "—", "5", "-3", "2", "1", "400", "", "S2", "—", "—", "—", "—", "—", "—", "—", "—", ""]);
  for (const part of ["Needs review", "Provisional", "not a physical count", "SKU mapping not approved.", "proposed", "v1", "k2", "3 of 20", "committed FAIL", "right store PASS", "kit labels FAIL", "Read k1 to k2"]) assert.ok(stockText(cells).includes(part), part);
  assert.ok(!/verified|undefined|null|NaN/i.test(stockText(cells)), stockText(cells));
  assert.ok(stockText(stockPage({ state: "done", result: stocked({ status: "READ", reasons: [] }) })).includes("Read from ShipSidekick"));
});

test("stock: anything unproven shows its reason and never a number", () => {
  for (const status of ["INCOMPLETE", "UNKNOWN", "SOMETHING_NEW"]) {
    for (const skus of [undefined, stocked({}).skus]) {
      const cells = stockPage({ state: "done", result: stocked({ status, skus, read: null, reasons: [{ code: "x", count: 1, text: "Pages do not agree." }] }) });
      assert.ok(cells["stock-rows"].innerHTML.includes("Pages do not agree."), status);
      assert.ok(!/<td>(<strong>)?-?\d/.test(cells["stock-rows"].innerHTML) && !/undefined|null/.test(stockText(cells)), stockText(cells));
    }
  }
});

test("stock: a run that stopped shows when it tried to read", () => {
  const at = read => stockText(stockPage({ state: "done", result: stocked({ status: "INCOMPLETE", skus: undefined, read, checks: {} }) }));
  assert.ok(at({ from: "k1", to: "k2" }).includes("Stopped before everything was read: tried k1 to k2"));
  assert.ok(at(null).includes("Nothing was read"));
});

test("stock: one client is needed, and a running or failed start is named", () => {
  assert.strictEqual(stockPage(null, "all")["stock-start"].disabled, true);
  assert.strictEqual(stockPage(null)["stock-start"].disabled, false);
  assert.strictEqual(stockPage({ state: "running" })["stock-start"].disabled, true);
  const failed = stockPage({ state: "failed", error: "Switched off." });
  assert.deepStrictEqual([failed["stock-error"].hidden, failed["stock-error"].textContent, failed["stock-start"].disabled], [false, "Switched off.", false]);
});

const stockRun = async (answers, state) => {
  const calls = [];
  const api = async (url, options = {}) => { calls.push([options.method || "GET", url, options.body]); const next = answers.shift(); if (next instanceof Error) throw next; return typeof next === "function" ? next() : next; };
  const { context, cells } = comparePage({ state, api }, ["renderStock", "runStock"]);
  await context.runStock(async () => {});
  return { calls, cells };
};

test("stock: one start, then only polling, and a broken run keeps its reason", async () => {
  const broke = { client_id: "c", status: "INCOMPLETE", provisional: true, reasons: [{ code: "failed", count: 1, text: "The check stopped." }], rules_status: "PROPOSED", rules_version: "v1" };
  for (const result of [stocked({}), broke]) {
    const state = { client: "c", panelRequests: {} };
    const { calls, cells } = await stockRun([{ state: "running" }, { state: "running" }, { state: "done", expires_in: 1800, client_id: "c", result }], state);
    assert.deepStrictEqual(calls.map(c => c[0]), ["POST", "GET", "GET"]);
    assert.deepStrictEqual([JSON.parse(calls[0][2]), state.stock.state, cells["stock-error"].hidden], [{ client_id: "c" }, "done", true]);
    assert.ok(stockText(cells).includes(result.reasons[0].text) && !/undefined|null|NaN/.test(stockText(cells)), stockText(cells));
  }
});

test("stock: a refused, lost, foreign or late answer is never shown as stock", async () => {
  const state = { client: "c", panelRequests: {} };
  const { calls } = await stockRun([new Error("Switched off.")], state);
  assert.deepStrictEqual([calls.length, state.stock.state, state.stock.error], [1, "failed", "Switched off."]);
  for (const answer of [{ state: "none" }, { state: "done", expires_in: 1800, client_id: "d", result: stocked({ client_id: "d" }) }, { state: "done", expires_in: 1800, client_id: "c", result: stocked({ client_id: "d" }) }]) {
    const other = { client: "c", panelRequests: {} };
    await stockRun([{ state: "running" }, answer], other);
    assert.deepStrictEqual([other.stock.state, other.stock.result], ["failed", undefined]);
  }
  const moved = { client: "c", panelRequests: {} };
  await stockRun([{ state: "running" }, () => { moved.client = "d"; resetPanels(moved, ["stock"]); return { state: "done", expires_in: 1800, client_id: "c", result: stocked({}) }; }], moved);
  assert.strictEqual(moved.stock, null);
});

test("stock: the page clears it when the client changes and draws it with the inventory page", () => {
  const source = fs.readFileSync(require("node:path").join(__dirname, "static/workspace.js"), "utf8");
  assert.match(source, /resetPanels\(state,\[[^\]]*"stock"[^\]]*\]\)/);
  assert.match(source, /if\(state\.section==="inventory"\)\{[^}]*renderStock\(\)/);
});

// #16: a finished ShipSidekick result leaves the page at its deadline. Both cards, with controlled clocks and timers.
const HALF_HOUR = 1800;
const CARDS = {
  stock: { draw: "renderStock", run: "runStock", args: [], about: { client_id: "c" }, result: stocked, press: "Press Check stock" },
  compare: { draw: "renderCompare", run: "runCompare", args: ["2026-10-08"], about: { client_id: "c", date: "2026-10-08" }, result: compared, press: "Press Compare day" },
};
function expiryPage(only = "both") {
  const clock = { wall: 1.7e12, steady: 5000, timers: new Map(), next: 0, calls: 0 };
  const add = repeat => (fn, ms) => {
    clock.next += 1;
    if (only === "both" || (only === "once") !== repeat) clock.timers.set(clock.next, { fn, at: clock.steady + ms, every: repeat ? ms : 0 });
    return clock.next;
  };
  const drop = id => { clock.timers.delete(id); };
  clock.advance = ms => {
    const end = clock.steady + ms, move = to => { clock.wall += to - clock.steady; clock.steady = to; };
    for (let steps = 0; ; steps++) {
      assert.ok(steps < 2000, "timers never settle");
      const [id, due] = [...clock.timers].sort((a, b) => a[1].at - b[1].at)[0] || [];
      if (!due || due.at > end) break;
      move(Math.max(due.at, clock.steady));
      if (due.every) due.at += due.every; else clock.timers.delete(id);
      due.fn();
    }
    move(end);
  };
  const state = { client: "c", panelRequests: {}, stock: null, compare: null }, listeners = {}, answers = [];
  const listen = (name, fn) => { listeners[name] = fn; };
  const api = async () => { clock.calls += 1; const next = answers.shift(); return typeof next === "function" ? next() : next; };
  const { context, cells } = comparePage({ state, api, Date: { now: () => clock.wall }, performance: { now: () => clock.steady },
    setTimeout: add(false), setInterval: add(true), clearTimeout: drop, clearInterval: drop, document: { addEventListener: listen }, addEventListener: listen },
  ["renderCompare", "runCompare", "renderStock", "runStock", "checkResults", "clearChecks"]);
  const start = (card, ...given) => { answers.push(...given); return context[CARDS[card].run](...CARDS[card].args, async () => {}); };
  const text = card => ["status", "rows", "extra", "error"].map(part => { const cell = cells[`${card}-${part}`]; return cell ? cell.textContent + cell.innerHTML : ""; }).join(" ");
  return { clock, state, cells, listeners, context, start, text };
}
const finished = (card, left = HALF_HOUR, change = {}) => ({ state: "done", ...CARDS[card].about, result: CARDS[card].result(change), expires_in: left });
const RUNNING = { state: "running" };
const gone = (web, card, label = "") => {
  assert.deepStrictEqual(JSON.parse(JSON.stringify(web.state[card])), { state: "expired" }, label);
  assert.strictEqual(web.cells[`${card}-status`].textContent, "Expired", label);
  assert.strictEqual(web.cells[`${card}-extra`].innerHTML, "", label);
  assert.ok(web.cells[`${card}-rows`].innerHTML.includes("This result has expired.") && web.cells[`${card}-rows`].innerHTML.includes(CARDS[card].press), label);
  assert.ok(!/S1|PASS|FAIL|<td>/.test(web.text(card)), label + web.text(card));
  assert.strictEqual(web.cells[`${card}-start`].disabled, false, label);
};
const there = (web, card, label = "") => { assert.strictEqual(web.state[card].state, "done", label); assert.ok(web.text(card).includes("S1"), label); };

for (const card of Object.keys(CARDS)) {
  test(`expiry, ${card}: the exact deadline clears it between two five-second checks`, async () => {
    for (const only of ["both", "once"]) for (const answers of [[finished(card, 1798)], [RUNNING, RUNNING, finished(card, 1798)]]) {
      const web = expiryPage(only);
      await web.start(card, ...answers);
      web.clock.advance(1797000);
      there(web, card, only);
      const calls = web.clock.calls;
      web.clock.advance(999);
      there(web, card, only);
      web.clock.advance(1);
      gone(web, card, only);
      web.clock.advance(HALF_HOUR * 2000);
      assert.deepStrictEqual([web.clock.calls, web.clock.timers.size], [calls, 0], "expiry reads nothing and leaves no timer");
      await web.start(card, finished(card));
      there(web, card, "a new run works");
    }
  });

  test(`expiry, ${card}: results without numbers expire too`, async () => {
    for (const status of ["INCOMPLETE", "UNKNOWN"]) {
      const web = expiryPage();
      await web.start(card, finished(card, 7, { status, skus: undefined, units: undefined, rows: undefined }));
      web.clock.advance(6999);
      assert.strictEqual(web.state[card].state, "done");
      web.clock.advance(1);
      gone(web, card, status);
    }
  });

  test(`expiry, ${card}: time is counted from the start of the final request`, async () => {
    const slow = (web, ms, answer) => () => { web.clock.advance(ms); return answer; };
    for (const before of [[], [RUNNING]]) {
      const web = expiryPage();
      await web.start(card, ...before, slow(web, 4000, finished(card, 10)));
      web.clock.advance(5999);
      there(web, card);
      web.clock.advance(1);
      gone(web, card);
    }
    const web = expiryPage();
    await web.start(card, slow(web, 9000, RUNNING), finished(card, 10));
    web.clock.advance(9999);
    there(web, card, "an earlier request does not count");
  });

  test(`expiry, ${card}: an answer that arrives too late is never drawn`, async () => {
    for (const before of [[], [RUNNING]]) for (const late of [10000, 60000]) {
      const web = expiryPage(), rows = [];
      const cell = web.cells[`${card}-rows`] = { textContent: "", hidden: false, set innerHTML(v) { rows.push(v); }, get innerHTML() { return rows.at(-1) || ""; } };
      await web.start(card, ...before, () => { web.clock.advance(late); return finished(card, 10); });
      gone(web, card);
      assert.ok(cell && !rows.some(html => html.includes("S1")), "never painted");
      assert.strictEqual(web.clock.timers.size, 0);
    }
  });

  test(`expiry, ${card}: no usable time left shows no result`, async () => {
    for (const left of [undefined, null, "1800", true, 1.5, 0, -1, HALF_HOUR + 1, NaN, Infinity, [5]]) {
      const web = expiryPage();
      await web.start(card, { ...finished(card), expires_in: left });
      assert.deepStrictEqual([web.state[card].state, web.state[card].result, web.clock.timers.size], ["failed", undefined, 0], String(left));
      assert.ok(web.text(card).includes("No result is available") && !web.text(card).includes("S1"), String(left));
    }
    for (const left of [1, HALF_HOUR]) { const web = expiryPage(); await web.start(card, finished(card, left)); there(web, card, String(left)); }
    const bare = expiryPage();
    bare.state[card] = { state: "done", result: CARDS[card].result({}) };
    bare.context[CARDS[card].draw]();
    gone(bare, card, "a held result without a limit");
  });

  test(`expiry, ${card}: redrawing never extends it, and a draw drops an expired result`, async () => {
    const web = expiryPage();
    await web.start(card, finished(card, 60));
    for (let i = 0; i < 59; i++) { web.clock.advance(1000); web.context[CARDS[card].draw](); there(web, card); }
    web.clock.advance(1000);
    gone(web, card);
    const still = expiryPage();
    await still.start(card, finished(card, 60));
    still.clock.steady += 60000;
    still.context[CARDS[card].draw]();
    gone(still, card, "no timer ran");
    assert.strictEqual(still.clock.timers.size, 0);
  });

  test(`expiry, ${card}: either clock can end it, and a clock moved back does`, async () => {
    for (const [name, by] of [["wall", 60000], ["steady", 60000], ["wall", -1]]) {
      const web = expiryPage("every");
      await web.start(card, finished(card, 60));
      web.clock[name] += by;
      if (name === "steady") for (const timer of web.clock.timers.values()) timer.at += by;
      web.clock.advance(by < 0 ? 0 : 4999);
      there(web, card);
      if (by < 0) web.clock.wall -= 5000;
      web.clock.advance(5000);
      gone(web, card, name + by);
    }
  });

  test(`expiry, ${card}: coming back to the page checks at once and sets the timer again`, async () => {
    const line = fs.readFileSync(require("node:path").join(__dirname, "static/workspace.js"), "utf8").match(/^document\.addEventListener\("visibilitychange".*$/m);
    for (const event of ["visibilitychange", "focus", "pageshow"]) {
      const web = expiryPage("once");
      vm.runInContext(line[0], web.context);
      await web.start(card, finished(card, 60));
      const asleep = ms => { web.clock.wall += ms; web.clock.steady += ms; for (const timer of web.clock.timers.values()) timer.at += ms; };
      asleep(58000);
      web.listeners[event]();
      there(web, card, event);
      web.clock.advance(1999);
      there(web, card, event);
      web.clock.advance(1);
      gone(web, card, event + " set the timer again");
      await web.start(card, finished(card, 60));
      asleep(60000);
      there(web, card, event);
      web.listeners[event]();
      gone(web, card, event);
    }
  });

  test(`expiry, ${card}: an old timer cannot touch a newer run, another client or the other card`, async () => {
    const other = card === "stock" ? "compare" : "stock", web = expiryPage();
    await web.start(card, finished(card, 60));
    const old = [...web.clock.timers.values()].map(timer => timer.fn);
    await web.start(other, finished(other, 90));
    web.clock.advance(30000);
    await web.start(card, finished(card, 60));
    assert.strictEqual(web.clock.timers.size, 4, "two for each card");
    const waiting = [...web.clock.timers.keys()];
    for (const fn of old) fn();
    assert.deepStrictEqual([...web.clock.timers.keys()], waiting, "a replaced run's timer does nothing");
    web.clock.advance(59999);
    there(web, card);
    there(web, other);
    web.clock.advance(1);
    gone(web, card);
    web.clock.advance(0);
    gone(web, other, "its own deadline");

    await web.start(card, finished(card, 60));
    const stale = [...web.clock.timers.values()].map(timer => timer.fn);
    web.state.client = "d";
    resetPanels(web.state, ["compare", "stock"]);
    web.context.clearChecks();
    assert.deepStrictEqual([web.state[card], web.clock.timers.size, web.text(card).includes("S1")], [null, 0, false], "cleared although the section is hidden");
    web.state[card] = { state: "failed", error: "Switched off." };
    for (const fn of stale) fn();
    assert.strictEqual(web.state[card].state, "failed");
    assert.strictEqual(web.clock.timers.size, 0);
  });

  test(`expiry, ${card}: a timer that fires early waits for the rest`, async () => {
    const web = expiryPage("once");
    await web.start(card, finished(card, 60));
    [...web.clock.timers.values()][0].at -= 7;
    web.clock.advance(59999);
    there(web, card);
    web.clock.advance(1);
    gone(web, card);
  });

  test(`expiry, ${card}: a waiting timer does not keep the result`, async () => {
    const web = expiryPage(), kept = [];
    await web.start(card, finished(card, 60));
    for (const { fn } of web.clock.timers.values()) kept.push(String(fn));
    assert.ok(kept.length === 2 && kept.every(code => !/result|held|answer/.test(code)), kept.join());
  });
}

test("expiry: changing the client clears both cards, whichever section is open", () => {
  const source = fs.readFileSync(require("node:path").join(__dirname, "static/workspace.js"), "utf8");
  assert.match(source, /resetPanels\(state,\[[^\]]*"compare","stock"\]\);clearChecks\(\);/);
});
