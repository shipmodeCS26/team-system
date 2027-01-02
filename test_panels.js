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

// #123: units that depend on an unidentified item say "withheld" on the page and in the CSV, never 0 or a dash.
const latestCard = change => calculatedPage([{ client_id: "c", skus: [], latest_eod: { date: "2026-09-01", orders: 3, missions: 1, usage: { S1: 0 },
  total_units: 0, held: false, needs_review: false, audit: "AUDIT", findings: [], ...change } }])["calculated-eod"].innerHTML;
test("#123 the latest EOD card says units are withheld and names the item; a real zero stays 0", () => {
  const held = latestCard({ usage: null, total_units: null, held: true, needs_review: true, findings: ["Order #1: Mystery"] });
  for (const text of ["3 orders", "units withheld (INCOMPLETE)", "needs review", "Order #1: Mystery"]) assert.ok(held.includes(text), text);
  assert.doesNotMatch(held, /\d+ units|null|— units/);
  assert.match(latestCard({}), /0 units/);
  assert.doesNotMatch(latestCard({}), /withheld/);
});
const dailyColumns = ["shopify_ordered", "eod_shipped", "sheet_sold", "eod_minus_shopify", "timing", "unexplained", "sheet_minus_eod"];
const dailyResult = (withheld, missing = []) => {
  const line = Object.fromEntries(dailyColumns.map((k, i) => [k, withheld.includes(k) || missing.includes(k) ? null : k === "timing" ? 0 : i + 1]));
  return { client_id: "c", date: "2026-09-01", rows: [{ sku: "S1", label: "One", ...line }], totals: line, withheld, exceptions: [], timing_orders: [],
    counts: { orders: 1, eod_orders: 1 }, notes: ["NOTE"], rules_status: "APPROVED" };
};
const dailyPage = result => {
  const saved = [], state = { client: "c", data: { daily_orders: ["c"] }, daily: { status: "done", result } };
  const { context, cells } = page(["renderDaily", "exportDaily"], { state, ruleStatusText: v => v,
    Blob: class { constructor(parts) { saved.push(parts.join("")); } }, URL: { createObjectURL: () => "blob:x", revokeObjectURL() {} },
    document: { createElement: () => ({ click() {} }) } });
  context.renderDaily(); context.exportDaily();
  const cellsOf = row => [...row.matchAll(/<td>(?:<strong>)?([^<]*)/g)].map(m => m[1]).slice(1);
  return { rows: cells["daily-rows"].innerHTML.split("</tr>").slice(0, 2).map(cellsOf), csv: saved[0].split("\r\n")[1].split(",").slice(4).map(v => v.slice(1, -1)),
    extra: cells["daily-extra"].innerHTML, exportOff: cells["daily-export"].disabled };
};
test("#123 the daily comparison and its CSV write withheld where it is withheld, and keep zeros and missing data apart", () => {
  const cases = [[["eod_shipped", "eod_minus_shopify", "timing", "unexplained", "sheet_minus_eod"], []], [["shopify_ordered", "eod_minus_shopify", "timing", "unexplained"], []],
    [["timing", "unexplained"], []], [[], []], [[], ["eod_shipped", "sheet_sold"]], [["timing", "unexplained"], ["sheet_sold"]]];
  for (const [withheld, missing] of cases) {
    const shown = dailyPage(dailyResult(withheld, missing));
    dailyColumns.forEach((key, i) => {
      const gap = ["eod_minus_shopify", "unexplained", "sheet_minus_eod"].includes(key), n = key === "timing" ? 0 : i + 1;
      const want = withheld.includes(key) ? ["withheld", "withheld"] : missing.includes(key) ? ["—", ""] : [`${gap ? "+" : ""}${n}`, String(n)];
      for (const row of shown.rows) assert.strictEqual(row[i], want[0], `${key} on the page`);
      assert.strictEqual(shown.csv[i], want[1], `${key} in the CSV`);
    });
    assert.ok(shown.extra.includes("NOTE")); assert.strictEqual(shown.exportOff, false);
  }
  const old = dailyResult([]); delete old.withheld; assert.strictEqual(dailyPage(old).rows[0][4], "0");
});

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

// ---- #117: No Movement never shows 0 for shipments that were not read. The whole page script runs here,
// with invented clients, a stand-in for the page's elements and one waiting answer per request.
const ROSTER = [{ id: "a", name: "Client A" }, { id: "b", name: "Client B" }, { id: "c", name: "Client C" }];
const READ = "2026-12-29T10:00:00+00:00", LATER = "2026-12-29T11:30:00+00:00";
let nextId = 1;
const AGE = { monitoring: 1, watch: 6, urgent: 8, critical: 12 };
// A row as tracking.classify would send it: its dates, days, scan flag and tier agree unless a test changes one.
const daysBefore = n => new Date(Date.parse(READ) - n * 864e5).toISOString();
const parcel = (client, tier = "watch", extra = {}) => {
  const days = extra.days ?? AGE[tier] ?? 0, at = Number.isInteger(days) && days >= 0 ? daysBefore(days) : READ, scanned = tier !== "data_gap";
  return { id: nextId++, client_id: client, order_number: "#" + nextId, tracking_number: "TRK-" + client + nextId, carrier: "usps",
    carrier_status: ["delivered", "cancelled"].includes(tier) ? tier : "in_transit", fulfillment_status: "fulfilled", shipped_at: at,
    last_movement_at: scanned ? at : null, days, tier, case_status: "open", never_scanned: !scanned, ...extra };
};
const NONE = { last_movement_at: null, never_scanned: true };
const full = (client, n, extra = {}) => ({ client_id: client, shipments: n, truncated: false, skipped_statuses: [], unread: { rows: 0, kinds: [] }, left_out: 0, order_date_unknown: 0, environment: "production", fetched_at: READ, ...extra });
const cut = (client, n, extra = {}) => full(client, n, { truncated: true, ...extra });
const noKey = client => ({ client_id: client, error_code: "not_configured", error: "The main ShipSidekick key is not set." });
const down = client => ({ client_id: client, error_code: "unavailable", error: "ShipSidekick did not respond. Try again shortly." });
const reading = client => ({ client_id: client, loading: true });
const workspace = (sources, shipments = [], extra = {}) => ({ mode: "ssk", clients: ROSTER, sources, shipments, queue_start: "2026-01-01",
  not_connected: sources.filter(s => s?.error_code === "not_configured").map(s => s.client_id), loading: sources.some(s => s?.loading), as_of: READ, ...extra });

function element() {
  const inner = {}, listeners = {};
  return { textContent: "", innerHTML: "", value: "", hidden: false, disabled: false, options: [], listeners, open: false,
    classList: { toggle() {}, add() {}, remove() {} }, dataset: {}, setAttribute() {}, removeAttribute() {}, showModal() { this.open = true; }, close() { this.open = false; listeners.close?.(); },
    add(option) { this.options.push(option); }, addEventListener(type, fn) { listeners[type] = fn; }, querySelector(q) { return inner[q] = inner[q] || element(); } };
}
async function site(first, client = "all") {
  const cells = {}, special = {}, requests = [], files = [], timers = [], intervals = [];
  const saved = { "shipmode-client": client };
  const document = { hidden: false, getElementById: id => cells[id] = cells[id] || element(), addEventListener() {}, querySelectorAll: () => [],
    querySelector: q => special[q] = special[q] || Object.assign(element(), { content: "token" }),
    createElement: () => ({ click() { files.push({ name: this.download, text: files.pending }); } }) };
  const context = vm.createContext({ document, performance, Intl, console, addEventListener() {}, setInterval: (fn, ms) => intervals.push({ fn, ms }), clearInterval() {}, clearTimeout() {},
    setTimeout: (fn, ms) => timers.push({ fn, ms }), localStorage: { getItem: k => saved[k], setItem() {} }, Option: function (text, value) { this.text = text; this.value = value; },
    Blob: function (parts) { this.text = parts.join(""); }, URL: { createObjectURL: blob => { files.pending = blob.text; return "blob:x"; }, revokeObjectURL() {} },
    AbortSignal: { timeout: ms => ({ ms }) },
    fetch: (url, options) => new Promise((resolve, reject) => requests.push({ url, options, answer: (body, status = 200) => resolve({ ok: status < 400, status, json: async () => JSON.parse(JSON.stringify(body)) }), fail: reject })) });
  for (const file of ["panels.js", "workspace.js"]) vm.runInContext(fs.readFileSync(require("node:path").join(__dirname, "static", file), "utf8"), context);
  const run = code => vm.runInContext(code, context);
  const text = id => cells[id]?.textContent ?? "";
  const web = { cells, requests, files, timers, intervals, run, text, state: run("state"),
    notice: () => cells["mode-notice"].querySelector(":scope > div > span").textContent,
    missing: () => document.querySelector('[data-filter="data_gap"]').textContent,
    table: () => cells["shipment-rows"].innerHTML,
    counts: () => [...["count-exceptions", "count-watch", "count-urgent", "count-critical", "nav-count", "queue-total"].map(text)],
    line: () => cells["coverage-line"]?.hidden === false ? text("coverage-line") : "",
    choose(id) { web.state.client = id; run("render()"); },
    show(filter) { web.state.filter = filter; run("render()"); },
    async refresh(answer) { run("load()"); const last = requests.at(-1); answer instanceof Error ? last.fail(answer) : last.answer(answer); await flush(); await flush(); },
    csv() { const before = files.length; run("exportQueue()"); if (files.length === before) return null;
      return files.at(-1).text.split("\r\n").map(row => row.slice(1, -1).split('","')); } };
  if (first !== undefined) { first instanceof Error ? requests[0].fail(first) : requests[0].answer(first); await flush(); await flush(); }
  return web;
}
const all = value => Array(6).fill(value);
const everyClient = fn => ROSTER.map(c => fn(c.id));
// Every place a count can appear, in one string.
const everything = web => [...web.counts(), web.missing(), web.text("showing"), web.text("monitoring-count"), web.notice()].join(" | ");
const zeroShown = web => /(^|[^\d:.,-])0(?![\d:.,-])/.test(everything(web));

for (const [name, make, single, word] of [
  ["read failed", down, "—", "Not loaded"], ["no key", noKey, "—", "Not connected"], ["loading", reading, "…", "Loading shipments"]]) {
  test(`#117 ${name}: no count is 0, for one client or all`, async () => {
    const web = await site(workspace(everyClient(make)));
    for (const client of ["all", "a"]) {
      web.choose(client);
      assert.deepStrictEqual(web.counts(), all(single), client);
      assert.ok(!zeroShown(web), everything(web));
      assert.match(web.table(), new RegExp(word));
      assert.doesNotMatch(web.table(), /No shipments match|Import this/);
      assert.ok(web.line().includes("Client A"), web.line());
    }
  });
}

test("#117 a full read shows its numbers, and a real zero stays 0 everywhere", async () => {
  const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a")]));
  assert.deepStrictEqual(web.counts(), ["1", "1", "0", "0", "1", "1"]);
  assert.strictEqual(web.line(), "");
  web.choose("b");
  assert.deepStrictEqual(web.counts(), all("0"));
  assert.match(web.table(), /No shipments match this view/);
  assert.doesNotMatch(web.table(), /Import/);
  assert.match(web.missing(), /\(0\)/);
  assert.strictEqual(web.text("showing"), "0 shipments");
  assert.match(web.text("monitoring-count"), /^0 under 5 days/);
  assert.match(web.notice(), /Client A 1, Client B 0, Client C 0\./);
});

test("#117 a cut-off list shows 1+, never 1 or 0, and says so with rows on screen", async () => {
  const web = await site(workspace([cut("a", 1), full("b", 0), full("c", 0)], [parcel("a")]));
  for (const client of ["all", "a"]) {
    web.choose(client);
    assert.deepStrictEqual(web.counts(), ["1+", "1+", "—", "—", "1+", "1+"], client);
    assert.match(web.missing(), /\(—\)/);
    assert.match(web.text("showing"), /of 1\+ shipments/);
    assert.match(web.text("monitoring-count"), /^— under 5 days/);
    assert.match(web.line(), /Partly read: Client A \(list cut off\)/);
    assert.match(web.table(), /TRK-a/);
  }
  assert.match(web.notice(), /Client A 1\+ \(list cut off\), Client B 0/);
});

test("#117 a cut-off list with no rows is never 0", async () => {
  const web = await site(workspace([cut("a", 0), full("b", 0), full("c", 0)]));
  for (const client of ["all", "a"]) {
    web.choose(client);
    assert.deepStrictEqual(web.counts(), all("—"));
    assert.match(web.table(), /None found in what was read/);
    assert.match(web.text("showing"), /None found in what was read/);
  }
  assert.match(web.notice(), /Client A none found in the part read \(list cut off\)/);
  assert.doesNotMatch(web.notice(), /Client A 0/);
});

test("#117 a status that was not read is named and makes the store partly read", async () => {
  const web = await site(workspace([full("a", 1, { skipped_statuses: ["unknown", "failure"] }), full("b", 0), full("c", 0)], [parcel("a")]), "a");
  assert.strictEqual(web.counts()[0], "1+");
  assert.match(web.line(), /unknown, failure not read/);
});

test("#117 all clients: each group is named apart and empty groups are left out", async () => {
  const web = await site(workspace([cut("a", 1), noKey("b"), down("c")], [parcel("a")]));
  assert.deepStrictEqual(web.counts().slice(0, 2), ["1+", "1+"]);
  assert.match(web.line(), /^0 of 3 clients fully read\. Partly read: Client A \(list cut off\)\. Not read: Client B \(no key\), Client C \(ShipSidekick did not respond/);
  assert.doesNotMatch(web.line(), /Loading/);
  assert.strictEqual(web.text("side-connection"), "Connected · Client A (partly read)");
});

test("#117 clients that share a reason are named together, once", async () => {
  const web = await site(workspace([down("a"), noKey("b"), down("c")]));
  assert.strictEqual(web.line(), "0 of 3 clients fully read. Not read: Client A, Client C (ShipSidekick did not respond. Try again shortly), Client B (no key).");
});

test("#117 one failed store makes the all-clients count a minimum; the others keep their own numbers", async () => {
  const web = await site(workspace([full("a", 1), down("b"), full("c", 0)], [parcel("a")]));
  assert.strictEqual(web.counts()[0], "1+");
  assert.match(web.line(), /^2 of 3 clients fully read\. Not read: Client B/);
  web.choose("a"); assert.strictEqual(web.counts()[0], "1"); assert.strictEqual(web.line(), "");
  web.choose("b"); assert.deepStrictEqual(web.counts(), all("—"));
  web.choose("c"); assert.deepStrictEqual(web.counts(), all("0"));
});

test("#117 loading together with a failure stays loading for all clients", async () => {
  const web = await site(workspace([full("a", 1), down("b"), reading("c")], [parcel("a")]));
  assert.deepStrictEqual(web.counts(), all("…"));
  assert.match(web.text("showing"), /of … shipments/);
  assert.match(web.line(), /Loading: Client C\. Not read: Client B/);
  assert.ok(web.timers.some(t => t.ms === 5000), "checks again soon");
});

// Each of these is one client's entry that must never count as a complete read.
const without = key => { const s = full("a", 1); delete s[key]; return s; };
const UNCLEAR = { ...Object.fromEntries([undefined, null, "", "staging", ["test"]].map(v => ["environment = " + JSON.stringify(v), [full("a", 1, { environment: v })]])), "missing entry": [], "null entry": [null], "text entry": ["a"], "two entries": [full("a", 1), full("a", 1)], "good and failed entries": [full("a", 1), down("a")],
  "success with an error": [full("a", 1, { error_code: "unavailable", error: "x" })], "success with only an error text": [full("a", 1, { error: "x" })],
  "success still loading": [full("a", 1, { loading: true })], "loading as text": [full("a", 1, { loading: "false" })], "only loading, as text": [{ client_id: "a", loading: "true" }], "an error although rows came": [down("a")], "loading with a count": [{ ...reading("a"), shipments: 1 }],
  "loading with an error": [{ ...down("a"), loading: true }], "an error with a count": [{ ...down("a"), shipments: 1 }], "error code of the wrong kind": [{ client_id: "a", error_code: 7 }], "empty entry": [{ client_id: "a" }] };
for (const [key, values] of Object.entries({ shipments: [null, "1", -1, 1.5, 0, 2, true, [1]], truncated: [null, "false", 0, 1, {}], skipped_statuses: [null, "", "unknown", {}, [null], [""], [3]],
  fetched_at: [null, "", "soon", 5, "2026-12-29", "2026-02-30T10:00:00+00:00", "2026-12-29T10:00:00"] })) {
  UNCLEAR[key + " missing"] = [without(key)];
  for (const value of values) UNCLEAR[`${key} = ${JSON.stringify(value)}`] = [full("a", 1, { [key]: value })];
}
for (const [name, entries] of Object.entries(UNCLEAR)) {
  test(`#117 unclear answer, ${name}: a minimum with rows, — without`, async () => {
    const sources = [...entries, full("b", 0), full("c", 0)];
    const web = await site(workspace(sources, [parcel("a")], { not_connected: [] }));
    for (const client of ["all", "a"]) {
      web.choose(client);
      assert.deepStrictEqual(web.counts(), ["1+", "1+", "—", "—", "1+", "1+"], client);
      assert.match(web.line(), /Unclear: Client A/);
    }
    assert.match(web.csv()[1].at(-1), /^INCOMPLETE: server answer unclear/);
    assert.doesNotMatch(web.text("side-connection"), /Client A/);
    assert.match(web.notice(), /Client A 1\+ \(server answer unclear\)/);
    if (name === "an error although rows came") return;  // without rows this is a plain failed read
    const none = await site(workspace(sources.map(s => s?.shipments === 0 && s.client_id === "a" ? { ...s, shipments: 1 } : s), [], { not_connected: [] }), "a");
    assert.deepStrictEqual(none.counts(), all("—"));
    assert.match(none.table(), /answer for this client is unclear/);
  });
}

test("#117 a not-connected list that contradicts or cannot be read is unclear", async () => {
  for (const not_connected of [["a"], null, "a", {}, [["a"]], [null]]) {
    const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a")], { not_connected }), "a");
    assert.strictEqual(web.counts()[0], "1+", JSON.stringify(not_connected));
  }
  const listed = await site(workspace([full("b", 0), full("c", 0)], [], { not_connected: ["a"] }), "a");
  assert.match(listed.table(), /Not connected/);
});

test("#117 an answer without any source list is never complete", async () => {
  for (const sources of [undefined, null, {}, "x"]) {
    const web = await site({ ...workspace([]), sources });
    assert.deepStrictEqual(web.counts(), all("—"));
    assert.match(web.table(), /Not loaded/);
  }
});

test("#117 a shipment for an unknown client is excluded everywhere and makes all clients incomplete", async () => {
  for (const client_id of ["zz", null, undefined, 7, "A", "constructor"]) {
    const stray = parcel("a", "critical", { client_id, tracking_number: "FOREIGN-9", order_number: "#FOREIGN" });
    const web = await site(workspace(everyClient(id => full(id, id === "a" ? 1 : 0)), [parcel("a"), stray]));
    web.show("all");
    assert.deepStrictEqual(web.counts(), ["1+", "1+", "—", "—", "1+", "1+"], String(client_id));
    assert.match(web.line(), /1 shipment came back without a known client and is not shown/);
    for (const client of ["all", "a", "b"]) {
      web.choose(client);
      assert.ok(!web.table().includes("FOREIGN"));
      assert.ok(!JSON.stringify(web.csv()).includes("FOREIGN"));
    }
    web.choose("all");
    assert.ok(web.csv().slice(1).every(row => /ALL-CLIENTS LIST INCOMPLETE/.test(row.at(-1))));
    web.choose("a");
    assert.strictEqual(web.counts()[0], "1");
    assert.ok(web.csv().slice(1).every(row => !/ALL-CLIENTS/.test(row.at(-1))));
  }
});

test("#117 a row the page cannot use is left out and its client is unclear", async () => {
  for (const bad of [{ tier: "constructor" }, { tier: null }, { id: null }, { carrier: null }, { days: null }, { days: "6" }]) {
    const web = await site(workspace([full("a", 2), full("b", 0), full("c", 0)], [parcel("a"), parcel("a", "watch", { ...bad, tracking_number: "BROKEN" })]), "a");
    assert.strictEqual(web.counts()[0], "1+", JSON.stringify(bad));
    assert.ok(!web.table().includes("BROKEN"));
  }
  const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a"), null, "x"]));
  assert.strictEqual(web.counts()[0], "1+");
});

test("#117 an unusable row counts against its client even when the server's count matches the good rows", async () => {
  const rows = () => [parcel("a"), parcel("a", "watch", { tier: "odd" })];
  const ssk = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], rows()));
  const live = await site({ mode: "live", clients: ROSTER, not_connected: [], shipments: rows(), as_of: READ });
  for (const web of [ssk, live]) for (const client of ["all", "a"]) { web.choose(client); assert.strictEqual(web.counts()[0], "1+"); }
});

