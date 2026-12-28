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
const comparePage = (globals, names = ["renderCompare"]) => page(names, { ruleStatusText, ...globals });
const compared = change => ({ client_id: "c", date: "2026-10-08", status: "EQUAL_ON_THIS_DAY", provisional: true, reasons: [], requests: 7, rules_status: "PROPOSED", rules_version: "v1",
  checks: { dates: "PASS", paging: "PASS", identity: "PASS", store: "PASS" }, sheet_read: { from: "s1", to: "s2" }, shipsidekick_read: { from: "k1", to: "k2" },
  units: [{ sku: "S1", sheet: 3, shipsidekick: 0, difference: -3 }], rows: { sheet: 2, shipsidekick: 1, only_in_sheet: 1, only_in_shipsidekick: 0, different_items: 0 }, ...change });
const shown = (compare, client = "c") => { const { context, cells } = comparePage({ state: { client, compare } }); context.renderCompare(); return cells; };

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
  const running = { state: "running" }, done = { state: "done", client_id: "c", date: "2026-10-08", result: compared({}) };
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
    const { cells, run } = compareRun([{ state: "running" }, { state: "done", client_id: "c", date: "2026-10-08", result }], state);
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
  for (const answer of [{ state: "none" }, { state: "done", client_id: "d", date: "2026-10-08", result: compared({ client_id: "d" }) }, { state: "done", client_id: "c", date: "2026-10-07", result: compared({ date: "2026-10-07" }) }]) {
    const state = { client: "c", panelRequests: {} };
    await compareRun([running, answer], state).run("2026-10-08");
    assert.deepStrictEqual([state.compare.state, state.compare.result], ["failed", undefined]);
  }
  const state = { client: "c", panelRequests: {} };
  const switched = () => { state.client = "d"; resetPanels(state, ["compare"]); return { state: "done", client_id: "c", date: "2026-10-08", result: compared({}) }; };
  await compareRun([running, switched], state).run("2026-10-08");
  assert.strictEqual(state.compare, null);
});

// #16, Slice 1: the ShipSidekick stock check. The page only repeats what the server proved.
const AMOUNTS = { on_hand: 70, available: 0, committed: null, reserved: 5, damaged: -3, safety_stock: 2, quality_control: 1, incoming: 400 };
const stocked = change => ({ client_id: "c", status: "REVIEW", provisional: true, reasons: [{ code: "not_approved", count: 1, text: "SKU mapping not approved." }], requests: 3, rules_status: "PROPOSED", rules_version: "v1",
  checks: { store: "PASS", complete: "PASS", identity: "PASS", links: "PASS", kit_labels: "FAIL" }, fields: Object.fromEntries(Object.keys(AMOUNTS).map(k => [k, k === "committed" ? "FAIL" : "PASS"])), read: { from: "k1", to: "k2" },
  skus: [{ sku: "S1", label: "One", quantities: AMOUNTS, notes: ["quantity"] }, { sku: "S2", label: "", quantities: null, notes: ["absent"] }], ...change });
const stockPage = (stock, client = "c") => { const { context, cells } = comparePage({ state: { client, stock } }, ["renderStock"]); context.renderStock(); return cells; };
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
    const { calls, cells } = await stockRun([{ state: "running" }, { state: "running" }, { state: "done", client_id: "c", result }], state);
    assert.deepStrictEqual(calls.map(c => c[0]), ["POST", "GET", "GET"]);
    assert.deepStrictEqual([JSON.parse(calls[0][2]), state.stock.state, cells["stock-error"].hidden], [{ client_id: "c" }, "done", true]);
    assert.ok(stockText(cells).includes(result.reasons[0].text) && !/undefined|null|NaN/.test(stockText(cells)), stockText(cells));
  }
});

test("stock: a refused, lost, foreign or late answer is never shown as stock", async () => {
  const state = { client: "c", panelRequests: {} };
  const { calls } = await stockRun([new Error("Switched off.")], state);
  assert.deepStrictEqual([calls.length, state.stock.state, state.stock.error], [1, "failed", "Switched off."]);
  for (const answer of [{ state: "none" }, { state: "done", client_id: "d", result: stocked({ client_id: "d" }) }, { state: "done", client_id: "c", result: stocked({ client_id: "d" }) }]) {
    const other = { client: "c", panelRequests: {} };
    await stockRun([{ state: "running" }, answer], other);
    assert.deepStrictEqual([other.stock.state, other.stock.result], ["failed", undefined]);
  }
  const moved = { client: "c", panelRequests: {} };
  await stockRun([{ state: "running" }, () => { moved.client = "d"; resetPanels(moved, ["stock"]); return { state: "done", client_id: "c", result: stocked({}) }; }], moved);
  assert.strictEqual(moved.stock, null);
});

test("stock: the page clears it when the client changes and draws it with the inventory page", () => {
  const source = fs.readFileSync(require("node:path").join(__dirname, "static/workspace.js"), "utf8");
  assert.match(source, /resetPanels\(state,\[[^\]]*"stock"[^\]]*\]\)/);
  assert.match(source, /if\(state\.section==="inventory"\)\{[^}]*renderStock\(\)/);
});
