"use strict";
// Issue #54: read-only warehouse questions page. No inline script (CSP script-src 'self').
const $ = id => document.getElementById(id);
const GROUPS = [
  ["needs_answer", "Needs your answer"],
  ["not_arrived", "Not arrived yet: tell us when it comes in"],
  ["received", "Received: thank you"],
];
let slackText = "";
let loading = false;

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function toast(text) {
  const t = $("toast");
  t.textContent = text;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.hidden = true; }, 2600);
}

function days(n) { return n === null || n === undefined ? "" : `open ${n} day${n === 1 ? "" : "s"}`; }

function card(item, n) {
  const c = el("article", `cl-card ${item.group} ${item.status}${item.urgent ? " urgent" : ""}`);
  const head = el("div", "cl-card-head");
  head.append(el("span", "cl-num", String(n)));
  if (item.shipment) head.append(el("span", "cl-po", item.shipment));
  if (item.urgent && item.status === "open") head.append(el("span", "cl-badge urgent", "URGENT"));
  if (item.status === "answered") head.append(el("span", "cl-badge answered", "Answered: we are checking"));
  if (item.auto) head.append(el("span", "cl-badge auto", "From the Incoming Stocks sheet"));
  if (item.days_open) head.append(el("span", `cl-days${item.days_open >= 7 ? " old" : ""}`, days(item.days_open)));
  c.append(head);
  c.append(el("p", "cl-question", item.question));
  if (item.need) {
    const need = el("div", "cl-need");
    need.append(el("span", "cl-label", "What we need"));
    item.need.split(";").map(s => s.trim()).filter(Boolean).forEach(s => need.append(el("span", "cl-chip", s)));
    c.append(need);
  }
  if (item.products && item.products.length) c.append(el("p", "cl-meta", "Products: " + item.products.join(", ")));
  if (item.tracking.length) {
    const tr = el("div", "cl-tracking");
    tr.append(el("span", "cl-label", item.tracking.length === 1 ? "Tracking" : `Tracking (${item.tracking.length})`));
    item.tracking.forEach(t => tr.append(el("code", "", t)));
    c.append(tr);
  }
  if (item.carrier || item.carrier_date) {
    c.append(el("p", "cl-meta", `Carrier says: ${[item.carrier, item.carrier_date].filter(Boolean).join(" · ")}`));
  }
  if (item.answer) c.append(el("p", "cl-answer", `Answer${item.answered_by ? " (" + item.answered_by + ")" : ""}: ${item.answer}`));
  return c;
}

function render(data) {
  slackText = data.slack_text || "";
  $("copy").disabled = !slackText;
  $("checked").textContent = `Checked ${data.checked}. Read-only: this page changes nothing.`;
  const s = data.summary;
  const sum = $("summary");
  sum.replaceChildren();
  [["Open questions", s.open, s.open ? "need_answer" : "ok"], ["Urgent today", s.urgent, s.urgent ? "urgent" : "ok"],
   ["Oldest question", s.oldest_days ? `${s.oldest_days} days` : "—", s.oldest_days >= 7 ? "urgent" : "ok"],
   ["Answered, being checked", s.answered, "info"], ["Done", s.closed, "ok"]].forEach(([label, value, tone]) => {
    const m = el("div", `cl-metric ${tone}`);
    m.append(el("span", "cl-metric-label", label), el("strong", "", String(value)));
    sum.append(m);
  });
  sum.hidden = false;

  const wrap = $("clients");
  wrap.replaceChildren();
  if (!data.clients.length) wrap.append(el("p", "cl-empty", "Nothing open. Thank you!"));
  data.clients.forEach(client => {
    const sec = el("section", "cl-client");
    const h = el("div", "cl-client-head");
    h.append(el("h2", "", client.name));
    const stats = el("div", "cl-client-stats");
    stats.append(el("span", client.open ? "cl-pill open" : "cl-pill ok", `${client.open} open`));
    if (client.urgent) stats.append(el("span", "cl-pill urgent", `${client.urgent} urgent`));
    if (client.oldest_days) stats.append(el("span", "cl-pill", `oldest ${client.oldest_days} days`));
    h.append(stats);
    sec.append(h);
    let n = 0;
    GROUPS.forEach(([key, title]) => {
      const items = client[key];
      if (!items.length) return;
      const g = el("div", `cl-group ${key}`);
      g.append(el("h3", "", `${title} (${items.length})`));
      const list = el("div", "cl-cards");
      items.forEach(it => list.append(card(it, ++n)));
      g.append(list);
      sec.append(g);
    });
    wrap.append(sec);
  });

  const done = $("done");
  done.replaceChildren();
  if (data.done.length) {
    const d = el("details");
    d.append(el("summary", "", `Done (${data.done.length})`));
    const list = el("div", "cl-cards");
    data.done.forEach((it, i) => list.append(card(it, i + 1)));
    d.append(list);
    done.append(d);
  }
  done.hidden = !data.done.length;

  const pr = $("problems");
  pr.replaceChildren();
  if (data.problems.length) {
    pr.append(el("h2", "", "Rows in the Sheet we could not read (staff only)"));
    const ul = el("ul");
    data.problems.forEach(p => ul.append(el("li", "", `Row ${p.row}: ${p.reason}${p.question ? " · " + p.question : ""}`)));
    pr.append(ul);
  }
  pr.hidden = !data.problems.length;
  $("note").textContent = data.auto_note || "";
}

async function load(fresh) {
  if (loading) return;
  loading = true;
  $("error").hidden = true;
  $("checked").textContent = "Loading…";
  try {
    const res = await fetch("/api/clarifications" + (fresh ? "?fresh=1" : ""), { credentials: "same-origin" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `The list could not be loaded (${res.status}).`);
    render(data);
  } catch (err) {
    $("checked").textContent = "";
    $("error").textContent = err.message + " No questions are shown, so nothing here is guessed.";
    $("error").hidden = false;
    $("summary").hidden = true;
    $("clients").replaceChildren();
    $("copy").disabled = true;
  } finally {
    loading = false;
  }
}

$("refresh").addEventListener("click", () => load(true));
$("print").addEventListener("click", () => window.print());
$("copy").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText(slackText); toast("Copied. Paste it in #inventory-updates."); }
  catch (_) { toast("Copy is blocked in this browser. Select the text from the printout instead."); }
});
load(false);
setInterval(() => { if (!document.hidden) load(false); }, 60000);