test("#117 shipment details never open a row without a known client", async () => {
  const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("zz", "watch", { id: 900001 }), parcel("a")]));
  web.run("details(900001)");
  assert.strictEqual(web.state.selected, null);
});

test("#117 an unusable client or shipment list is a failed refresh and keeps the last good data", async () => {
  const good = () => workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a")]);
  for (const bad of [null, [], {}, { ...good(), clients: undefined }, { ...good(), clients: [] }, { ...good(), clients: [null] }, { ...good(), clients: [{ id: "a" }] },
    { ...good(), clients: [...ROSTER, ROSTER[0]] }, { ...good(), clients: [...ROSTER, { id: "a", name: "Client D" }] }, { ...good(), clients: [...ROSTER, { id: "d", name: "Client A" }] }, { ...good(), clients: [{ id: "all", name: "X" }] }, { ...good(), clients: [{ id: " ", name: "X" }] },
    { ...good(), shipments: null }, { ...good(), shipments: {} }, { ...good(), shipments: "" }, { ...good(), shipments: "x" }, { ...good(), mode: "other" }]) {
    const web = await site(good());
    await web.refresh(bad);
    assert.strictEqual(web.counts()[0], "1", JSON.stringify(bad)?.slice(0, 80));
    assert.match(web.text("as-of"), /Update failed/);
    assert.strictEqual(web.csv(), null);
    const first = await site(bad);
    assert.match(first.table(), /Unable to load shipments/);
    assert.strictEqual(first.state.data, null);
  }
});

test("#117 a filter that finds nothing is 0 in a full read and — in a partial one", async () => {
  for (const [entry, expected, words] of [[full("a", 1), "0", "No shipments match"], [cut("a", 1), "—", "None found in what was read"]]) {
    const web = await site(workspace([entry, full("b", 0), full("c", 0)], [parcel("a")]), "a");
    for (const change of [{ search: "nothing" }, { search: "", carrier: "ups" }, { carrier: "all", filter: "never" }]) {
      Object.assign(web.state, change); web.run("render()");
      assert.strictEqual(web.text("queue-total"), expected, JSON.stringify(change));
      assert.match(web.table(), new RegExp(words));
    }
  }
});

test("#117 the notes about left-out and unconfirmed shipments stay, labelled as counts from what was read", async () => {
  const web = await site(workspace([cut("a", 0, { left_out: 5, order_date_unknown: 2 }), full("b", 0), full("c", 0)]));
  assert.match(web.notice(), /From the shipments actually read: 5 left out: ordered or shipped before 2026.*2 kept with an unconfirmed order date/);
  for (const left_out of [undefined, null, "5", -1]) {
    const odd = await site(workspace([full("a", 0, { left_out }), full("b", 0), full("c", 0)]));
    assert.match(odd.notice(), /Left-out count not reported for Client A/);
    assert.doesNotMatch(odd.notice(), /NaN|undefined|left out:/);
  }
});

test("#117 delivered is not counted when it was never asked for", async () => {
  const web = await site(workspace(everyClient(id => full(id, 0))));
  assert.doesNotMatch(web.text("monitoring-count"), /delivered/);
});

test("#117 sample mode keeps its numbers; a client without a source stays not connected", async () => {
  const web = await site({ mode: "demo", clients: ROSTER, not_connected: ["c"], shipments: [parcel("a"), parcel("b", "delivered")], as_of: READ });
  assert.deepStrictEqual(web.counts(), ["1", "1", "0", "0", "1", "1"]);
  assert.strictEqual(web.text("monitoring-count"), "0 under 5 days · 1 delivered");
  assert.strictEqual(web.line(), "");
  web.choose("c");
  assert.deepStrictEqual(web.counts(), all("—"));
  assert.match(web.table(), /Not connected/);
  web.choose("all");
  const rows = web.csv();
  assert.match(web.files.at(-1).name, /^SAMPLE-/);
  assert.ok(rows.slice(1).every(r => /^(COVERAGE ONLY; )?SAMPLE DATA/.test(r.at(-1))));
  assert.match(rows.at(-1).at(-1), /NOT LOADED/);
});

const HEAD = ["client", "order_number", "tracking_number", "carrier", "carrier_status", "fulfillment_status", "shipped_at", "last_movement_at", "days_without_movement", "priority", "case_status", "client_data"];
const blank = Array(10).fill("");
test("#117 CSV: every selected client has a record that says how complete it is", async () => {
  const web = await site(workspace([full("a", 1), cut("b", 1), down("c")], [parcel("a"), parcel("b", "monitoring")]));
  const rows = web.csv();
  assert.deepStrictEqual(rows[0], HEAD);
  assert.strictEqual(rows[1].at(-1), `SERVER-REPORTED FULL READ of open shipments at ${READ}`);
  assert.deepStrictEqual(rows[2], ["Client B", ...blank, `COVERAGE ONLY; INCOMPLETE: list cut off, read at ${READ}; NO MATCHING ROWS IN WHAT WAS READ`]);
  assert.deepStrictEqual(rows[3], ["Client C", ...blank, "COVERAGE ONLY; NOT LOADED: ShipSidekick did not respond. Try again shortly."]);
  assert.strictEqual(rows.length, 4);
});

test("#117 CSV: a full read with nothing to show, and a server list that misses a client", async () => {
  const web = await site(workspace([full("a", 0), full("b", 0)]));
  const rows = web.csv();
  assert.deepStrictEqual(rows[1], ["Client A", ...blank, `COVERAGE ONLY; SERVER-REPORTED FULL READ of open shipments at ${READ}; NO ROWS MATCH THIS VIEW`]);
  assert.deepStrictEqual(rows[3], ["Client C", ...blank, "COVERAGE ONLY; INCOMPLETE: server answer unclear; NO MATCHING ROWS IN WHAT WAS READ"]);
});

test("#117 CSV: one client's file never holds another client", async () => {
  const web = await site(workspace([full("a", 1), cut("b", 1), down("c")], [parcel("a"), parcel("b")]), "b");
  const rows = web.csv();
  assert.deepStrictEqual(rows.slice(1).map(r => r[0]), ["Client B"]);
  assert.ok(!JSON.stringify(rows).includes("Client A"));
});

test("#117 CSV: live mode says completeness is not proven", async () => {
  const web = await site({ mode: "live", clients: ROSTER, not_connected: ["c"], shipments: [parcel("a")], as_of: READ });
  const rows = web.csv(), words = "NOT PROVEN: live feeds have no completeness record";
  assert.strictEqual(rows[1].at(-1), words);
  assert.match(rows[2].at(-1), new RegExp("^COVERAGE ONLY; " + words + "; NO MATCHING ROWS"));
  assert.match(rows[3].at(-1), /^COVERAGE ONLY; NOT LOADED/);
  assert.strictEqual(web.counts()[0], "1");
});

test("#117 CSV: unsafe text in a name or a reason cannot become a formula", async () => {
  const clients = [{ id: "a", name: '=HYPERLINK("x")' }, ...ROSTER.slice(1)];
  const web = await site(workspace([{ client_id: "a", error_code: "unavailable", error: 'bad "quote"' }, full("b", 0), full("c", 0)], [], { clients }), "a");
  web.csv();
  const line = web.files.at(-1).text.split("\r\n")[1];
  assert.ok(line.startsWith(`"'=HYPERLINK(""x"")"`), line);
  assert.ok(line.endsWith(`"COVERAGE ONLY; NOT LOADED: bad ""quote"""`), line);
});

test("#117 export is off while a selected client is loading, and only then", async () => {
  const web = await site(workspace([full("a", 1), reading("b"), full("c", 0)], [parcel("a")]));
  for (const [client, off] of [["all", true], ["b", true], ["a", false]]) {
    web.choose(client);
    assert.strictEqual(web.cells["export-button"].disabled, off, client);
    assert.strictEqual(web.csv() === null, off, client);
    assert.strictEqual(/still loading/.test(web.text("export-note")) && !web.cells["export-note"].hidden, off, client);
  }
});

test("#117 a failed first load has nothing to show or export, then recovers", async () => {
  const web = await site(new Error("offline"));
  assert.strictEqual(web.cells["export-button"].disabled, true);
  assert.match(web.text("export-note"), /Export is off until the page updates again/);
  assert.strictEqual(web.csv(), null);
  assert.ok(!zeroShown({ ...web, notice: () => "", missing: () => "" }));
  await web.refresh(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a")]));
  assert.strictEqual(web.counts()[0], "1");
  assert.strictEqual(web.cells["export-button"].disabled, false);
  assert.strictEqual(web.cells["export-note"].hidden, true);
  assert.strictEqual(web.cells["load-error"].hidden, true);
  assert.strictEqual(web.cells["client-select"].options.length, 3);
});

test("#117 a failed refresh keeps the data and its original read time, and turns export off until one succeeds", async () => {
  const good = at => workspace(everyClient(id => full(id, id === "a" ? 1 : 0, { fetched_at: at })), [parcel("a")], { as_of: at });
  const web = await site(good(READ));
  const read = web.run(`date(${JSON.stringify(READ)},true)`), later = web.run(`date(${JSON.stringify(LATER)},true)`);
  await web.refresh(new Error("offline"));
  assert.strictEqual(web.counts()[0], "1");
  assert.match(web.text("as-of"), /Update failed — data may be stale/);
  assert.ok(web.text("as-of").includes(read), web.text("as-of"));
  web.choose("a"); web.show("all");
  assert.strictEqual(web.cells["export-button"].disabled, true, "drawing again does not turn it back on");
  assert.strictEqual(web.csv(), null, "the function checks too");
  await web.refresh(good(LATER));
  assert.ok(web.text("as-of").includes(later) && !/failed/.test(web.text("as-of")));
  assert.strictEqual(web.cells["export-button"].disabled, false);
  assert.ok(web.csv()[1].at(-1).includes(LATER));
});

test("#117 when no store was read the page never shows a read time", async () => {
  for (const make of [down, noKey, reading]) {
    const web = await site(workspace(everyClient(make), [], { as_of: new Date().toISOString() }));
    assert.strictEqual(web.text("as-of"), "Nothing read yet");
    await web.refresh(new Error("offline"));
    assert.match(web.text("as-of"), /Update failed/);
    assert.doesNotMatch(web.text("as-of"), /just now|ago/);
  }
});

test("#117 the read time is the oldest store actually read, whatever as_of says", async () => {
  const web = await site(workspace([full("a", 0, { fetched_at: LATER }), full("b", 0), down("c")], [], { as_of: LATER }));
  assert.ok(web.text("as-of").includes(web.run(`date(${JSON.stringify(READ)},true)`)));
});

test("#117 a late answer or failure from an older refresh changes nothing", async () => {
  const make = n => workspace(everyClient(id => full(id, id === "a" ? n : 0)), Array.from({ length: n }, () => parcel("a")));
  const web = await site(make(1));
  for (const late of ["answer", "fail"]) {
    web.run("load();load()");
    const [older, newer] = web.requests.slice(-2);
    newer.answer(make(2)); await flush(); await flush();
    late === "fail" ? older.fail(new Error("late")) : older.answer(make(3)); await flush(); await flush();
    assert.strictEqual(web.counts()[0], "2");
    assert.doesNotMatch(web.text("as-of"), /failed/);
    assert.strictEqual(web.cells["export-button"].disabled, false);
  }
  web.run("load();load()");
  const [older, newer] = web.requests.slice(-2);
  newer.fail(new Error("offline")); await flush(); await flush();
  older.answer(make(4)); await flush(); await flush();
  assert.strictEqual(web.counts()[0], "2");
  assert.match(web.text("as-of"), /Update failed/);
  assert.strictEqual(web.csv(), null);
});

test("#117 a store goes from — to its number and back", async () => {
  const bad = workspace([down("a"), full("b", 0), full("c", 0)]), good = workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a")]);
  const web = await site(bad, "a");
  assert.strictEqual(web.counts()[0], "—");
  await web.refresh(good); assert.strictEqual(web.counts()[0], "1");
  await web.refresh(bad); assert.deepStrictEqual(web.counts(), all("—"));
});

test("#117 a chosen client that leaves the client list is not read, never 0", async () => {
  const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a")]), "a");
  await web.refresh(workspace([full("b", 0), full("c", 0)], [], { clients: ROSTER.slice(1) }));
  assert.deepStrictEqual(web.counts(), all("—"));
  assert.match(web.line(), /no longer on the client list/);
  assert.strictEqual(web.csv(), null);
});

test("#117 the export button starts off, and the page has a place for both messages", () => {
  const html = fs.readFileSync(require("node:path").join(__dirname, "templates/workspace.html"), "utf8");
  assert.match(html, /id="export-button" disabled/);
  assert.match(html, /id="coverage-line"[^>]*role="status"[^>]*hidden/);
  assert.match(html, /id="export-note"[^>]*hidden/);
  assert.ok(html.indexOf('id="movement-section"') < html.indexOf('id="export-note"'), "not shown on other sections");
  assert.ok(html.indexOf('id="coverage-line"') < html.indexOf('id="shipment-rows"'));
});

// PR #118 review: rows that share an ID, malformed row fields, and coverage-only records.
const detail = web => web.cells["detail-content"]?.innerHTML ?? "";
test("#117 two clients' rows with one ID: neither is shown or opened, and neither client is complete", async () => {
  for (const order of [["a", "b"], ["b", "a"]]) {
    const rows = [...order.map(c => parcel(c, "watch", { id: 900001, tracking_number: "SHARED-" + c })), parcel("b")];
    const web = await site(workspace([full("a", 1), full("b", 2), full("c", 0)], rows));
    for (const [client, expected] of [["all", "1+"], ["a", "—"], ["b", "1+"]]) {
      web.choose(client);
      assert.strictEqual(web.counts()[0], expected, client);
      assert.match(web.line(), /Unclear/);
      web.run("details(900001)");
      assert.strictEqual(web.state.selected, null);
      assert.ok(!(detail(web) + web.table() + JSON.stringify(web.csv())).includes("SHARED"));
    }
    web.choose("c"); assert.strictEqual(web.counts()[0], "0", "another client is not affected");
  }
});

test("#117 a repeated ID within one client, or shared with an unknown or unusable row, is ambiguous too", async () => {
  for (const other of [parcel("a"), parcel("zz"), parcel("a", "odd")]) {
    const web = await site(workspace([full("a", other.client_id === "a" ? 2 : 1), full("b", 0), full("c", 0)], [parcel("a", "watch", { id: 900002 }), { ...other, id: 900002 }]), "a");
    assert.strictEqual(web.counts()[0], "—");
    web.run("details(900002)");
    assert.strictEqual(web.state.selected, null);
  }
});

test("#117 details open only for the chosen client", async () => {
  const web = await site(workspace([full("a", 1), full("b", 1), full("c", 0)], [parcel("a", "watch", { id: 900003, tracking_number: "ONLY-A" }), parcel("b")]), "b");
  web.run("details(900003)");
  assert.strictEqual(web.state.selected, null);
  for (const client of ["a", "all"]) {
    web.choose(client); web.state.selected = null; web.run("details(900003)");
    assert.strictEqual(web.state.selected, 900003);
    assert.match(detail(web), /ONLY-A/);
  }
});

const TEXT = ["order_number", "tracking_number", "carrier_status", "fulfillment_status", "case_status", "notes", "reason", "anchor_source", "tracking_url", "ssk_id"];
const DATES = ["shipped_at", "label_created_at", "last_movement_at", "last_received_at", "anchor_at", "reviewed_at"];
const BROKEN = [...TEXT.flatMap(k => [{ toString: null }, 5, [], true, "\ud800"].map(v => [k, v])), ...DATES.flatMap(k => [{ toString: null }, 5, "soon", "5", "2026-99-99", true].map(v => [k, v])),
  ...[undefined, null, "false", 0].map(v => ["never_scanned", v]), ...[["critical"], { toString: null }, 5].map(v => ["tier", v]), ["days", { toString: null }], ["days", -1], ["id", 1.5], ["id", 2 ** 60],
  ...["x", {}, [null], ["x"], [5], [{ description: {} }], [{ at: "soon" }], [{ at: {} }], ...["false", "true", 0, 1, {}, []].map(movement => [{ description: "Label created", at: READ, movement }])].map(v => ["events", v]), ...["x", {}, [null], [5], [{ name: {} }], [{ sku: 5 }], [{ qty: "2" }]].map(v => ["items", v])];
test("#117 a refresh with any malformed row field never replaces good rows with a plain number", async () => {
  for (const [key, value] of BROKEN) {
    const name = `${key} = ${JSON.stringify(value)}`;
    const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a")]));
    const bad = parcel("a", "watch", { tracking_number: "BROKEN", [key]: value });
    await web.refresh(workspace([full("a", 2, { fetched_at: LATER }), full("b", 0), full("c", 0)], [parcel("a"), bad]));
    for (const client of ["all", "a"]) for (const filter of ["exceptions", "all", "never"]) {
      web.choose(client); web.show(filter);
      assert.strictEqual(web.counts()[0], "1+", name);
      assert.ok(!web.table().includes("BROKEN"), name);
    }
    assert.match(web.line(), /Unclear: Client A/, name);
    assert.strictEqual(web.cells["load-error"].hidden, true, name);
    await web.refresh(workspace([full("a", 2), full("b", 0), full("c", 0)], [parcel("a"), parcel("a")]));
    assert.strictEqual(web.counts()[0], "2", name);
  }
});

test("#117 a row that has no age may only have an empty one", async () => {
  for (const tier of ["data_gap", "delivered", "cancelled"]) for (const [days, expected] of [[null, "1"], [undefined, "1"], ["6", "—"], [{ toString: null }, "—"], [-1, "—"]]) {
    const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a", tier, { ...NONE, shipped_at: null, days })]), "a");
    web.show("all");
    assert.strictEqual(web.text("queue-total"), expected, tier + JSON.stringify(days));
  }
});

test("#117 a malformed first answer is a minimum too, and later failures keep it", async () => {
  const web = await site(workspace([full("a", 2), full("b", 0), full("c", 0)], [parcel("a"), parcel("a", "watch", { tracking_number: { toString: null } })]));
  assert.strictEqual(web.counts()[0], "1+");
  await web.refresh(new Error("offline"));
  assert.strictEqual(web.counts()[0], "1+");
  assert.match(web.text("as-of"), /Update failed/);
});

test("#117 a row with its optional fields missing or empty is still a normal shipment", async () => {
  for (const empty of [undefined, null, ""]) {
    const row = parcel("a", "data_gap", { days: null, ...Object.fromEntries([...TEXT, ...DATES].map(k => [k, empty])), never_scanned: true });
    if (empty !== "") Object.assign(row, { events: empty, items: empty });
    const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [row]), "a");
    web.show("all");
    assert.deepStrictEqual([web.text("queue-total"), web.line()], ["1", ""]);
    web.run(`details(${row.id})`);
    assert.strictEqual(web.state.selected, row.id);
  }
});

test("#117 details show a full row's events", async () => {
  const row = parcel("a", "watch", { events: [{ at: READ, status: "in_transit", description: "Arrived", movement: true }], items: [{ sku: "S", name: "N", qty: 2 }] });
  const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [row]), "a");
  assert.strictEqual(web.counts()[0], "1");
  web.run(`details(${row.id})`);
  assert.match(detail(web), /Arrived/);
});

test("#117 if drawing a new answer fails, everything goes back to the last good answer", async () => {
  const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a", "watch", { tracking_number: "GOOD" })]));
  const seen = () => [web.counts(), web.missing(), web.table(), web.notice(), web.text("side-connection"), web.text("showing"), web.line()];
  const before = seen(), data = web.state.data;
  assert.ok(web.csv());
  for (const step of ["updateExport", "showReadTime", "showSources", "amount"]) {
    web.run(`{ const real = ${step}; ${step} = (...x) => { if (state.data?.queue_start === "bad") throw new Error("drawing failed"); return real(...x); }; }`);
    await web.refresh(workspace([full("a", 2, { fetched_at: LATER }), full("b", 0), full("c", 0)], [parcel("a"), parcel("a")], { queue_start: "bad" }));
    assert.strictEqual(web.state.data, data, step);
    assert.deepStrictEqual(seen(), before, step);
    assert.match(web.text("as-of"), /Update failed/);
    assert.ok(web.text("as-of").includes(web.run(`date(${JSON.stringify(READ)},true)`)));
    assert.match(web.text("load-error"), /drawing failed/);
    assert.strictEqual(web.csv(), null);
    web.choose("a"); web.choose("all");
    assert.deepStrictEqual(seen(), before, "still the good data when drawn again");
  }
  await web.refresh(workspace([full("a", 2), full("b", 0), full("c", 0)], [parcel("a"), parcel("a")]));
  assert.strictEqual(web.counts()[0], "2");
  assert.ok(web.csv());
});

test("#117 if drawing the very first answer fails, no number stays on the page", async () => {
  const web = await site();
  web.run(`{ const real = updateExport; updateExport = view => { if (state.data?.queue_start === "bad") throw new Error("drawing failed"); return real(view); }; }`);
  web.requests[0].answer(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a")], { queue_start: "bad" })); await flush(); await flush();
  assert.strictEqual(web.state.data, null);
  assert.deepStrictEqual(web.counts(), all("—"));
  assert.ok(!/\d/.test(web.missing() + web.text("showing") + web.text("monitoring-count") + web.notice() + web.table().replace(/<[^>]*>/g, "")));
  assert.strictEqual(web.csv(), null);
  await web.refresh(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a")]));
  assert.strictEqual(web.counts()[0], "1");
  assert.strictEqual(web.cells["client-select"].options.length, 3, "clients are listed once");
});

test("#117 other malformed parts of an answer never stop the page or show nonsense", async () => {
  for (const extra of [{ queue_start: { toString: null } }, { queue_start: null }, { shopify_orders: 5 }, { shopify_orders: {} }, { daily_orders: 5 }, { as_of: { toString: null } }]) {
    const row = parcel("a", "watch", { ssk_id: "x" });
    const web = await site(workspace([full("a", 1, { left_out: 2 }), full("b", 0), full("c", 0)], [row], extra));
    assert.strictEqual(web.counts()[0], "1", JSON.stringify(extra));
    assert.doesNotMatch(web.notice(), /NaN|undefined|null/);
    web.run(`details(${row.id})`);
    assert.strictEqual(web.state.selected, row.id);
  }
  for (const as_of of [undefined, null, "soon", { toString: null }]) {
    const web = await site({ mode: "live", clients: ROSTER, not_connected: [], shipments: [parcel("a")], as_of });
    assert.strictEqual(web.counts()[0], "1");
    assert.strictEqual(web.text("as-of"), "Queue calculated · time not reported");
  }
});

test("#117 CSV: a real shipment without a tracking number can be told from a coverage-only record", async () => {
  const web = await site(workspace([full("a", 1), cut("b", 0), down("c")], [parcel("a", "critical", { tracking_number: "", order_number: null })]));
  assert.strictEqual(web.counts()[0], "1+");
  const rows = web.csv().slice(1), shipments = rows.filter(r => !r.at(-1).startsWith("COVERAGE ONLY; "));
  assert.deepStrictEqual(shipments.map(r => [r[0], r[2], r[3], r[9]]), [["Client A", "", "usps", "critical"]]);
  assert.deepStrictEqual(rows.filter(r => r.at(-1).startsWith("COVERAGE ONLY; ")).map(r => r[0]), ["Client B", "Client C"]);
  const clear = await site(workspace([full("a", 0), full("b", 0), full("c", 0)]));
  assert.ok(clear.csv().slice(1).every(r => /^COVERAGE ONLY; SERVER-REPORTED FULL READ/.test(r.at(-1))));
});

test("#117 the README tells people to count by the marker, not by the tracking number", () => {
  const text = fs.readFileSync(require("node:path").join(__dirname, "README.md"), "utf8").replace(/\s+/g, " ");
  assert.match(text, /starts with `COVERAGE ONLY`/);
  assert.doesNotMatch(text, /it has no tracking number, so do not count it/);
});

// Second PR #118 review: values that only look right, and returning completely to the page before a failure.
test("#117 a tier that is not plain text is never a false all-clear", async () => {
  for (const extra of [[], [parcel("a")]]) {
    const odd = parcel("a", "critical", { tier: ["critical"], days: 10, tracking_number: "ODD" });
    const web = await site(workspace([full("a", 1 + extra.length), full("b", 0), full("c", 0)], [odd, ...extra]));
    for (const client of ["all", "a"]) for (const filter of ["exceptions", "all"]) {
      web.choose(client); web.show(filter);
      assert.strictEqual(web.counts()[0], extra.length ? "1+" : "—");
      assert.ok(!web.counts().includes("0") && !web.table().includes("ODD") && !/No shipments match/.test(web.table()));
      assert.match(web.line(), /Unclear: Client A/);
      assert.match(web.csv()[1].at(-1), /INCOMPLETE: server answer unclear/);
    }
  }
});

test("#117 a row that contradicts itself is left out", async () => {
  const wrong = [["monitoring", { days: 12 }], ["monitoring", { days: 5 }], ["watch", { days: 4 }], ["watch", { days: 7 }], ["urgent", { days: 6 }], ["urgent", { days: 10 }], ["critical", { days: 9 }],
    ["watch", { never_scanned: true }], ["watch", { last_movement_at: null }], ["delivered", { carrier_status: "in_transit" }], ["cancelled", { carrier_status: "in_transit" }], ["watch", { carrier_status: "delivered" }], ["watch", { carrier_status: "cancelled" }]];
  for (const [tier, extra] of wrong) {
    const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a", tier, extra)]), "a");
    assert.deepStrictEqual(web.counts(), all("—"), tier + JSON.stringify(extra));
  }
  for (const [tier, days] of [["monitoring", 0], ["monitoring", 4], ["watch", 5], ["watch", 6], ["urgent", 7], ["urgent", 9], ["critical", 10], ["critical", 400]]) {
    const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a", tier, { days })]), "a");
    web.show("all");
    assert.strictEqual(web.text("queue-total"), "1", tier + days);
  }
});

test("#117 details call a scan physical only when the server says exactly that", async () => {
  for (const [movement, words] of [[true, "Physical scan"], [false, "Does not reset movement clock"], [undefined, "Scan type not reported"], [null, "Scan type not reported"]]) {
    const row = parcel("a", "watch", { events: [{ description: "Label created", at: READ, movement }] });
    const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [row]), "a");
    web.run(`details(${row.id})`);
    const found = ["Physical scan", "Does not reset movement clock", "Scan type not reported"].filter(w => detail(web).includes(w));
    assert.deepStrictEqual(found, [words]);
  }
});

test("#117 details and the table never print code or 'undefined' for an unusual value", async () => {
  const row = parcel("a", "data_gap", { days: undefined, shipped_at: null, carrier: "constructor", carrier_status: "constructor", case_status: "constructor" });
  const web = await site({ mode: "demo", clients: ROSTER, not_connected: [], shipments: [row], as_of: READ }, "a");
  web.show("all"); web.run(`details(${row.id})`);
  assert.doesNotMatch(web.table() + detail(web), /native code|undefined days|function/);
  assert.match(detail(web), /Date needed/);
});

const good12 = () => workspace([full("a", 12), full("b", 0), full("c", 0)], Array.from({ length: 12 }, (_, i) => parcel("a", "watch", { tracking_number: "ROW" + i })));
const breakDraw = (web, step = "updateExport") => web.run(`{ const real = ${step}; ${step} = (...x) => { real(...x); if (state.data?.queue_start === "bad") throw new Error("drawing failed"); }; }`);
test("#117 a failed drawing returns to the same page of the table", async () => {
  const web = await site(good12());
  web.state.page = 2; web.run("render()"); breakDraw(web);
  const before = [web.table(), web.text("page-number"), web.text("showing")];
  assert.strictEqual(before[1], "2 / 2");
  await web.refresh(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a")], { queue_start: "bad" }));
  assert.strictEqual(web.state.page, 2);
  assert.deepStrictEqual([web.table(), web.text("page-number"), web.text("showing")], before);
  await web.refresh(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a")]));
  assert.strictEqual(web.text("page-number"), "1 / 1");
});

const MODES = {
  demo: { mode: "demo", clients: ROSTER, not_connected: ["c"], shipments: [parcel("a")], as_of: READ },
  live: { mode: "live", clients: ROSTER, not_connected: ["c"], shipments: [parcel("a")], as_of: READ },
  ssk: workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a")]) };
const banner = web => [web.cells["mode-notice"].querySelector("strong").textContent, web.notice(), web.text("side-connection"), web.cells["setup-button"].hidden, web.text("as-of").replace(/\(.*\)/, ""), web.text("monitoring-count")];
const START = { demo: ["Sample workspace", "Illustrative shipments only. Live carrier tracking is not connected.", "Not connected", false], live: ["Live workspace", "Check each client’s tracking feed before relying on coverage.", "Verify client feeds", false] };
test("#117 the notice, sidebar and setup button always match the data on screen, whatever came before", async () => {
  const html = fs.readFileSync(require("node:path").join(__dirname, "templates/workspace.html"), "utf8");
  for (const words of START.demo.slice(0, 3)) assert.ok(html.includes(words), words);
  for (const [name, answer] of Object.entries(MODES)) {
    const fresh = banner(await site(answer));
    if (START[name]) assert.deepStrictEqual(fresh.slice(0, 4), START[name]);
    const failed = await site(new Error("offline"));
    assert.match(banner(failed)[0], /not loaded/);
    await failed.refresh(answer);
    assert.deepStrictEqual(banner(failed), fresh, "first failure, then " + name);
    assert.strictEqual(failed.counts()[0], "1");
    for (const [other, next] of Object.entries(MODES)) {
      const web = await site(answer);
      breakDraw(web);
      await web.refresh({ ...next, queue_start: "bad" });
      assert.deepStrictEqual(banner(web).filter((_, i) => i !== 4), fresh.filter((_, i) => i !== 4), `${name}, failed ${other}, back to ${name}`);
      assert.ok(web.text("as-of").includes("Update failed") && web.text("as-of").includes(fresh[4].trim()));
      await web.refresh(next);
      assert.deepStrictEqual(banner(web), banner(await site(next)), `${name} to ${other}`);
    }
  }
});

test("#117 a failed drawing leaves nothing of the new answer in the page's memory", async () => {
  const web = await site(good12());
  web.state.page = 2; web.state.search = "ROW"; web.state.filter = "all"; web.run("render()"); breakDraw(web);
  const { refresh, stale, ...before } = { ...web.state };
  await web.refresh(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a")], { queue_start: "bad" }));
  const { refresh: r, stale: s, ...after } = { ...web.state };
  for (const key of Object.keys(before)) assert.strictEqual(after[key], before[key], key);
  assert.strictEqual(s, true);
});

// Independent review before the third submission.
const stored = (shipments, not_connected, mode = "live") => ({ mode, clients: ROSTER, not_connected, shipments, as_of: READ });
test("#117 live and sample mode: a client listed as not connected that has shipments is unclear", async () => {
  for (const mode of ["live", "demo"]) {
    const web = await site(stored([parcel("a"), parcel("c")], ["c"], mode));
    assert.strictEqual(web.counts()[0], "2+");
    assert.match(web.line(), /Unclear: Client C/);
    assert.match(web.csv().find(r => r[0] === "Client C").at(-1), /INCOMPLETE: server answer unclear/);
    web.choose("c"); assert.strictEqual(web.counts()[0], "1+");
    web.choose("a"); assert.strictEqual(web.counts()[0], "1");
  }
});

test("#117 live and sample mode: no usable not-connected list, or no connected client at all, is never 0", async () => {
  for (const mode of ["live", "demo"]) for (const not_connected of [undefined, null, "c", [1], ["a", "b", "c"]]) {
    const web = await site(stored([], not_connected, mode));
    for (const client of ["all", "c"]) {
      web.choose(client);
      assert.deepStrictEqual(web.counts(), all("—"), `${mode} ${JSON.stringify(not_connected)} ${client}`);
      assert.doesNotMatch(web.table(), /No shipments match/);
    }
  }
});

test("#117 CSV: live and sample mode name a client whose answer is unclear", async () => {
  for (const [mode, words] of [["live", "NOT PROVEN: live feeds have no completeness record"], ["demo", "SAMPLE DATA"]]) {
    const web = await site(stored([parcel("a"), parcel("a", "watch", { days: 99 })], [], mode), "a");
    assert.strictEqual(web.csv()[1].at(-1), words + "; INCOMPLETE: server answer unclear");
  }
});

test("#117 a refresh that never answers ends as a failure before the next one starts", async () => {
  const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a")]));
  web.run("load()");
  const limit = web.requests.at(-1).options.signal.ms;
  assert.ok(limit >= 30000 && limit < 60000, String(limit));
  web.requests.at(-1).fail(Object.assign(new Error("signal timed out"), { name: "TimeoutError" })); await flush(); await flush();
  assert.match(web.text("load-error"), /took too long/);
  assert.match(web.text("as-of"), /Update failed/);
  assert.strictEqual(web.csv(), null);
  assert.strictEqual(web.counts()[0], "1");
});

test("#117 CSV: a formula hidden behind a line break, space or full-width sign is made plain text", async () => {
  for (const start of ["\n", "\r\n", " ", "\t", "", "\u3000"]) for (const sign of ["=", "+", "-", "@", "\uff1d"]) {
    const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a", "watch", { order_number: start + sign + "1" })]), "a");
    web.csv();
    assert.ok(web.files.at(-1).text.includes(`,"'${start}${sign}1",`), JSON.stringify(start + sign));
  }
  const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a", "watch", { order_number: "#1=2" })]), "a");
  assert.strictEqual(web.csv()[1][1], "#1=2");
});

// Third PR #118 review: a tier its own dates disagree with, and the two automatic timers overlapping.
test("#117 a tier that the row's own scan, dates or status contradict is never a false all-clear", async () => {
  const wrong = [
    ["data_gap", { days: 12, last_movement_at: "2026-12-17T10:00:00+00:00", never_scanned: false }],  // the reviewer's row
    ["data_gap", { days: 12, last_movement_at: null, never_scanned: true, carrier_status: "pre_transit" }],
    ["data_gap", { days: 12, ...NONE, shipped_at: null, label_created_at: daysBefore(12), carrier_status: "pre_transit" }],
    ["data_gap", { days: null }], ["data_gap", { days: 3, ...NONE, shipped_at: null }],
    ["critical", NONE], ["monitoring", NONE], ["monitoring", { ...NONE, carrier_status: "unknown" }], ["monitoring", { ...NONE, carrier_status: null }],
    ["monitoring", { ...NONE, shipped_at: null, carrier_status: "pre_transit" }],
    ["monitoring", { last_movement_at: daysBefore(12) }], ["watch", { last_movement_at: daysBefore(7.5) }],
    ["monitoring", { ...NONE, carrier_status: "pre_transit", shipped_at: daysBefore(12) }],
    ["monitoring", { last_movement_at: daysBefore(12).slice(0, 19) }], ["monitoring", { last_movement_at: daysBefore(12).slice(0, 10) }],
    ["watch", { last_movement_at: daysBefore(7 + 1 / 24).slice(0, 19) }],  // no zone means UTC, near the end of a day
    ["delivered", { days: null }]];
  for (const [tier, extra] of wrong) for (const others of [[], [parcel("a")]]) {
    const odd = parcel("a", tier, { ...extra, tracking_number: "ODD" }), at = JSON.stringify([tier, extra]);
    const web = await site(workspace([full("a", 1 + others.length), full("b", 0), full("c", 0)], [odd, ...others]));
    for (const client of ["all", "a"]) for (const filter of ["exceptions", "all", "data_gap"]) {
      web.choose(client); web.show(filter);
      assert.strictEqual(web.counts()[0], others.length ? "1+" : "—", at);
      assert.ok(!web.counts().includes("0") && !web.table().includes("ODD") && !/No shipments match/.test(web.table()), at);
      assert.match(web.line(), /Unclear: Client A/);
      const mine = web.csv().filter(r => r[0] === "Client A");
      assert.ok(mine.length && mine.every(r => /INCOMPLETE: server answer unclear/.test(r.at(-1))), at);
    }
  }
});

test("#117 genuine Missing data and a label that was never scanned are still shown", async () => {
  const fine = [["data_gap", {}], ["data_gap", { days: 40 }], ["data_gap", { days: null, ...NONE, shipped_at: null }], ["data_gap", { days: null, ...NONE, shipped_at: null, carrier_status: "pre_transit" }],
    ...["monitoring", "watch", "urgent", "critical"].flatMap(tier => [[tier, { ...NONE, carrier_status: "pre_transit" }],
      [tier, { ...NONE, carrier_status: "pre_transit", shipped_at: null, label_created_at: daysBefore(AGE[tier]) }]]),
    ["watch", { last_movement_at: daysBefore(6).slice(0, 19) }], ["watch", { last_movement_at: daysBefore(7 - 1 / 24).slice(0, 19) }], ["watch", { last_movement_at: daysBefore(6).slice(0, 10) }],
    ["delivered", NONE], ["cancelled", { days: null, ...NONE, shipped_at: null }]];
  for (const [tier, extra] of fine) {
    const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a", tier, extra)]), "a");
    web.show("all");
    assert.deepStrictEqual([web.text("queue-total"), web.line()], ["1", ""], JSON.stringify([tier, extra]));
    if (tier === "data_gap") assert.match(web.missing(), /\(1\)/);
  }
  // Sample and live mode note their time just after the days are worked out; a day may end in between.
  const late = parcel("a", "monitoring", { days: 4, last_movement_at: new Date(Date.parse(READ) - 5 * 864e5 + 1000).toISOString() });
  const web = await site({ mode: "live", clients: ROSTER, not_connected: [], shipments: [late], as_of: new Date(Date.parse(READ) + 2000).toISOString() });
  web.show("all"); assert.strictEqual(web.text("queue-total"), "1");
});

const reads = web => web.requests.filter(r => r.url === "/api/workspace");
const timedOut = async (web, n) => { reads(web)[n].fail(Object.assign(new Error("signal timed out"), { name: "TimeoutError" })); await flush(); await flush(); };
const partLoaded = () => workspace([full("a", 1), { client_id: "b", loading: true }, full("c", 0)], [parcel("a")]);
test("#117 the minute timer never hides a short check that is still waiting", async () => {
  const web = await site(partLoaded(), "a"), read = web.text("as-of");
  const short = web.timers.find(t => t.ms === 5000).fn, minute = web.intervals.find(t => t.ms === 60000).fn;
  assert.notStrictEqual(web.csv(), null);
  short(); assert.strictEqual(reads(web).length, 2);
  minute(); assert.strictEqual(reads(web).length, 2, "the waiting check is left alone");
  await timedOut(web, 1);
  assert.match(web.text("load-error"), /took too long/);
  assert.strictEqual(web.text("as-of"), "Update failed — data may be stale · " + read);
  assert.deepStrictEqual([web.csv(), web.cells["export-button"].disabled, web.counts()[0]], [null, true, "1"]);
  minute(); assert.strictEqual(reads(web).length, 3, "the next minute tries again");
  reads(web)[2].answer(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a")])); await flush(); await flush();
  assert.deepStrictEqual([web.cells["load-error"].hidden, web.cells["export-button"].disabled], [true, false]);
  assert.doesNotMatch(web.text("as-of"), /Update failed/);
  assert.notStrictEqual(web.csv(), null);
  minute(); assert.strictEqual(reads(web).length, 4, "later minutes carry on");
});

test("#117 the short check never hides a minute refresh that is still waiting", async () => {
  const web = await site(partLoaded(), "a");
  const short = web.timers.find(t => t.ms === 5000).fn, minute = web.intervals.find(t => t.ms === 60000).fn;
  minute(); short(); minute();
  assert.strictEqual(reads(web).length, 2);
  await timedOut(web, 1);
  assert.match(web.text("as-of"), /Update failed/);
  assert.strictEqual(web.csv(), null);
});

test("#117 a refresh the user starts still replaces a waiting one, and timers then wait for the new one", async () => {
  const web = await site(partLoaded(), "a"), minute = web.intervals.find(t => t.ms === 60000).fn;
  minute(); web.run("load()");
  assert.strictEqual(reads(web).length, 3);
  await timedOut(web, 1);
  assert.doesNotMatch(web.text("as-of"), /Update failed/);
  minute(); assert.strictEqual(reads(web).length, 3, "the older one ending does not free the timers");
  await timedOut(web, 2);
  assert.match(web.text("as-of"), /Update failed/);
  minute(); assert.strictEqual(reads(web).length, 4);
});

test("#117 a first load that never answers is not replaced by the minute timer", async () => {
  const web = await site(undefined), minute = web.intervals.find(t => t.ms === 60000).fn;
  minute(); assert.strictEqual(reads(web).length, 1);
  await timedOut(web, 0);
  assert.match(web.text("load-error"), /took too long/);
  assert.deepStrictEqual(web.counts(), all("—"));
  minute(); assert.strictEqual(reads(web).length, 2);
});

// ---- #119: follow-up notes in live database mode. A note is never lost, shown wrongly or silently replaced.
const noted = (client, notes, case_revision, extra = {}) => parcel(client, "watch", { notes, case_status: "open", reviewed_at: READ, ...(case_revision === undefined ? {} : { case_revision }), ...extra });
const liveWith = rows => ({ mode: "live", clients: ROSTER, not_connected: [], shipments: rows, as_of: READ });
const words = (row, notes, case_revision, case_status = "open") => ({ id: row.id, client_id: row.client_id, case_status, notes, case_revision, reviewed_at: LATER });
const clone = v => JSON.parse(JSON.stringify(v));
async function desk(...rows) {
  const web = await site(liveWith(rows));
  const box = id => web.cells[id], settle = async () => { await flush(); await flush(); await flush(); };
  return Object.assign(web, { settle,
    open(row) { web.run(`details(${row.id})`); }, close() { web.cells["detail-dialog"].close(); }, isOpen: () => box("detail-dialog").open,
    type(text, status) { box("case-notes").value = text; box("case-notes").listeners.input(); if (status) { box("case-status").value = status; box("case-status").listeners.change(); } },
    note: () => box("case-notes").value, status: () => box("case-status").value, says: () => box("case-notice").innerHTML, button: () => box("save-case").textContent,
    save() { web.run("saveCase()"); return web.sent().at(-1); },
    sent: () => web.requests.filter(r => r.options?.method === "PATCH"), body: r => JSON.parse(r.options.body), gets: () => reads(web),
    async reply(r, body, status) { body instanceof Error ? r.fail(body) : r.answer(body, status); await settle(); },
    async page(answer) { const r = reads(web).at(-1); answer instanceof Error ? r.fail(answer) : r.answer(answer); await settle(); } });
}
const kept = web => web.run("drafts.size");

test("#119 a normal save sends what was typed with the revision that was shown, and shows what was saved", async () => {
  for (const [revision, seen] of [[undefined, 0], [0, 0], [6, 6]]) {
    const row = noted("a", "old", revision), web = await desk(row);
    web.open(row);
    assert.deepStrictEqual([web.note(), web.status(), web.button()], ["old", "open", "Save follow-up"]);
    web.type("new", "investigating");
    assert.match(web.says(), /Not saved yet/);
    const sent = web.save();
    assert.strictEqual(sent.url, `/api/shipments/${row.id}`);
    assert.deepStrictEqual(web.body(sent), { case_status: "investigating", notes: "new", case_revision: seen });
    assert.deepStrictEqual([sent.options.signal.ms, web.cells["save-case"].disabled], [45000, true]);
    web.run("saveCase()"); assert.strictEqual(web.sent().length, 1, "one save at a time");
    await web.reply(sent, { saved: true, changed: true, ...words(row, "new", seen + 1, "investigating") });
    await web.page(liveWith([{ ...row, ...words(row, "new", seen + 1, "investigating") }]));
    assert.deepStrictEqual([web.note(), web.status(), web.text("toast"), web.cells["save-case"].disabled], ["new", "investigating", "Follow-up saved.", false]);
    assert.doesNotMatch(web.says(), /Not saved yet|could not/);
    web.type("newer"); assert.strictEqual(web.body(web.save()).case_revision, seen + 1);
  }
});

test("#119 saved but the page could not update: the new note stays, and the old one is never sent", async () => {
  for (const late of [false, true]) {
    const row = noted("a", "old", 1), web = await desk(row);
    web.open(row); web.type("new", "investigating");
    await web.reply(web.save(), { saved: true, changed: true, ...words(row, "new", 2, "investigating") });
    await web.page(new Error("offline"));
    assert.match(web.says(), /Saved, but the page could not update/);
    assert.match(web.text("as-of"), /Update failed/);
    assert.strictEqual(web.cells["export-button"].disabled, true);
    assert.match(web.table(), /Investigating/);
    web.close(); web.open(row);
    assert.deepStrictEqual([web.note(), web.status()], ["new", "investigating"]);
    assert.deepStrictEqual(web.body(web.save()), { case_status: "investigating", notes: "new", case_revision: 2 });
    if (late) { // an answer that was read before the save must not bring the old note back
      await web.reply(web.sent().at(-1), { saved: true, changed: false, ...words(row, "new", 2, "investigating") });
      await web.page(liveWith([clone(row)]));
      web.close(); web.open(row);
      assert.deepStrictEqual([web.note(), web.status()], ["new", "investigating"]);
      assert.match(web.table(), /Investigating/);
    }
  }
});

test("#119 a finished save never opens a closed window or touches another shipment", async () => {
  for (const [body, status] of [[r => ({ saved: true, changed: true, ...words(r, "new", 2) }), 200], [r => ({ error: "x", conflict: words(r, "theirs", 5) }), 409], [() => ({ error: "bad" }), 400], [() => new Error("offline")]]) {
    const row = noted("a", "old", 1), other = noted("b", "other", 3), web = await desk(row, other);
    web.open(row); web.type("new"); let sent = web.save(); web.close();
    await web.reply(sent, body(row), status);
    if (status === 200) await web.page(liveWith([{ ...row, ...words(row, "new", 2) }, other]));
    assert.strictEqual(web.isOpen(), false);
    assert.notStrictEqual(web.text("toast"), "");
    const again = await desk(row, other);
    again.open(row); again.type("new"); sent = again.save(); again.close(); again.open(other); again.type("typing here");
    await again.reply(sent, body(row), status);
    if (status === 200) await again.page(liveWith([{ ...row, ...words(row, "new", 2) }, other]));
    assert.deepStrictEqual([again.note(), again.state.selected, again.isOpen()], ["typing here", other.id, true]);
    assert.doesNotMatch(again.says(), /theirs|not saved:|Saved/);
    const next = again.save();
    assert.deepStrictEqual([next.url, again.body(next).case_revision, again.body(next).notes], [`/api/shipments/${other.id}`, 3, "typing here"]);
  }
});

test("#119 text typed during a save is kept, and is saved on top of that exact save", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  web.open(row); web.type("first"); const sent = web.save(); web.type("first and more");
  await web.reply(sent, { saved: true, changed: true, ...words(row, "first", 2) });
  await web.page(liveWith([{ ...row, ...words(row, "first", 2) }]));
  assert.strictEqual(web.note(), "first and more");
  assert.match(web.says(), /Not saved yet/);
  assert.doesNotMatch(web.says(), /changed/i);
  assert.deepStrictEqual(web.body(web.save()), { case_status: "open", notes: "first and more", case_revision: 2 });
});

test("#119 a third person's change found by the refresh after a save is a conflict, never adopted silently", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  web.open(row); web.type("first"); const sent = web.save(); web.type("first and more");
  await web.reply(sent, { saved: true, changed: true, ...words(row, "first", 2) });
  await web.page(liveWith([{ ...row, ...words(row, "third person", 3) }]));
  assert.strictEqual(web.note(), "first and more");
  assert.match(web.says(), /third person/);
  assert.strictEqual(web.button(), "Replace with my version");
});

test("#119 a conflict keeps both texts, and only the button that says so replaces the other one", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  web.open(row); web.type("mine", "carrier_contacted");
  await web.reply(web.save(), { error: "changed", conflict: words(row, "theirs <b>&", 2, "investigating") }, 409);
  assert.deepStrictEqual([web.note(), web.status(), web.button(), web.sent().length], ["mine", "carrier_contacted", "Replace with my version", 1]);
  assert.match(web.says(), /Yours is not saved/);
  assert.match(web.says(), /theirs &lt;b&gt;&amp;/);
  assert.match(web.says(), /Investigating/);
  assert.match(web.table(), /Investigating/);
  assert.strictEqual(web.gets().length, 1, "no refresh is needed to show it");
  // a further change must be shown and acknowledged again
  let sent = web.save(); assert.strictEqual(web.body(sent).case_revision, 2);
  await web.reply(sent, { error: "changed", conflict: words(row, "third", 3) }, 409);
  assert.match(web.says(), /third/); assert.doesNotMatch(web.says(), /theirs/);
  assert.strictEqual(web.note(), "mine");
  sent = web.save(); assert.deepStrictEqual(web.body(sent), { case_status: "carrier_contacted", notes: "mine", case_revision: 3 });
  await web.reply(sent, { saved: true, changed: true, ...words(row, "mine", 4, "carrier_contacted") });
  assert.deepStrictEqual([web.button(), web.note()], ["Save follow-up", "mine"]);
  assert.doesNotMatch(web.says(), /third/);
});

test("#119 the saved version can be taken instead", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  web.open(row); assert.strictEqual(web.cells["case-discard"].hidden, true);
  web.type("mine"); assert.strictEqual(web.cells["case-discard"].hidden, false);
  const sent = web.save(); assert.strictEqual(web.cells["case-discard"].hidden, true, "not while saving");
  await web.reply(sent, { error: "changed", conflict: words(row, "theirs", 2) }, 409);
  web.cells["case-discard"].listeners.click();
  assert.deepStrictEqual([web.note(), web.button(), web.says(), web.cells["case-discard"].hidden], ["theirs", "Save follow-up", "", true]);
  web.type("theirs plus"); assert.strictEqual(web.body(web.save()).case_revision, 2);
});

test("#119 no clear answer is never called saved, and saving again is safe", async () => {
  const row = noted("a", "old", 1), good = { saved: true, changed: true, ...words(row, "new", 2) };
  for (const [body, status] of [[new Error("offline")], [Object.assign(new Error("t"), { name: "TimeoutError" })], [{ error: "down" }, 500], [{ error: "down" }, 503], [null], [5], [{}], [{ saved: true, changed: true }],
    [{ ...good, saved: "yes" }], [{ ...good, changed: undefined }], [{ ...good, changed: null }], [{ ...good, changed: "true" }], [{ ...good, changed: 1 }], [{ ...good, case_revision: 3 }], [{ ...good, changed: false, case_revision: 1 }], [{ ...good, id: row.id + 1 }], [{ ...good, client_id: "b" }], [{ ...good, notes: "else" }], [{ ...good, notes: null }], [{ ...good, case_status: "investigating" }],
    [{ ...good, case_revision: 0 }], [{ ...good, case_revision: "2" }], [{ ...good, case_revision: true }], [{ ...good, reviewed_at: { toString: null } }]]) {
    const name = JSON.stringify([body, status]), web = await desk(clone(row));
    web.open(row); web.type("new");
    await web.reply(web.save(), body, status);
    assert.match(web.says(), /Not confirmed/, name);
    assert.deepStrictEqual([web.note(), web.cells["save-case"].disabled, web.text("toast"), web.gets().length], ["new", false, "", 1], name);
    const again = web.save(); assert.deepStrictEqual(web.body(again), { case_status: "open", notes: "new", case_revision: 1 }, name);
    await web.reply(again, good); await web.page(liveWith([{ ...row, ...words(row, "new", 2) }]));
    assert.strictEqual(web.text("toast"), "Follow-up saved.");
    assert.doesNotMatch(web.says(), /Not confirmed|Not saved/);
  }
});

test("#119 after an unconfirmed save the conflict message says it may be the person's own", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  web.open(row); web.type("new"); await web.reply(web.save(), new Error("offline"));
  web.type("new and more");
  await web.reply(web.save(), { error: "changed", conflict: words(row, "new", 2) }, 409);
  assert.match(web.says(), /earlier save/);
  assert.strictEqual(web.note(), "new and more");
});

test("#119 a refused save keeps the text and says why", async () => {
  const row = noted("a", "old", 1), bad = words(row, "theirs", 2);
  for (const [body, status] of [[null, 400], [{ error: "c", conflict: bad }, 400], [{ error: "c", conflict: { ...bad, case_status: "odd" } }, 409], [{ error: "Refresh <i>" }, 400], [{ error: "gone" }, 404], [{ error: "token" }, 403], [{ error: "Sample workspace is read-only." }, 409],
    [{ error: "c", conflict: { ...bad, id: 0 } }, 409], [{ error: "c", conflict: { ...bad, client_id: "b" } }, 409], [{ error: "c", conflict: { ...bad, case_revision: 1 } }, 409], [{ error: "c", conflict: { ...bad, case_revision: 0 } }, 409], [{ error: "c", conflict: { ...bad, reviewed_at: null } }, 409], [{ error: "c", conflict: { ...bad, notes: 5 } }, 409]]) {
    const web = await desk(clone(row));
    web.open(row); web.type("new"); await web.reply(web.save(), body, status);
    assert.match(web.says(), /Not saved: /); assert.doesNotMatch(web.says(), /<i>|theirs/);
    assert.deepStrictEqual([web.note(), web.button(), web.cells["save-case"].disabled, web.text("toast")], ["new", "Save follow-up", false, ""], JSON.stringify(body));
    web.type("new, edited"); assert.doesNotMatch(web.says(), /Not saved: /);
    assert.strictEqual(web.body(web.save()).case_revision, 1);
  }
});

test("#119 a sign-in page instead of an answer is a refusal, not an unknown", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  web.run('fetch=async()=>({ok:false,status:401,json:async()=>{throw new Error("x")}})');
  web.open(row); web.type("new"); web.run("saveCase()"); await web.settle();
  assert.match(web.says(), /Not saved: /); assert.strictEqual(web.note(), "new");
});

test("#119 unsaved text survives closing, a refresh and other shipments, and shows only on its own", async () => {
  const row = noted("a", "old", 1), other = noted("b", "other", 1), web = await desk(row, other);
  web.open(row); web.type("draft", "investigating"); web.close();
  web.open(other); assert.deepStrictEqual([web.note(), web.status(), web.says()], ["other", "open", ""]); web.close();
  await web.refresh(liveWith([clone(row), clone(other)]));
  await web.refresh(new Error("offline"));
  web.open(row);
  assert.deepStrictEqual([web.note(), web.status()], ["draft", "investigating"]);
  assert.match(web.says(), /Not saved yet.*only while this page stays open/);
  assert.strictEqual(web.body(web.save()).case_revision, 1);
});

test("#119 a draft keeps its own revision: a change made meanwhile is a conflict when it is reopened", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  web.open(row); web.type("draft"); web.close();
  await web.refresh(liveWith([{ ...row, ...words(row, "theirs", 2) }]));
  web.open(row);
  assert.strictEqual(web.note(), "draft"); assert.match(web.says(), /theirs/); assert.strictEqual(web.button(), "Replace with my version");
  // with nothing typed, the newer note is simply shown
  const plain = await desk(row); plain.open(row); plain.close();
  await plain.refresh(liveWith([{ ...row, ...words(row, "theirs", 2) }])); plain.open(row);
  assert.deepStrictEqual([plain.note(), plain.says(), plain.button()], ["theirs", "", "Save follow-up"]);
});

test("#119 the same shipment closed and opened again during a save gets that save's result", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  web.open(row); web.type("new"); const sent = web.save(); web.close(); web.open(row);
  assert.deepStrictEqual([web.note(), web.cells["save-case"].disabled], ["new", true]);
  web.type("new, continued");
  await web.reply(sent, { saved: true, changed: true, ...words(row, "new", 2) });
  assert.deepStrictEqual([web.note(), web.cells["save-case"].disabled], ["new, continued", false]);
  assert.strictEqual(web.body(web.save()).case_revision, 2);
});

test("#119 replies that arrive out of order never go back to an older note", async () => {
  const row = noted("a", "old", 1), other = noted("b", "other", 1), web = await desk(row, other);
  web.open(row); web.type("new"); const slow = web.save(); web.close();
  web.open(other); web.type("other new"); const quick = web.save();
  await web.refresh(liveWith([{ ...row, ...words(row, "third person", 3) }, clone(other)]));
  await web.reply(slow, { saved: true, changed: true, ...words(row, "new", 2) });
  assert.strictEqual(web.cells["save-case"].disabled, true, "the other shipment is still saving");
  await web.reply(quick, { saved: true, changed: true, ...words(other, "other new", 2) });
  web.close(); web.open(row);
  assert.strictEqual(web.note(), "third person");
  assert.strictEqual(web.body(web.save()).case_revision, 3);
  // a late refusal that names an older revision than the page already knows shows the newer one
  const two = await desk(row); two.open(row); two.type("mine"); const late = two.save();
  await two.refresh(liveWith([{ ...row, ...words(row, "newest", 4) }]));
  await two.reply(late, { error: "changed", conflict: words(row, "middle", 2) }, 409);
  assert.match(two.says(), /newest/); assert.strictEqual(two.body(two.save()).case_revision, 4);
});

test("#119 a refresh that shows the person's own save while it is still pending is not a conflict", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  web.open(row); web.type("new"); const sent = web.save(); web.type("new and more");
  await web.refresh(liveWith([{ ...row, ...words(row, "new", 2) }]));
  assert.doesNotMatch(web.says(), /changed/);
  await web.reply(sent, { saved: true, changed: true, ...words(row, "new", 2) });
  assert.doesNotMatch(web.says(), /changed/); assert.strictEqual(web.note(), "new and more");
});

test("#119 a shipment that is gone, shared or unusable cannot be saved, and the text is kept", async () => {
  const row = noted("a", "old", 1);
  for (const rows of [[], [row, { ...noted("b", "x", 1), id: row.id }], [{ ...row, tier: "odd" }], [{ ...row, tracking_number: "OTHER" }], [{ ...row, id: row.id + 5000 }], [{ ...row, client_id: "zz" }]]) {
    const web = await desk(clone(row)); web.open(row); web.type("new");
    await web.refresh(liveWith(clone(rows)));
    web.run("saveCase()"); await web.settle();
    assert.deepStrictEqual([web.sent().length, web.note()], [0, "new"], JSON.stringify(rows));
    assert.match(web.says(), /Not saved: /);
  }
});

test("#119 a draft never reaches another shipment that reuses its ID, or sample and ShipSidekick mode", async () => {
  const row = noted("a", "old", 1), web = await desk(row); web.open(row); web.type("secret draft"); web.close();
  const reused = { ...noted("b", "other", 1), id: row.id };
  await web.refresh(liveWith([reused])); web.open(reused);
  assert.deepStrictEqual([web.note(), web.says()], ["other", ""]);
  web.close();
  for (const answer of [{ mode: "demo", clients: ROSTER, not_connected: [], shipments: [row], as_of: READ }, workspace([full("a", 1), full("b", 0), full("c", 0)], [row])]) {
    await web.refresh(clone(answer)); web.cells["case-notes"].value = ""; web.open(row);
    assert.deepStrictEqual([web.note(), web.run("openCase")], ["", null]);
    assert.ok(!detail(web).includes("secret draft")); assert.match(detail(web), /disabled/); assert.match(detail(web), /old/);
    web.run("saveCase()"); assert.strictEqual(web.sent().length, 0); web.close();
  }
  await web.refresh(liveWith([row])); web.open(row); assert.strictEqual(web.note(), "secret draft");
  // the mode changes while the window is open
  await web.refresh({ mode: "demo", clients: ROSTER, not_connected: [], shipments: [row], as_of: READ });
  web.run("saveCase()"); assert.strictEqual(web.sent().length, 0); assert.strictEqual(web.note(), "secret draft");
});

test("#119 a malformed revision makes the row unusable instead of counting as 0", async () => {
  for (const case_revision of [null, "1", -1, 1.5, true, 2 ** 53, {}]) {
    const web = await desk(parcel("a", "watch", { case_revision })); assert.strictEqual(web.counts()[0], "—", String(case_revision));
  }
});

test("#119 line endings alone are not a change, and nothing is written to browser storage or the log", async () => {
  const row = noted("a", "one\r\ntwo", 1), web = await desk(row);
  web.open(row); assert.strictEqual(web.note(), "one\ntwo"); web.type("one\ntwo"); assert.strictEqual(web.says(), "");
  web.close(); assert.strictEqual(kept(web), 0);
  const source = fs.readFileSync(require("node:path").join(__dirname, "static/workspace.js"), "utf8");
  assert.deepStrictEqual(source.match(/localStorage\.setItem\([^)]*\)/g), ['localStorage.setItem("shipmode-client",state.client)']);
  assert.doesNotMatch(source, /sessionStorage|indexedDB|console\./);
});

test("#119 a refresh reports whether it worked, failed or was replaced", async () => {
  const web = await desk(noted("a", "x", 1));
  web.run("one=load();two=load()");
  const [, one, two] = web.gets(); one.fail(new Error("offline")); two.answer(liveWith([])); assert.strictEqual(await web.run("one"), "replaced"); assert.strictEqual(await web.run("two"), "done");
  web.run("three=load()"); web.gets().at(-1).fail(new Error("offline")); assert.strictEqual(await web.run("three"), "failed");
});

test("#119 a waiting save that a refresh already shows as saved needs no second save", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  web.open(row); web.type("new"); const sent = web.save();
  await web.refresh(liveWith([{ ...row, ...words(row, "new", 2) }]));
  await web.reply(sent, new Error("offline"));
  assert.match(web.says(), /matches your text/); assert.doesNotMatch(web.says(), /Not confirmed|Not saved|changed/);
  assert.strictEqual(web.button(), "Save follow-up");
});

test("#119 an open window with nothing typed follows a newer note and says so", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  web.open(row); await web.refresh(liveWith([{ ...row, ...words(row, "theirs", 2, "investigating") }]));
  assert.deepStrictEqual([web.note(), web.status()], ["theirs", "investigating"]); assert.match(web.says(), /was changed after you opened it/);
});

test("#119 a save of unchanged text is still one save when the window is closed and opened again", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  web.open(row); web.save(); web.cells["case-discard"].listeners.click(); web.close(); web.open(row);
  assert.strictEqual(web.cells["save-case"].disabled, true);
  web.run("saveCase()"); assert.strictEqual(web.sent().length, 1);
  web.type("typed while saving"); web.cells["case-discard"].listeners.click();
  assert.strictEqual(web.note(), "typed while saving", "nothing is discarded during a save");
});

test("#119 a conflict is kept when the person goes back to the text they first saw", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  web.open(row); web.type("mine"); await web.reply(web.save(), { error: "c", conflict: words(row, "theirs", 2) }, 409);
  web.type("old"); web.close(); web.open(row);
  assert.deepStrictEqual([web.note(), web.button()], ["old", "Replace with my version"]);
});

test("#119 an old message is gone once the page has updated again", async () => {
  const row = noted("a", "old", 1), web = await desk(row), now = { ...row, ...words(row, "new", 2) };
  web.open(row); web.type("new"); const sent = web.save(); web.close();
  await web.reply(sent, { saved: true, changed: true, ...words(row, "new", 2) }); await web.page(new Error("offline"));
  await web.refresh(liveWith([now])); web.open(row);
  assert.deepStrictEqual([web.note(), web.says()], ["new", ""]);
});

test("#119 a confirmed note never repairs a malformed row and never reaches sample mode", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  web.open(row); web.type("new", "investigating"); await web.reply(web.save(), { saved: true, changed: true, ...words(row, "new", 2, "investigating") });
  await web.page(liveWith([{ ...row, case_revision: null }])); assert.strictEqual(web.counts()[0], "—");
  await web.refresh({ mode: "demo", clients: ROSTER, not_connected: [], shipments: [clone(row)], as_of: READ });
  assert.doesNotMatch(web.table(), /Investigating/);
});

test("#119 an unconfirmed save is not also called unsaved, and an earlier success message is gone", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  web.open(row); web.type("new"); await web.reply(web.save(), { saved: true, changed: true, ...words(row, "new", 2) });
  await web.page(liveWith([{ ...row, ...words(row, "new", 2) }])); assert.strictEqual(web.cells.toast.hidden, false);
  web.type("newer"); const sent = web.save(); assert.strictEqual(web.cells.toast.hidden, true);
  await web.reply(sent, new Error("offline"));
  assert.strictEqual(web.cells.toast.hidden, true);
  assert.match(web.says(), /Not confirmed.*kept only while this page stays open/); assert.doesNotMatch(web.says(), /Not saved yet/);
  web.type("newest"); assert.match(web.says(), /kept only while/); assert.doesNotMatch(web.says(), /Not saved yet/);
});

// ---- #119, second review: four ways the page could still lose, regress or invent a saved follow-up.
test("#119 text put back to the starting value during a save is kept, whatever the answer is", async () => {
  const edits = [web => { web.type("my first edit"); }, web => { web.type("initial", "carrier_contacted"); }];
  for (const edit of edits) for (const reopen of [false, true]) {
    const start = async () => {
      const row = noted("a", "initial", 1), web = await desk(row);
      web.open(row); edit(web); const sent = web.save(); web.type("initial", "open");
      if (reopen) { web.close(); web.open(row); }
      return { row, web, sent, first: web.body(sent) };
    };
    const kept = (web, label) => assert.deepStrictEqual([web.note(), web.status(), web.button()], ["initial", "open", label]);
    let { row, web, sent, first } = await start();
    await web.reply(sent, { error: "c", conflict: words(row, "other user's latest text", 2, "investigating") }, 409);
    kept(web, "Replace with my version"); assert.match(web.says(), /other user&#39;s latest text/); assert.match(web.says(), /Yours is not saved/);
    assert.deepStrictEqual(web.body(web.save()), { case_status: "open", notes: "initial", case_revision: 2 });
    // confirmed: the first edit is saved, and what is typed now is a change on top of it
    ({ row, web, sent, first } = await start());
    const saved = words(row, first.notes, 2, first.case_status);
    await web.reply(sent, { saved: true, changed: true, ...saved }); await web.page(liveWith([{ ...row, ...saved }]));
    kept(web, "Save follow-up"); assert.match(web.says(), /Not saved yet/); assert.strictEqual(web.body(web.save()).case_revision, 2);
    // confirmed, then a third person's change
    ({ row, web, sent, first } = await start());
    await web.reply(sent, { saved: true, changed: true, ...words(row, first.notes, 2, first.case_status) }); await web.page(liveWith([{ ...row, ...words(row, "third", 3) }]));
    kept(web, "Replace with my version"); assert.match(web.says(), /third/);
    // no clear answer: the first edit may have been saved, so the text is not dropped, also not by closing
    ({ row, web, sent, first } = await start());
    await web.reply(sent, new Error("offline")); kept(web, "Save follow-up"); assert.match(web.says(), /Not confirmed.*kept only while/);
    web.close(); await web.refresh(liveWith([{ ...row, ...words(row, first.notes, 2, first.case_status) }])); web.open(row);
    kept(web, "Replace with my version"); assert.match(web.says(), /earlier save/);
  }
});

test("#119 only a window nobody typed in or saved from follows a newer note", async () => {
  const row = noted("a", "initial", 1), newer = liveWith([{ ...row, ...words(row, "theirs", 2) }]);
  for (const touch of [web => { web.type("x"); web.type("initial"); }, web => { web.type("initial", "investigating"); web.type("initial", "open"); }]) {
    const web = await desk(clone(row)); web.open(row); touch(web); await web.refresh(clone(newer));
    assert.deepStrictEqual([web.note(), web.button()], ["initial", "Replace with my version"]);
    web.cells["case-discard"].listeners.click(); assert.strictEqual(web.note(), "theirs");
    await web.refresh(liveWith([{ ...row, ...words(row, "after", 3) }])); assert.strictEqual(web.note(), "after", "taking the saved version makes it clean again");
  }
  const pressed = await desk(clone(row)); pressed.open(row);
  await pressed.reply(pressed.save(), { error: "c", conflict: words(row, "theirs", 2) }, 409);
  assert.deepStrictEqual([pressed.note(), pressed.button()], ["initial", "Replace with my version"], "a refused save is shown as refused");
});

test("#119 a note the page has read is never replaced by an older answer", async () => {
  const row = noted("a", "old", 1), at = (text, n, status) => liveWith([{ ...row, ...words(row, text, n, status) }]);
  const web = await desk(row);
  web.open(row); web.type("my saved", "investigating"); await web.reply(web.save(), { saved: true, changed: true, ...words(row, "my saved", 2, "investigating") });
  await web.page(at("other newest", 3, "carrier_contacted")); assert.strictEqual(web.note(), "other newest"); web.close();
  for (const stale of [at("my saved", 2, "investigating"), liveWith([clone(row)])]) {
    await web.refresh(stale); web.open(row);
    assert.deepStrictEqual([web.note(), web.status()], ["other newest", "carrier_contacted"]); assert.strictEqual(web.says(), "");
    assert.strictEqual(web.run('[coverage("a").rows[0].case_revision,coverage("a").rows[0].reviewed_at].join()'), "3," + LATER); assert.match(web.table(), /Carrier contacted/);
    assert.strictEqual(web.body(web.save()).case_revision, 3);
    await web.reply(web.sent().at(-1), new Error("offline")); web.cells["case-discard"].listeners.click(); web.close();
  }
  // with no save at all, and with a conflict already on screen
  const plain = await desk(row); await plain.refresh(at("read", 5)); await plain.refresh(at("older", 4)); plain.open(row);
  assert.strictEqual(plain.note(), "read"); plain.type("mine"); await plain.refresh(at("newer", 6)); await plain.refresh(at("read", 5));
  assert.match(plain.says(), /newer/); assert.strictEqual(plain.body(plain.save()).case_revision, 6);
  // a late refusal and a late confirmation that name an older version than the page has read
  for (const [body, status] of [[{ error: "c", conflict: words(row, "middle", 2) }, 409], [{ saved: true, changed: true, ...words(row, "mine", 2) }, 200]]) {
    const late = await desk(row); late.open(row); late.type("mine"); const sent = late.save(); late.type("mine and more");
    await late.refresh(at("newest", 4)); await late.reply(sent, body, status);
    assert.strictEqual(late.note(), "mine and more"); assert.match(late.says(), /newest/); assert.strictEqual(late.body(late.save()).case_revision, 4);
  }
});

test("#119 an answer that fails to draw teaches the page nothing", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  web.run("realAll=showAll;once=0;showAll=()=>{if(!once++)throw new Error('x');realAll()}");
  await web.refresh(liveWith([{ ...row, ...words(row, "never shown", 7) }])); web.run("showAll=realAll"); web.open(row);
  assert.strictEqual(web.note(), "old"); assert.strictEqual(web.body(web.save()).case_revision, 1);
});

test("#119 two different notes with one revision are unclear, never one or the other", async () => {
  const row = noted("a", "old", 3), good = noted("b", "fine", 1);
  for (const other of [{ notes: "different" }, { case_status: "investigating" }]) {
    const web = await desk(row, good); await web.refresh(liveWith([{ ...row, ...other }, clone(good)]));
    assert.strictEqual(web.run('coverage("all").rows.length'), 1); assert.strictEqual(web.run('coverage("a").clients[0].state'), "unclear");
    web.open(row); assert.strictEqual(web.isOpen() || false, false);
    await web.refresh(liveWith([clone(row), clone(good)])); assert.strictEqual(web.run('coverage("all").rows.length'), 2);
  }
  // the same in the server's answer to a save
  const web = await desk(row); web.open(row); web.type("mine"); const sent = web.save();
  await web.refresh(liveWith([{ ...row, ...words(row, "theirs", 4) }]));
  await web.reply(sent, { saved: true, changed: true, ...words(row, "mine", 4) });
  assert.match(web.says(), /Not confirmed/); assert.match(web.says(), /theirs/); assert.strictEqual(web.note(), "mine"); assert.strictEqual(web.text("toast"), "");
  const two = await desk(row); two.open(row); two.type("mine"); const refused = two.save();
  await two.refresh(liveWith([{ ...row, ...words(row, "theirs", 4) }]));
  await two.reply(refused, { error: "c", conflict: words(row, "something else", 4) }, 409);
  assert.match(two.says(), /theirs/); assert.doesNotMatch(two.says(), /something else/);
});

test("#119 a confirmed note never hides a malformed row", async () => {
  const row = noted("a", "old", 1), good = noted("b", "fine", 1);
  const bad = [{ notes: { toString: null }, reviewed_at: "not a date" }, { notes: 5 }, { notes: ["x"] }, { case_status: 5 }, { case_status: "odd" }, { case_status: {} }, { reviewed_at: "not a date" }, { reviewed_at: 5 }, { case_revision: null }, { case_revision: "1" }, { tier: "odd" }, { client_id: "zz" }];
  for (const fields of bad) {
    const name = JSON.stringify(fields), web = await desk(clone(row), clone(good));
    web.open(row); web.type("new"); await web.reply(web.save(), { saved: true, changed: true, ...words(row, "new", 2) });
    await web.page(liveWith([{ ...clone(row), ...fields }, clone(good)]));
    assert.deepStrictEqual(web.run('coverage("all").rows.map(r=>r.client_id).join()'), "b", name);
    if (!fields.client_id) assert.strictEqual(web.run('coverage("a").clients[0].state'), "unclear", name);
    assert.ok(!web.table().includes(`data-detail="${row.id}"`), name); assert.notStrictEqual(web.text("coverage-line"), "", name);
    web.type("again"); const before = web.sent().length; web.run("saveCase()"); await web.settle();
    assert.strictEqual(web.sent().length, before, name); assert.strictEqual(web.note(), "again");
    // a sound older answer is still shown with the confirmed note
    await web.refresh(liveWith([clone(row), clone(good)])); assert.strictEqual(web.run('coverage("a").rows[0].notes'), "new", name);
  }
});

test("#119 a changed note without a new revision or a real time is not a confirmation", async () => {
  const row = noted("a", "initial", 1), ok = { saved: true, changed: true, ...words(row, "changed", 2) };
  for (const wrong of [{ case_revision: 1 }, { reviewed_at: null }, { reviewed_at: "" }, { reviewed_at: "2026-12-29" }, { reviewed_at: undefined }]) {
    const web = await desk(clone(row)); web.open(row); web.type("changed"); await web.reply(web.save(), { ...ok, ...wrong });
    assert.match(web.says(), /Not confirmed/, JSON.stringify(wrong)); assert.deepStrictEqual([web.note(), web.text("toast")], ["changed", ""]);
    const again = web.save(); assert.strictEqual(web.body(again).case_revision, 1); await web.reply(again, ok);
    assert.match(web.text("toast"), /saved/); assert.doesNotMatch(web.says(), /Not confirmed/);
  }
  // the same for a status-only change, and for replacing a conflict
  const web = await desk(clone(row)); web.open(row); web.type("initial", "investigating"); await web.reply(web.save(), { saved: true, changed: true, ...words(row, "initial", 1, "investigating") });
  assert.match(web.says(), /Not confirmed/);
  const two = await desk(clone(row)); two.open(row); two.type("mine"); await two.reply(two.save(), { error: "c", conflict: words(row, "theirs", 2) }, 409);
  await two.reply(two.save(), { saved: true, changed: true, ...words(row, "mine", 2) });
  assert.match(two.says(), /Not confirmed/); assert.strictEqual(two.button(), "Replace with my version");
});

test("#119 a save that changed nothing, or repeats an uncertain one, says only what is known", async () => {
  const row = noted("a", "same", 1);
  let web = await desk(clone(row)); web.open(row); await web.reply(web.save(), { saved: true, changed: false, ...words(row, "same", 1) });
  assert.strictEqual(web.text("toast"), "Nothing to change: the saved follow-up already matches."); assert.doesNotMatch(web.says(), /Not/);
  const legacy = noted("a", "same", undefined, { reviewed_at: undefined });  // never saved before: no revision and no time
  web = await desk(legacy); web.open(legacy); await web.reply(web.save(), { saved: true, changed: false, ...words(legacy, "same", 0), reviewed_at: null });
  assert.strictEqual(web.text("toast"), "Nothing to change: the saved follow-up already matches.");
  web = await desk(clone(row)); web.open(row); await web.reply(web.save(), { saved: true, changed: false, ...words(row, "same", 4) });
  assert.strictEqual(web.text("toast"), "The saved follow-up matches your text."); assert.strictEqual(web.body(web.save()).case_revision, 4);
  web = await desk(clone(row)); web.open(row); web.type("mine"); await web.reply(web.save(), new Error("offline")); await web.reply(web.save(), { saved: true, changed: false, ...words(row, "mine", 2) });
  assert.strictEqual(web.text("toast"), "The saved follow-up matches your text.");
});

test("#119 a match at any later revision is called a match, not a new save", async () => {
  const row = noted("a", "same", 1);
  for (const [text, revision] of [["same", 2], ["mine", 3]]) {
    const web = await desk(clone(row)); web.open(row); web.type(text); await web.reply(web.save(), { saved: true, changed: false, ...words(row, text, revision) });
    assert.strictEqual(web.text("toast"), "The saved follow-up matches your text.");
  }
});

test("#119 a refusal is shown even when the shipment has left the list meanwhile", async () => {
  const row = noted("a", "old", 1), web = await desk(row); web.open(row); web.type("mine"); const sent = web.save();
  await web.refresh(liveWith([])); await web.reply(sent, { error: "c", conflict: words(row, "theirs", 2) }, 409);
  assert.match(web.says(), /theirs/); assert.strictEqual(web.note(), "mine");
});

test("#119 sample rows teach the live list nothing, and an event without a change is not an edit", async () => {
  const row = noted("a", "old", 1), web = await desk(row);
  await web.refresh({ mode: "demo", clients: ROSTER, not_connected: [], shipments: [{ ...row, ...words(row, "sample", 9) }], as_of: READ });
  await web.refresh(liveWith([clone(row)])); web.open(row); assert.strictEqual(web.note(), "old");
  web.type("old"); await web.refresh(liveWith([{ ...row, ...words(row, "theirs", 2) }])); assert.strictEqual(web.note(), "theirs");
});

// ---- #119, third review: one definition of a saved follow-up, and a receipt that says what happened.
const SHAPES = JSON.parse(fs.readFileSync(require("node:path").join(__dirname, "test_follow_up_shapes.json"), "utf8"));
test("#119 every stored shape is usable or malformed exactly as on the server", async () => {
  const good = noted("b", "fine", 1);
  for (const [kind, list] of Object.entries(SHAPES)) for (const fields of list) {
    const name = kind + " " + JSON.stringify(fields), row = { ...parcel("a"), case_status: undefined, ...fields };
    const web = await desk(clone(row), clone(good));
    web.open(row);
    if (kind === "usable") {
      assert.deepStrictEqual([web.isOpen(), web.note(), web.status()], [true, (fields.notes ?? "").replace("\r\n", "\n"), fields.case_status ?? "open"], name);
      assert.strictEqual(web.body(web.save()).case_revision, fields.case_revision ?? 0, name); continue;
    }
    assert.ok(!web.isOpen(), name); web.run("saveCase()"); assert.strictEqual(web.sent().length, 0, name);
    assert.strictEqual(web.run('coverage("all").rows.map(r=>r.client_id).join()'), "b", name);
    assert.strictEqual(web.run('coverage("a").clients[0].state'), "unclear", name);
    assert.ok(!web.table().includes(`data-detail="${row.id}"`), name);
  }
});

test("#119 a malformed follow-up in the server's answer to a save is never shown or trusted", async () => {
  const row = noted("a", "old", 1);
  for (const fields of SHAPES.damaged.filter(f => f.case_revision === 1)) {
    const web = await desk(clone(row)), name = JSON.stringify(fields); web.open(row); web.type("mine");
    await web.reply(web.save(), { error: "c", conflict: { id: row.id, client_id: "a", ...fields, case_revision: 2 } }, 409);
    assert.match(web.says(), /Not saved: /, name); assert.strictEqual(web.button(), "Save follow-up", name);
  }
});

test("#119 the page says saved only when this request wrote it", async () => {
  const row = noted("a", "old", 1), reply = (changed, text, revision) => ({ saved: true, changed, ...words(row, text, revision) });
  for (const [typed, answer, says] of [["mine", reply(true, "mine", 2), "Follow-up saved."], ["mine", reply(false, "mine", 2), "The saved follow-up matches your text."],
    ["old", reply(false, "old", 1), "Nothing to change: the saved follow-up already matches."], ["old", reply(false, "old", 3), "The saved follow-up matches your text."]]) {
    const web = await desk(clone(row)); web.open(row); web.type(typed); await web.reply(web.save(), answer);
    assert.strictEqual(web.text("toast"), says); assert.doesNotMatch(web.says(), /Not confirmed/);
    await web.page(new Error("offline"));
    assert.match(web.says(), answer.changed ? /^<p class="muted">Saved, but the page could not update/ : /matches your text, but the page could not update/);
  }
  // a receipt that contradicts itself
  for (const [typed, answer] of [["old", reply(true, "old", 2)], ["old", reply(true, "old", 1)], ["mine", reply(true, "mine", 1)], ["mine", reply(false, "mine", 1)], ["mine", reply(true, "mine", 3)]]) {
    const web = await desk(clone(row)); web.open(row); web.type(typed); await web.reply(web.save(), answer);
    assert.match(web.says(), /Not confirmed/, JSON.stringify([typed, answer])); assert.strictEqual(web.text("toast"), "");
  }
});

test("#119 a receipt must name every field, and a conflict note must be real text", async () => {
  const row = noted("a", "", undefined, { reviewed_at: undefined }), ok = { saved: true, changed: false, ...words(row, "", 0), reviewed_at: null };
  for (const missing of ["case_status", "notes", "case_revision"]) {
    const web = await desk(clone(row)); web.open(row); await web.reply(web.save(), { ...ok, [missing]: undefined });
    assert.match(web.says(), /Not confirmed/, missing);
    await web.reply(web.save(), ok); assert.match(web.text("toast"), /Nothing to change/);
  }
  const web = await desk(clone(row)); web.open(row); web.type("mine");
  await web.reply(web.save(), { error: "c", conflict: words(row, "broken \ud800", 1) }, 409); assert.match(web.says(), /Not saved: /);
});

// ---- #119: earlier versions of a follow-up. Asked for by hand, shown as text, and only ever copied into the note box.
const DAY = 864e5, stamp = ms => new Date(Date.parse(READ) + ms).toISOString().replace("Z", "000+00:00");
const oldOne = (case_revision, notes, extra = {}) => ({ case_revision, case_status: "open", notes, written_at: stamp(-5 * DAY), replaced_at: stamp(-DAY), expires_at: stamp(29 * DAY), ...extra });
const pastOf = (row, versions, extra = {}) => ({ id: row.id, client_id: row.client_id, case_revision: row.case_revision ?? 0, as_of: READ, versions, kept: versions.length,
  unavailable: (row.case_revision ?? 0) - versions.length, next: null, ...extra });
async function shelf(row, ...others) {
  const web = await desk(clone(row), ...others.map(clone)), cell = () => web.cells["case-history"];
  Object.assign(web, { past: () => cell()?.innerHTML ?? "", asks: () => web.requests.filter(r => r.url.includes("follow-up-history")),
    press(name, value = "") { cell().listeners.click({ target: { closest: q => q === `[data-${name}]` ? { dataset: { [name]: String(value) }, disabled: false } : null } }); return web.asks().at(-1); },
    canUse: n => new RegExp(`data-use="${n}"(?! disabled)`).test(web.past()) });
  web.open(row); return web;
}
async function listed(row, versions, extra) { const web = await shelf(row); await web.reply(web.press("past"), pastOf(row, versions, extra)); return web; }

test("#119 earlier versions are read only when asked, and shown as text", async () => {
  const row = noted("a", "now", 2), web = await shelf(row);
  assert.strictEqual(web.asks().length, 0); assert.match(web.past(), /Earlier versions/);
  const ask = web.press("past");
  assert.deepStrictEqual([ask.url, ask.options?.method, ask.options.signal.ms], [`/api/shipments/${row.id}/follow-up-history`, undefined, 45000]);
  web.press("past"); assert.strictEqual(web.asks().length, 1, "one question at a time");
  await web.reply(ask, pastOf(row, [oldOne(1, "<img src=x> & two"), oldOne(0, "", { case_status: null, notes: null, written_at: null })]));
  assert.match(web.past(), /&lt;img src=x&gt; &amp; two/); assert.doesNotMatch(web.past(), /<img/);
  assert.match(web.past(), /not recorded/); assert.doesNotMatch(web.past(), /No earlier versions|not available/);
  assert.ok(web.canUse(1)); assert.ok(!web.past().includes('data-use="0"'), "nothing recorded, nothing to use");
  assert.strictEqual(web.sent().length, 0); assert.strictEqual(web.note(), "now");
  web.press("past"); assert.doesNotMatch(web.past(), /two/); assert.strictEqual(web.asks().length, 1, "pressing again hides them");
  for (const mode of ["demo", "ssk"]) assert.doesNotMatch(web.run(`state.data.mode="${mode}";details(${row.id});$("detail-content").innerHTML`), /case-history/);
});

test("#119 an empty list, a gap and an error are three different answers", async () => {
  const first = noted("a", "now", undefined), row = noted("a", "now", 3);
  assert.match((await listed(first, [])).past(), /No earlier versions/);
  const none = (await listed(row, [])).past(); assert.match(none, /3 earlier versions are not available/); assert.doesNotMatch(none, /No earlier versions/);
  assert.match((await listed(row, [oldOne(2, "x"), oldOne(0, "y")])).past(), /1 earlier version is not available/);
  for (const [answer, status] of [[new Error("offline")], [{ error: "x" }, 503], [{ error: "x" }, 404], ["text"], [null]]) {
    const web = await shelf(row); await web.reply(web.press("past"), answer, status);
    assert.match(web.past(), /could not be shown/); assert.doesNotMatch(web.past(), /No earlier versions|not available/);
    await web.reply(web.press("past"), pastOf(row, [oldOne(2, "found")], { unavailable: 2 })); assert.match(web.past(), /found/);
  }
});

test("#119 an answer that is damaged, contradictory or about something else shows nothing", async () => {
  const row = noted("a", "now", 3), good = () => pastOf(row, [oldOne(2, "SECRET"), oldOne(1, "b"), oldOne(0, "c")]);
  assert.match((await listed(row, good().versions)).past(), /SECRET/);
  const first = extra => ({ versions: [{ ...oldOne(2, "SECRET"), ...extra }, ...good().versions.slice(1)] });
  for (const extra of [{ id: row.id + 1 }, { client_id: "b" }, { case_revision: 4 }, { case_revision: "3" }, { as_of: null }, { as_of: "2026-12-29" }, { versions: null }, { versions: {} }, { kept: 2 }, { kept: 4 }, { kept: "3" }, { kept: 4, unavailable: -1 },
    { unavailable: 1 }, { unavailable: -1 }, { next: 0 }, { next: "0" }, { next: undefined }, { versions: [oldOne(1, "SECRET"), oldOne(2, "b"), oldOne(0, "c")] }, { versions: [oldOne(2, "SECRET"), oldOne(2, "b"), oldOne(0, "c")] },
    { versions: [oldOne(3, "SECRET"), oldOne(1, "b"), oldOne(0, "c")] }, { versions: [null, oldOne(1, "SECRET"), oldOne(0, "c")] },
    ...["case_status", "notes", "written_at"].map(gone => ({ versions: [oldOne(2, "SECRET"), oldOne(1, "b"), oldOne(0, "c", { [gone]: undefined })] })),
    ...[{ case_revision: -1 }, { case_revision: 2.5 }, { case_status: null }, { case_status: "odd" }, { notes: null }, { notes: 5 }, { written_at: null }, { written_at: "x" }, { replaced_at: null }, { replaced_at: "2026-12-29T24:00:00Z" }, { expires_at: null }, { expires_at: READ }, { expires_at: stamp(-1) },
      { written_at: stamp(-DAY + 1) }, { replaced_at: stamp(1) }, { written_at: stamp(1), replaced_at: stamp(2) }].map(first)]) {
    const web = await shelf(row); await web.reply(web.press("past"), { ...good(), ...extra });
    assert.doesNotMatch(web.past(), /SECRET|data-use/, JSON.stringify(extra)); assert.match(web.past(), /could not be shown|has changed/, JSON.stringify(extra));
    assert.strictEqual(web.body((web.type("mine"), web.save())).case_revision, 3, "the history never moves what a save is based on");
  }
});

test("#119 older pages carry on where the last one ended", async () => {
  const row = noted("a", "now", 120), list = (from, n) => Array.from({ length: n }, (_, i) => oldOne(from - i, "n" + (from - i) + ";"));
  const page = (from, n, next) => pastOf(row, list(from, n), { kept: 118, unavailable: 2, next }), start = async () => { const web = await shelf(row); await web.reply(web.press("past"), page(119, 50, 70)); return web; };
  const web = await start(); assert.match(web.past(), /data-more/); assert.match(web.past(), /2 earlier versions are not available/);
  let ask = web.press("more"); assert.match(ask.url, /\?before=70$/); web.press("more"); assert.strictEqual(web.asks().length, 2);
  await web.reply(ask, page(69, 50, 20)); assert.match(web.past(), /n119;/); assert.match(web.past(), /n20;/);
  ask = web.press("more"); await web.reply(ask, page(19, 18, null)); assert.match(web.past(), /n2;/); assert.doesNotMatch(web.past(), /data-more/);
  for (const wrong of [page(70, 50, 21), page(69, 49, 21), page(69, 50, null), { ...page(69, 50, 20), kept: 117, unavailable: 3 }, { ...page(69, 50, 20), case_revision: 121, unavailable: 3 }]) {
    const other = await start(); await other.reply(other.press("more"), wrong); assert.doesNotMatch(other.past(), /n119;|data-use/); assert.match(other.past(), /could not be shown|has changed/);
  }
  for (const wrong of [page(119, 50, 71), { ...page(119, 50, 70), kept: 50, unavailable: 70 }, pastOf(row, list(119, 51), { kept: 51, unavailable: 69 })]) {
    const other = await shelf(row); await other.reply(other.press("past"), wrong); assert.match(other.past(), /could not be shown/); assert.doesNotMatch(other.past(), /n119;/);
  }
  web.press("more"); assert.strictEqual(web.asks().length, 3, "there is nothing older");
  const failed = await start(); await failed.reply(failed.press("more"), new Error("offline")); assert.match(failed.past(), /could not be shown/);
});

test("#119 a late answer never reaches another window, the same shipment reopened, or a list hidden meanwhile", async () => {
  const row = noted("a", "now", 1), other = noted("b", "theirs", 1), answer = pastOf(row, [oldOne(0, "SECRET")]);
  for (const move of [web => web.close(), web => web.open(row), web => { web.close(); web.open(row); }, web => web.open(other), web => { web.close(); web.open(other); }]) {
    const web = await shelf(row, other), ask = web.press("past"); move(web); await web.reply(ask, answer); assert.doesNotMatch(web.past(), /SECRET/);
  }
  let web = await shelf(row, other); const early = web.press("past"); web.close(); web.open(row); const late = web.press("past");
  await web.reply(late, pastOf(row, [oldOne(0, "new answer")])); await web.reply(early, answer); assert.match(web.past(), /new answer/); assert.doesNotMatch(web.past(), /SECRET/);
  const slow = await shelf(row), first = slow.press("past"); slow.close(); slow.open(row); await slow.reply(slow.press("past"), answer); await slow.reply(first, new Error("late")); assert.match(slow.past(), /SECRET/, "an old failure does not hide a newer list");
  web.close(); assert.doesNotMatch(web.past(), /new answer/); assert.strictEqual(web.run("past"), null, "nothing old stays in memory");
  for (const gone of [[clone(other)], [clone(other), { ...clone(row), case_revision: null }]]) {  // no longer listed, or damaged
    web = await shelf(row, other); await web.reply(web.press("past"), answer); assert.match(web.past(), /SECRET/);
    await web.refresh(liveWith(gone)); assert.doesNotMatch(web.past(), /SECRET/);
  }
  web = await shelf(row, other); await web.reply(web.press("past"), answer); await web.refresh({ ...liveWith([]), mode: "demo" }); assert.doesNotMatch(web.past(), /SECRET/);
});

const using = async (row, versions, before = () => {}) => { const web = await listed(row, versions); await before(web); return { web, check: web.press("use", versions[0].case_revision) }; };
test("#119 use this text copies only the words, after asking the server again, and saves nothing", async () => {
  const row = noted("a", "now", 2, { case_status: "investigating" }), versions = [oldOne(1, "one\r\ntwo", { case_status: "carrier_contacted" }), oldOne(0, "zero")];
  const { web, check } = await using(row, versions);
  assert.match(check.url, /\?before=2$/); assert.strictEqual(web.note(), "now", "not before the server confirms it");
  await web.reply(check, pastOf(row, versions));
  assert.deepStrictEqual([web.note(), web.status(), web.sent().length], ["one\ntwo", "investigating", 0]);
  assert.doesNotMatch(web.says(), /Someone else|Saved now/);
  await web.refresh(liveWith([clone(row)])); assert.strictEqual(web.note(), "one\ntwo");
  assert.match(web.says(), /Not saved yet/); assert.ok(!web.canUse(1) && !web.canUse(0), "off while there is unsaved text");
  const sent = web.save(); assert.deepStrictEqual(web.body(sent), { case_status: "investigating", notes: "one\ntwo", case_revision: 2 });
  await web.reply(sent, { error: "c", conflict: words(row, "someone else", 3) }, 409);
  assert.match(web.says(), /someone else/); assert.strictEqual(web.note(), "one\ntwo");
  const same = await using(row, versions); await same.web.reply(same.check, pastOf(row, versions));
  await same.web.refresh(liveWith([{ ...clone(row), ...words(row, "theirs", 3) }])); assert.strictEqual(same.web.note(), "one\ntwo", "a copied text counts as the person's own"); assert.match(same.web.says(), /theirs/);
});

test("#119 use this text is off while anything is unsaved, saving, unsure or in conflict", async () => {
  const row = noted("a", "now", 2), versions = [oldOne(1, "old"), oldOne(0, "zero")];
  for (const make of [web => web.type("typed"), web => web.type("now", "investigating"), web => { web.type("typed"); web.save(); }, async web => { web.type("typed"); await web.reply(web.save(), new Error("lost")); },
    web => { web.type("typed"); web.type("now"); web.save(); }, async web => { web.type("typed"); await web.reply(web.save(), new Error("lost")); web.type("now"); },
    async web => { web.type("typed"); await web.reply(web.save(), { error: "c", conflict: words(row, "theirs", 3) }, 409); web.type("now"); },
    async web => { web.type("typed"); await web.reply(web.save(), { error: "c", conflict: words(row, "theirs", 3) }, 409); }]) {
    const web = await listed(row, versions); await make(web); const n = web.asks().length, text = web.note();
    assert.ok(!web.canUse(1)); web.press("use", 1); assert.deepStrictEqual([web.asks().length, web.note()], [n, text]);
  }
  const web = await listed(row, versions); web.type("typed"); web.type("now"); assert.ok(web.canUse(1), "typed back to the saved text: nothing is unsaved");
  web.press("use", 1); web.press("use", 1); web.press("past"); assert.strictEqual(web.asks().length, 2, "one check at a time");
  const bare = await listed(row, [oldOne(1, "old"), oldOne(0, "", { case_status: null, notes: null, written_at: null })]); bare.press("use", 0); assert.strictEqual(bare.asks().length, 1);
});

test("#119 what was typed, saved, closed, deleted or expired during the check wins", async () => {
  const row = noted("a", "now", 2), versions = [oldOne(1, "old"), oldOne(0, "zero")];
  for (const typed of ["typed", "now"]) {
    const { web, check } = await using(row, versions); web.type("typed"); web.type(typed); await web.reply(check, pastOf(row, versions));
    assert.strictEqual(web.note(), typed); assert.match(web.past(), /Nothing was copied/);
  }
  for (const [answer, status] of [[pastOf(row, [oldOne(0, "zero")])], [pastOf(row, [])], [pastOf(row, [oldOne(1, "other"), oldOne(0, "zero")])], [pastOf(row, [oldOne(1, "old", { case_status: "investigating" }), oldOne(0, "zero")])],
    [pastOf(row, [oldOne(1, "old", { written_at: stamp(-DAY + 1) }), oldOne(0, "zero")])], [pastOf(row, [oldOne(1, "old", { replaced_at: stamp(1) }), oldOne(0, "zero")])],
    [pastOf({ ...row, case_revision: 3 }, versions)], [new Error("offline")], [{ error: "x" }, 503], [{}]]) {
    const { web, check } = await using(row, versions); await web.reply(check, answer, status);
    assert.strictEqual(web.note(), "now", JSON.stringify(answer)); assert.ok(!web.canUse(1)); assert.match(web.past(), /could not be shown|has changed|no longer available/);
    assert.strictEqual(web.body((web.type("mine"), web.save())).case_revision, 2);
  }
  const { web, check } = await using(row, versions); web.close(); web.open(row); await web.reply(check, pastOf(row, versions)); assert.strictEqual(web.note(), "now");
  const saving = await using(row, versions); saving.web.save(); await saving.web.reply(saving.check, pastOf(row, versions)); assert.strictEqual(saving.web.note(), "now"); assert.match(saving.web.past(), /Nothing was copied/);
  const slow = await using(row, [oldOne(1, "old", { expires_at: stamp(60000) }), oldOne(0, "zero")]); slow.web.run("past.at.wall-=61000");
  await slow.web.reply(slow.check, pastOf(row, versions)); assert.strictEqual(slow.web.note(), "now"); assert.match(slow.web.past(), /no longer available/);
});

test("#119 the newest expiry the server gave counts at the moment of copying", async () => {
  const row = noted("a", "now", 2), versions = [oldOne(1, "old"), oldOne(0, "zero")];
  const shorter = pastOf(row, [oldOne(1, "old", { expires_at: stamp(5000) }), oldOne(0, "zero", { expires_at: stamp(5000) })]);
  for (const answer of [shorter, pastOf(row, versions, { as_of: stamp(29 * DAY - 5000) })]) for (const clock of ["wall", "steady"]) {
    const late = await using(row, versions); late.web.run(`past.at.${clock}-=6000`); await late.web.reply(late.check, answer);
    assert.strictEqual(late.web.note(), "now", "it expired on the way"); assert.doesNotMatch(late.web.past(), /old|zero|data-use/); assert.match(late.web.past(), /no longer available/);
    const { web, check } = await using(row, versions); await web.reply(check, answer);
    assert.strictEqual(web.note(), "old", "still in time"); web.type("now");
    web.run(`past.at.${clock}-=6000;expirePast()`); assert.doesNotMatch(web.past(), /data-use/, "every version keeps its newest, shorter time"); assert.match(web.past(), /2 earlier versions are not available/);
  }
  const longer = pastOf(row, versions), early = await listed(row, shorter.versions), check = early.press("use", 1);
  early.run("past.at.wall-=6000"); await early.reply(check, longer); assert.strictEqual(early.note(), "now", "a later answer never extends an earlier limit");
});

test("#119 a list is dropped when the follow-up it belongs to moves on", async () => {
  const row = noted("a", "now", 1), web = await listed(row, [oldOne(0, "SECRET")]);
  await web.refresh(liveWith([{ ...clone(row), ...words(row, "theirs", 2) }])); assert.strictEqual(web.note(), "theirs"); assert.doesNotMatch(web.past(), /SECRET/);
  const mine = await listed(row, [oldOne(0, "SECRET")]); mine.type("new"); await mine.reply(mine.save(), { saved: true, changed: true, ...words(row, "new", 2) }); assert.doesNotMatch(mine.past(), /SECRET/);
  const late = await shelf(row), ask = late.press("past"); await late.refresh(liveWith([{ ...clone(row), ...words(row, "theirs", 2) }])); await late.reply(ask, pastOf(row, [oldOne(0, "SECRET")])); assert.doesNotMatch(late.past(), /SECRET/);
});

test("#119 an expired version leaves an open window, by the server's times, also after a sleep", async () => {
  const row = noted("a", "now", 2), versions = [oldOne(1, "later"), oldOne(0, "SOON", { expires_at: stamp(60000) })];
  for (const clock of ["wall", "steady"]) {
    const web = await listed(row, versions), timer = web.timers.filter(t => t.fn.name === "expirePast").at(-1);
    assert.ok(timer.ms > 0 && timer.ms <= 60000, String(timer.ms));
    timer.fn(); assert.match(web.past(), /SOON/, "not early");
    web.run(`past.at.${clock}-=61000;expirePast()`); assert.doesNotMatch(web.past(), /SOON/); assert.match(web.past(), /later/); assert.match(web.past(), /1 earlier version is not available/);
    web.press("use", 0); assert.strictEqual(web.asks().length, 1);
  }
  const far = await listed(row, [oldOne(1, "x", { expires_at: stamp(3000 * DAY) }), oldOne(0, "y", { expires_at: stamp(3000 * DAY) })]);
  assert.ok(far.timers.filter(t => t.fn.name === "expirePast").at(-1).ms <= 2 ** 31 - 1, "a longer wait would fire at once");
  const source = fs.readFileSync(require("node:path").join(__dirname, "static/workspace.js"), "utf8");
  for (const event of ["visibilitychange", "pageshow"]) assert.match(source, new RegExp(`addEventListener\\("${event}",expirePast\\)`));
});

test("#119 a refusal that surely saved nothing is not called unconfirmed", async () => {
  const row = noted("a", "old", 1);
  for (const [body, says] of [[{ error: "Saving is off.", saved: false }, /Not saved: Saving is off\./], [{ error: "x" }, /Not confirmed/], [{ error: "x", saved: "false" }, /Not confirmed/]]) {
    const web = await desk(clone(row)); web.open(row); web.type("mine"); await web.reply(web.save(), body, 503); assert.match(web.says(), says); assert.strictEqual(web.note(), "mine");
  }
  const web = await desk(clone(row)); web.open(row); web.type("mine"); await web.reply(web.save(), new Error("lost"));
  await web.reply(web.save(), { error: "Saving is off.", saved: false }, 503);
  assert.match(web.says(), /This attempt was not saved: Saving is off\. An earlier one may have been\./, "it says nothing about the save whose answer was lost");
});

test("#127 the Shopify order panel never shows unknown contents as complete", async () => {
  const web = await site(liveWith([])), item = (name, qty) => ({ name, sku: "S-" + name, qty });
  const show = async (order, row) => {
    web.run(`state.selected=7;$("detail-dialog").open=true`);
    web.run(`loadOrder(${JSON.stringify({ id: 7, client_id: "a", ssk_id: "s1", ...row })})`);
    web.requests.at(-1).answer({ order: { name: "#1", financial: "PAID", fulfillment: "FULFILLED", ...order }, flag_text: ["Items could not be compared"] });
    await flush(); await flush();
    const [, shop, sent] = web.cells["order-panel"].innerHTML.match(/(<h4>Items in Shopify.*?)(<h4>Items in this shipment.*?)<h4>Ship to/s);
    return { shop, sent };
  };
  const good = await show({ items: [item("A", 2), item("Z", 0)], items_truncated: false }, { items: [item("A", 2)], items_truncated: false });
  assert.match(good.shop, /<h4>Items in Shopify<\/h4>/); assert.match(good.sent, /<h4>Items in this shipment<\/h4>/);
  assert.match(good.shop, /A × 2</); assert.match(good.shop, /Z × 0</); assert.match(good.sent, /A × 2</);
  const bad = await show({ items: [item("<b>", null), item("Z", 0)], items_truncated: true }, { items: [item("A", 1)], items_truncated: true });
  assert.match(bad.shop, /Items in Shopify \(list incomplete\)<\/h4>/); assert.match(bad.sent, /Items in this shipment \(list incomplete\)<\/h4>/);
  assert.match(bad.shop, /&lt;b&gt; × unknown</); assert.match(bad.shop, /Z × 0</); assert.doesNotMatch(bad.shop, /<b>|× <|null|first 30/);
  const none = await show({ items: [], items_truncated: true }, { items: [], items_truncated: true });
  assert.match(none.sent, /\(list incomplete\).*Not listed by ShipSidekick/);
});

test("#127 the queue's own parcel items show unknown, never a net or partial amount", async () => {
  // The rows come from the real adapter, so an amount it makes up would be seen here.
  const code = `import json, ssk_shipments as s
line = lambda name, q: {"quantity": q, "productVariant": {"sku": name, "product": {"name": name}}}
print(json.dumps([s.to_row({"id": "s1", "createdAt": "2026-10-01T10:00:00Z", "packages": [{"lineItems": [line("A", q) for q in qs]}, {"lineItems": [line("B", 4)]}]}, "a")
                  for qs in ([2, -1], [-1, 2], [0], [2, 0], [2, None], [True], [1.5], [2, 1])]))`;
  const made = require("node:child_process").spawnSync(process.env.PYTHON || "python3", ["-B", "-c", code], { cwd: __dirname, encoding: "utf8" });
  assert.strictEqual(made.status, 0, made.stderr);
  const web = await site(liveWith([])), rows = JSON.parse(made.stdout);
  for (const [i, row] of rows.entries()) {
    web.run(`state.selected=7;$("detail-dialog").open=true;loadOrder(${JSON.stringify({ ...row, id: 7 })})`);
    web.requests.at(-1).answer({ order: { name: "#1", financial: "PAID", fulfillment: "FULFILLED", items: [], items_truncated: true }, flag_text: [] });
    await flush(); await flush();
    const sent = web.cells["order-panel"].innerHTML.match(/<h4>Items in this shipment.*?<h4>Ship to/s)[0], last = i === rows.length - 1;
    assert.match(sent, last ? /A × 3</ : /A × unknown</, `case ${i}`); assert.match(sent, /B × 4</);
    assert.strictEqual(/\(list incomplete\)/.test(sent), !last, `case ${i}`);
  }
});

test("#127 a malformed parcel name or code never reaches the page", async () => {
  const code = `import json, ssk_shipments as s
bad = {"private_address": "SYNTHETIC_PRIVATE_SENTINEL"}
print(json.dumps([s.to_row({"id": "s1", "createdAt": "2026-10-01T10:00:00Z", "packages": [{"lineItems": [
    {"quantity": q, "productVariant": {"sku": sku, "title": bad, "product": {"name": name}}},
    {"quantity": 4, "productVariant": {"sku": "B", "product": {"name": "B"}}}]}]}, "a")
    for q in (None, -1, 2) for sku, name in ((bad, bad), ("A", bad), (bad, "A"), ([bad], [bad]))]))`;
  const made = require("node:child_process").spawnSync(process.env.PYTHON || "python3", ["-B", "-c", code], { cwd: __dirname, encoding: "utf8" });
  assert.strictEqual(made.status, 0, made.stderr);
  const web = await site(liveWith([])), rows = JSON.parse(made.stdout);
  assert.strictEqual(rows.length, 12);
  for (const [i, row] of rows.entries()) {
    web.run(`state.selected=7;$("detail-dialog").open=true;loadOrder(${JSON.stringify({ ...row, id: 7 })})`);
    web.requests.at(-1).answer({ order: { name: "#1", financial: "PAID", fulfillment: "FULFILLED", items: [], items_truncated: true }, flag_text: [] });
    await flush(); await flush();
    const page = web.cells["order-panel"].innerHTML, sent = page.match(/<h4>Items in this shipment.*?<h4>Ship to/s)[0];
    assert.doesNotMatch(page, /SENTINEL|private_address|object Object/, `case ${i}`);
    assert.match(sent, /\(list incomplete\)/); assert.match(sent, /B × 4</);
    assert.match(sent, i < 8 ? / × unknown</ : / × 2</, `case ${i}`);
  }
});

// ---- #132 part A: badly formed ShipSidekick values. The answer comes from the real server code with a fake network.
const SENTINEL = /SYNTHETIC_PRIVATE_SENTINEL|private_address|object Object/;
const served = python => {
  const code = `import json, test_shipment_values as t
case = t.Whole(); case.setUp()
${python}
answer, _ = case.visit("/api/workspace", {"in-transit": [shipments]})
print(json.dumps(answer.get_json()))`;
  const made = require("node:child_process").spawnSync(process.env.PYTHON || "python3", ["-B", "-c", code], { cwd: __dirname, encoding: "utf8" });
  assert.strictEqual(made.status, 0, made.stderr);
  return JSON.parse(made.stdout);
};
const unread = (rows, ...kinds) => ({ unread: { rows, kinds } });

test("#132 badly formed values never reach the page or the file, which say the client is partly read", async () => {
  const body = served(`bad = {"private_address": t.MARK}
shipments = [t.raw(bad), t.raw("s2", order={"name": bad}), t.raw("s3", voidStatus=bad), t.raw("s4", trackingCode=bad), t.tracker(carrierCode=bad, trackingUrl=bad, trackingDetails=[{**t.SCAN, "message": bad}]),
    t.raw("s6", createdAt=bad, packages=bad)]`);
  const web = await site(body, "muravai");
  web.show("all");
  const row = "Partly read: Muravai (5 shipments not fully readable: ID (may be listed twice), order number, void, scans, dates)";
  assert.ok(web.line().includes(row), web.line());
  assert.strictEqual(web.counts().at(-1), "6?");
  const file = web.csv();
  assert.strictEqual(file.length, 7);
  for (const line of file.slice(1)) assert.match(line.at(-1), /^INCOMPLETE: 5 shipments not fully readable: ID \(may be listed twice\), order number, void, scans, dates, read at /);
  let shown = web.table() + web.line() + web.notice() + JSON.stringify(file);
  web.state.data.shopify_orders = [];
  for (const r of body.shipments) { web.run(`details(${r.id})`); shown += detail(web); }
  assert.doesNotMatch(shown, SENTINEL);
  assert.match(shown, /Scan text could not be read/);
});

test("#132 an unreadable last-received date, or a repeat that hides an unreadable value, makes the client partly read", async () => {
  const cases = [['[t.raw(updatedAt=bad)]', "dates"], ['[t.raw(updatedAt="soon")]', "dates"]];
  for (const [bad, kind] of [["order={'name': bad}", "order number"], ["voidStatus=bad", "void"]]) cases.push([`[t.raw(${bad}), t.raw()]`, kind], [`[t.raw(), t.raw(${bad})]`, kind]);
  for (const [shipments, kind] of cases) {
    const web = await site(served(`bad = {"private_address": t.MARK}\nshipments = ${shipments}`), "muravai");
    web.show("all");
    const reason = `1 shipment not fully readable: ${kind}`, file = web.csv();
    assert.ok(web.line().includes(`Partly read: Muravai (${reason})`), web.line());
    assert.strictEqual(web.counts().at(-1), "1?");
    assert.strictEqual(file.length, 2); assert.ok(file[1].at(-1).startsWith(`INCOMPLETE: ${reason}, read at `), file[1].at(-1));
    assert.doesNotMatch(web.table() + web.line() + web.notice() + JSON.stringify(file), SENTINEL);
  }
  for (const shipments of ["[t.raw()]", "[t.raw(), t.raw()]"]) {
    const web = await site(served(`shipments = ${shipments}`), "muravai");
    web.show("all"); assert.strictEqual(web.counts().at(-1), "1"); assert.strictEqual(web.line(), "");
  }
});

test("#132 a client that could not be fully read shows no count as exact or as a minimum", async () => {
  const web = await site(workspace([full("a", 1, unread(1, "id")), full("b", 1), full("c", 0)], [parcel("a", "watch", { ssk_id: null, unread: ["id"] }), parcel("b", "watch", { unread: [] })]));
  for (const [client, first] of [["all", "2?"], ["a", "1?"], ["b", "1"], ["c", "0"]]) { web.choose(client); assert.strictEqual(web.counts()[0], first, client); }
  web.choose("a");
  assert.deepStrictEqual(web.counts(), ["1?", "1?", "—", "—", "1?", "1?"]);
  assert.match(web.line(), /Partly read: Client A \(1 shipment not fully readable: ID \(may be listed twice\)\)/);
  web.choose("all"); assert.match(web.notice(), /Client A 1\? \(1 shipment not fully readable/); assert.match(web.notice(), /Client B 1[,.]/);
  assert.match(web.table(), /May be listed twice/); assert.strictEqual(web.table().match(/May be listed twice/g).length, 1);
  const none = await site(workspace([full("a", 0, unread(1, "order")), full("b", 0), full("c", 0)]), "a");
  assert.deepStrictEqual(none.counts(), all("—"));
  const both = await site(workspace([cut("a", 1, unread(2, "void", "scans")), full("b", 0), full("c", 0)], [parcel("a")]), "a");
  assert.match(both.line(), /list cut off; 2 shipments not fully readable: void, scans/); assert.strictEqual(both.counts()[0], "1?");
  await both.refresh(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a")]));
  assert.strictEqual(both.counts()[0], "1", "a clean read clears it"); assert.strictEqual(both.line(), "");
});

test("#132 a completeness record of the wrong form is unclear, never complete", async () => {
  for (const bad of [undefined, null, 0, [], "x", {}, { rows: 1 }, { rows: 1, kinds: [] }, { rows: 0, kinds: ["id"] }, { rows: -1, kinds: ["id"] }, { rows: "1", kinds: ["id"] }, { rows: 1.5, kinds: ["id"] },
    { rows: 1, kinds: "id" }, { rows: 1, kinds: ["address"] }, { rows: 1, kinds: ["toString"] }, { rows: 1, kinds: [["id"]] }, { rows: 1, kinds: [null] }]) {
    const web = await site(workspace([full("a", 1, { unread: bad }), full("b", 0), full("c", 0)], [parcel("a")]), "a");
    assert.match(web.line(), /Unclear/, JSON.stringify(bad)); assert.strictEqual(web.counts()[0], "1+");
  }
  for (const bad of ["id", {}, ["address"], [null], [["id"]], 5, true]) {
    const web = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a", "watch", { unread: bad })]), "a");
    assert.match(web.line(), /Unclear/, JSON.stringify(bad)); assert.strictEqual(web.counts()[0], "—");
  }
  const hidden = await site(workspace([full("a", 1), full("b", 0), full("c", 0)], [parcel("a", "watch", { unread: ["id"] })]), "a");
  assert.match(hidden.line(), /Unclear/, "a marked row in a store that claims to be fully read");
});

const opened = async rows => {
  const web = await site(workspace(everyClient(id => full(id, rows.filter(r => r.client_id === id).length, unread(rows.filter(r => r.client_id === id && r.unread?.length).length,
    ...new Set(rows.filter(r => r.client_id === id).flatMap(r => r.unread || []))))), rows, { shopify_orders: ["a", "b"] }));
  web.run(`$("detail-content").insertAdjacentHTML=function(where,html){this.innerHTML+=html}`);
  return web;
};
const answered = (web, request, name) => { request.answer({ order: { name, financial: "PAID", fulfillment: "FULFILLED", items: [], items_truncated: false, address: { name: "Person " + name } }, flag_text: [] }); return flush().then(flush); };

test("#132 no order button without a usable ID or a readable order number", async () => {
  const rows = [parcel("a", "watch", { ssk_id: null, unread: ["id"] }), parcel("a", "watch", { ssk_id: "s2", order_number: null, unread: ["order"] }), parcel("a", "watch", { ssk_id: "s3", unread: [] })];
  const web = await opened(rows);
  const open = r => { web.run(`details(${r.id})`); return detail(web); };
  assert.doesNotMatch(open(rows[0]), /order-load/); assert.match(detail(web), /no usable ID.*may be listed twice.*Shopify is not searched/s);
  assert.doesNotMatch(open(rows[1]), /order-load/); assert.match(detail(web), /order number could not be read.*Shopify is not searched/s);
  assert.match(detail(web), /Order number not readable/); assert.match(web.table(), /Order number not readable/); assert.doesNotMatch(detail(web), /Unlinked order/);
  assert.match(open(rows[2]), /order-load/); assert.doesNotMatch(detail(web), /could not be read|listed twice/);
});

test("#132 after a refresh or a reorder an old order answer never appears under another shipment", async () => {
  const one = parcel("a", "watch", { ssk_id: "one", id: 1, order_number: "#ONE", unread: [] }), two = parcel("a", "watch", { ssk_id: "two", id: 2, order_number: "#TWO", unread: [] });
  const other = parcel("b", "watch", { ssk_id: "one", id: 1, order_number: "#B", unread: [] });
  const now = rows => workspace(everyClient(id => full(id, rows.filter(r => r.client_id === id).length)), rows, { shopify_orders: ["a", "b"] });
  for (const next of [[{ ...two, id: 1 }, { ...one, id: 2 }], [other]]) {
    const web = await opened([one, two]);
    web.run("details(1)"); web.cells["order-load"].listeners.click();
    const old = web.requests.at(-1);
    assert.match(old.url, /client_id=a&shipment=one$/);
    await web.refresh(now(next));
    web.run("details(1)");  // the same row number is now another shipment
    await answered(web, old, "#ONE");
    assert.doesNotMatch(web.cells["order-panel"].innerHTML, /#ONE/);
    web.cells["order-load"].listeners.click();
    assert.match(web.requests.at(-1).url, next[0] === other ? /client_id=b&shipment=one$/ : /client_id=a&shipment=two$/);
  }
  const web = await opened([one, two]);
  web.run("details(1)");
  await web.refresh(now([{ ...two, id: 1 }, { ...one, id: 2 }]));
  web.cells["order-load"].listeners.click();  // the window still shows the first shipment
  assert.match(web.requests.at(-1).url, /client_id=a&shipment=one$/);
  await answered(web, web.requests.at(-1), "#ONE");
  assert.match(web.cells["order-panel"].innerHTML, /#ONE/);
});

// ---- #132 part B: badly formed Shopify and stock values, through the real server code with a fake network.
const answers = python => {
  const code = `import json, shopify_source, ssk_source, test_shopify_values as t
bad = {"private_address": t.MARK}
site = t.Site(); site.setUp()
card = {"name": "Gift card", "sku": "G", "quantity": 1, "currentQuantity": 1, "requiresShipping": False}
hose = {**card, "name": "Shower Hose", "sku": "shower hose", "requiresShipping": True}
row = t.daily.row(1, "1x Shower Hose (shower hose)", order="#1001")
print(json.dumps(${python}))`;
  const made = require("node:child_process").spawnSync(process.env.PYTHON || "python3", ["-B", "-c", code], { cwd: __dirname, encoding: "utf8" });
  assert.strictEqual(made.status, 0, made.stderr);
  return JSON.parse(made.stdout);
};
const clientSite = async () => { const web = await site(liveWith([])); web.state.client = "muravai"; Object.assign(web.state.data, { daily_orders: ["muravai"] }); return web; };
const fileOf = (web, name) => { const before = web.files.length; web.run(`${name}()`); return web.files.length === before ? "" : web.files.at(-1).text; };

test("#132 a Shopify order that can't be read exactly shows only the reason, and a later good read shows the order", async () => {
  const list = answers(`[site.order(*pages, **more)[:2] for pages, more in [
    ([t.page(t.order(name=bad))], {}), ([t.page(t.order(), t.order("#2", id=bad))], {}), ([t.page(t.order(), info={"hasNextPage": True, "endCursor": bad})], {}),
    ([t.page(t.order())], {"extra": {shopify_source.ORDER_ADDRESS_QUERY: {"data": {"order": {"shippingAddress": {**t.shopify.ADDRESS, "city": bad}}}}}}),
    ([t.page(t.order())], {"extra": {shopify_source.ORDER_FULFILLMENTS_QUERY: {"data": {"order": {"fulfillments": [bad]}}}}}),
    ([t.page(t.order())], {})]]`);
  const web = await site(liveWith([])), row = JSON.stringify({ id: 7, client_id: "a", ssk_id: "s1", items: [] });
  for (const [i, [status, body]] of list.entries()) {
    web.run(`state.selected=7;$("detail-dialog").open=true;loadOrder(${row})`);
    web.requests.at(-1).answer(body, status);
    await flush(); await flush();
    const page = web.cells["order-panel"].innerHTML;
    assert.doesNotMatch(page, SENTINEL);
    if (i < list.length - 1) { assert.match(page, /^<p class="error">Shopify sent something that could not be read exactly/); assert.doesNotMatch(page, /#1001|Miami|not found|not available/i); }
    else { assert.match(page, /#1001/); assert.match(page, /Miami/); }
  }
});

test("#132 a daily order with an unreadable line shows no amount for it on the page or in the file", async () => {
  const list = answers(`[site.day(t.page(t.order(lineItems=lines, displayFulfillmentStatus=status), t.order("#1002", lineItems=t.listed(hose), displayFulfillmentStatus="UNFULFILLED")), labels=labels)[1]
    for status, labels in (("UNFULFILLED", []), ("FULFILLED", [row])) for lines in (t.listed(hose, {**hose, "name": bad}), t.listed(hose, bad), t.listed(hose, {**hose, "requiresShipping": bad}),
      t.listed({**card, "sku": bad}), {"nodes": [hose], "pageInfo": bad}, bad, t.listed(hose, {**hose, "quantity": bad}))]`);
  assert.strictEqual(list.length, 14);
  for (const body of list) {
    const web = await clientSite();
    web.state.daily = body; web.run("renderDaily()");
    const file = fileOf(web, "exportDaily"), page = Object.values(web.cells).map(c => c.innerHTML + c.textContent).join(" ");
    assert.doesNotMatch(page + file, SENTINEL);
    const lines = file.split("\r\n").map(line => line.slice(1, -1).split('","'));
    for (const line of lines.filter(l => l[3] === "#1001")) assert.strictEqual(line[5], "", line.join());
    assert.ok(lines.some(l => l[3] === "#1001")); assert.ok(lines.some(l => l[3] === "#1002" && l[5] === "MUR004 1"));
    for (const line of lines.slice(1, 1 + body.result.rows.length)) assert.deepStrictEqual([line[4], line[7], line[8], line[9]], Array(4).fill("withheld"));
    assert.match(page, /#1001/);
  }
});

test("#132 a refused daily read, catalog or stock read shows the reason and no numbers", async () => {
  const [day, shop, stock, goodStock] = answers(`[site.day(t.page(t.order(), t.order(name=bad)))[1], site.catalog(t.page(t.variant_node("Filtered Showerhead", "SH"), {**t.variant_node("Hose", "H"), "sku": bad}))[0],
    site.stock([t.level("v2")], [t.level(skuAliases=["A", bad])])[0], site.stock([t.level()])[0]]`);
  const web = await clientSite();
  Object.assign(web.state, { daily: day, shopify: [shop], ssk: [stock] });
  web.run("renderDaily();renderShopify();renderSsk()");
  const page = () => Object.values(web.cells).map(c => c.innerHTML + c.textContent).join(" ");
  const files = ["exportDaily", "exportShopify", "exportSsk"].map(name => fileOf(web, name));
  assert.doesNotMatch(page() + files.join(), SENTINEL);
  assert.strictEqual(files[0], ""); assert.match(files[1], /NOT LOADED: Shopify sent something that could not be read exactly/); assert.strictEqual(files[1].split("\r\n").length, 2); assert.strictEqual(files[2], "");
  assert.match(web.cells["shopify-error"].innerHTML, /not loaded.*could not be read exactly/); assert.match(web.cells["ssk-error"].innerHTML, /not loaded.*could not be read exactly/);
  assert.match(page(), /Shopify sent something that could not be read exactly/);
  assert.doesNotMatch(web.cells["ssk-rows"].innerHTML + web.cells["shopify-rows"].innerHTML, /Showerhead|SH</);
  web.state.ssk = [goodStock]; web.run("renderSsk()");
  assert.match(fileOf(web, "exportSsk"), /"5"/, "a good read shows its numbers");
});
