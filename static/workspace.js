"use strict";
// One wording for rule status across panels (Issue #70). APPROVAL_RECORD_MISSING is a REVIEW state.
const ruleStatusText=s=>s==="NONE"?"no rules yet (REVIEW)":s==="APPROVED"?"approved":s==="APPROVAL_RECORD_MISSING"?"marked approved, but the approval record is missing (review)":s==="PROPOSED"?"proposed, not yet approved":String(s||"none").toLowerCase();
const $ = (id) => document.getElementById(id);
const state = {section:"movement", client:"all", filter:"exceptions", search:"", carrier:"all", page:1, data:null, selected:null, inventorySources:null, inventoryAsOf:null, inventoryRequest:0, calculated:null, calculatedError:null, shopify:null, shopifyError:null, ssk:null, sskError:null, panelRequests:{}, shopifyShown:200, incoming:null, incomingError:null, incomingRequest:0, incomingHistory:false, orderRequest:0, refresh:0, stale:false};
const PAGE_SIZE = 10;
const tierNames = {critical:"Critical",urgent:"Urgent",watch:"Watch",monitoring:"Monitoring",delivered:"Delivered",cancelled:"Cancelled",data_gap:"Missing data"};
const statusNames = {pre_transit:"Label created",in_transit:"In transit",out_for_delivery:"Out for delivery",available_for_pickup:"Ready for pickup",delivered:"Delivered",unknown:"Unknown",failure:"Carrier exception",return_to_sender:"Returning",cancelled:"Cancelled"};
const caseNames = {open:"Not started",investigating:"Investigating",carrier_contacted:"Carrier contacted"};
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const date = (v, full=false) => v ? new Date(v).toLocaleString(undefined, full ? {month:"short",day:"numeric",year:"numeric",hour:"numeric",minute:"2-digit"} : {month:"short",day:"numeric"}) : "Not available";
const carrierName = c => c === "fedex" ? "FedEx" : c.toUpperCase();
const clientName = id => state.data?.clients.find(c=>c.id===id)?.name || id;
// #117: what the server says it read, decided once per client ON THE CLIENT LIST. The notice, sidebar, counts,
// table and CSV all use this, so none of them can show 0 for shipments that were not read. "full" means the
// server reports it read its whole queue; anything missing, duplicated or contradictory is "unclear".
const wholeNumber = n => Number.isInteger(n) && n>=0;
const goodRevision = v => Number.isSafeInteger(v) && v>=0;
const lines = v => String(v??"").replace(/\r\n?/g,"\n");
const words = v => typeof v==="string" && v.trim()!=="";
const UNCLEAR = "The server's answer for this client is unclear.";
function realTime(v){
  const m=typeof v==="string" && /^(\d{4})-(\d\d)-(\d\d)T\d\d:\d\d.*(Z|[+-]\d\d:\d\d)$/.exec(v);
  return !!m && !isNaN(Date.parse(v)) && new Date(Date.UTC(+m[1],m[2]-1,+m[3])).getUTCDate()===+m[3];
}
// An answer that cannot be tied to a client list is a failed refresh; it never replaces good data.
function checkAnswer(data){
  const list=data?.clients, unique=key=>new Set(list.map(c=>c[key].trim())).size===list.length;
  if(!["ssk","live","demo"].includes(data?.mode) || !Array.isArray(data.shipments) || !Array.isArray(list) || !list.length
    || !list.every(c=>words(c?.id) && words(c.name) && c.id!=="all") || !unique("id") || !unique("name"))
    throw new Error("The server's answer could not be used. Please try again.");
}
// Every field the table, search, export or details window reads. An optional field may be missing or empty; anything
// else of the wrong kind makes the row unusable, so it is left out and its client becomes unclear.
const optional = check => v => v==null || check(v);
// The page's copy of the server's rule (tracking.classify), only to refuse a row whose tier is not the one its own
// status, dates and days give. The row is never given another tier. A test runs both against each other.
const tierDays = {monitoring:4,watch:6,urgent:9,critical:Infinity};  // the most days each tier holds
function expectedTier(r){
  if(["delivered","cancelled"].includes(r.carrier_status))return r.carrier_status;
  if(!(r.last_movement_at||r.carrier_status==="pre_transit"&&(r.shipped_at||r.label_created_at)))return "data_gap";
  return Object.keys(tierDays).find(t=>r.days<=tierDays[t]);
}
// Days are counted from the last scan, else the shipped date, else the label. They may be more than the answer's own
// time gives (it can be an older read), never fewer; five minutes allow for a day ending while the answer was made.
function daysFit(r,at){
  const from=r.last_movement_at||r.shipped_at||r.label_created_at;
  if(!from)return r.days==null;
  const start=Date.parse(from.length>10&&!/(Z|[+-]\d\d:?\d\d)$/i.test(from)?from+"Z":from);  // no zone means UTC, as on the server
  return wholeNumber(r.days) && !(r.days<Math.floor((at-start-300000)/864e5));
}
// A label for a known value, else the value itself.
const nameOf = (names,key) => Object.hasOwn(names,key)?names[key]:key;
const textOk = optional(v=>typeof v==="string" && !/\p{Surrogate}/u.test(v));
const timeOk = optional(v=>typeof v==="string" && (v==="" || /^\d{4}-\d\d-\d\d/.test(v) && !isNaN(Date.parse(v))));
const listOk = check => optional(v=>Array.isArray(v) && v.every(x=>x!==null && typeof x==="object" && check(x)));
const goodEvents = listOk(e=>textOk(e.description) && timeOk(e.at) && (e.movement==null || typeof e.movement==="boolean")), goodItems = listOk(i=>textOk(i.name) && textOk(i.sku) && (i.qty==null || Number.isFinite(i.qty)));
// #132: what the server could not read in a shipment. Such a value is left out, never shown as text.
const unreadNames={id:"ID (may be listed twice)",order:"order number",void:"void",scans:"scans",dates:"dates"};
const goodUnread = v => Array.isArray(v) && v.every(k=>typeof k==="string" && Object.hasOwn(unreadNames,k));
const isUnread = (r,kind) => (r.unread||[]).includes(kind);
const orderName = r => r.order_number||(isUnread(r,"order")?"Order number not readable":"");
function usableRow(r,at){
  return Number.isSafeInteger(r.id) && typeof r.carrier==="string" && textOk(r.carrier)
    && r.never_scanned===!r.last_movement_at
    && [r.order_number,r.tracking_number,r.carrier_status,r.fulfillment_status,r.case_status,r.notes,r.reason,r.anchor_source,r.tracking_url,r.ssk_id].every(textOk)
    && [r.shipped_at,r.label_created_at,r.last_movement_at,r.last_received_at,r.anchor_at,r.reviewed_at].every(timeOk) && goodEvents(r.events) && goodItems(r.items) && optional(goodUnread)(r.unread)
    && daysFit(r,at) && r.tier===expectedTier(r);
}
// Sorts an answer's rows once. Rows sharing an ID are all left out: the ID could open another client's shipment.
function sortRows(data){
  if(sortRows.data===data&&sortRows.cases===newestCase.changes)return sortRows.result;
  const good=new Map(data.clients.map(c=>[c.id,0])), bad=new Map(good), marked=new Map(good), rows=[], ids=new Map(), at=realTime(data.as_of)?Date.parse(data.as_of):NaN;let strays=0;
  for(const r of data.shipments)ids.set(r?.id,(ids.get(r?.id)||0)+1);
  for(const r of data.shipments){
    const id=r?.client_id, row=good.has(id)&&usableRow(r,at)&&ids.get(r.id)===1?data.mode==="live"?newestCase(r):r:null;
    if(!good.has(id))strays++;
    else if(row){good.set(id,good.get(id)+1);if(row.unread?.length)marked.set(id,marked.get(id)+1);rows.push(row)}
    else bad.set(id,bad.get(id)+1);
  }
  sortRows.data=data;sortRows.cases=newestCase.changes;return sortRows.result={good,bad,marked,rows,strays};
}
function classifyClient(data,id,count,unusable,marked){
  const listed=Array.isArray(data.not_connected)&&data.not_connected.every(words)?data.not_connected.includes(id):null;
  if(data.mode!=="ssk")return unusable||listed===null||listed&&count?{state:"unclear",reason:UNCLEAR}:listed?{state:"unread",reason:"no shipment source yet",nokey:true}:{state:"full"};
  const unclear={state:"unclear",reason:UNCLEAR};
  const entries=(Array.isArray(data.sources)?data.sources:[]).filter(s=>s?.client_id===id);
  if(listed===null || unusable || entries.length>1)return unclear;
  if(!entries.length)return listed&&!count?{state:"unread",reason:"no key",nokey:true}:unclear;
  const s=entries[0], claims=["shipments","truncated","skipped_statuses","fetched_at"].some(k=>s[k]!==undefined);
  const failed=s.error_code!==undefined || s.error!==undefined;
  if(s.loading!==undefined && s.loading!==false)return s.loading===true&&!failed&&!claims&&!listed&&!count?{state:"loading"}:unclear;
  if(failed){
    if(claims || count || !words(s.error_code))return unclear;
    const nokey=s.error_code==="not_configured";
    return {state:"unread",reason:nokey?"no key":words(s.error)?s.error:"could not be read",nokey};
  }
  if(listed || !wholeNumber(s.shipments) || s.shipments!==count || typeof s.truncated!=="boolean"
    || !Array.isArray(s.skipped_statuses) || !s.skipped_statuses.every(words) || !realTime(s.fetched_at)
    || !["production","test"].includes(s.environment)
    || !wholeNumber(s.unread?.rows) || !goodUnread(s.unread.kinds) || !s.unread.rows!==!s.unread.kinds.length || marked>s.unread.rows)return unclear;
  const odd=s.unread.rows;
  const missing=[s.truncated?"list cut off":"",s.skipped_statuses.length?s.skipped_statuses.join(", ")+" not read":"",
    odd?`${odd} shipment${odd===1?"":"s"} not fully readable: ${s.unread.kinds.map(k=>unreadNames[k]).join(", ")}`:""].filter(Boolean);
  return {state:missing.length?"partial":"full",reason:missing.join("; "),read:s.fetched_at,source:s,unsure:odd>0};
}
// The chosen view: its clients, its usable rows, and one state for every count in it.
function coverage(client=state.client){
  const data=state.data, {good,bad,marked,rows,strays}=sortRows(data);
  const all=client==="all", clients=data.clients.filter(c=>all||c.id===client).map(c=>{
    const n=good.get(c.id);return {id:c.id,name:c.name,rows:n,...classifyClient(data,c.id,n,bad.get(c.id),marked.get(c.id))};});
  const seen=c=>c.state==="full"||c.state==="partial"||c.state==="unclear"&&c.rows>0;
  // Sample and live mode have no read record per client, so a client without a source does not change the total there.
  const whole=clients.some(c=>c.state==="full") && clients.every(c=>c.state==="full"||all&&data.mode!=="ssk"&&c.state==="unread") && !(all&&strays);
  const kind=!clients.length?"unread":clients.some(c=>c.state==="loading")?"loading":whole?"full":clients.some(seen)?"partial":"unread";
  return {kind,unsure:clients.some(c=>c.unsure),clients,strays:all?strays:0,rows:all?rows:rows.filter(r=>r.client_id===client)};
}
// "+" is a minimum. "?" is neither exact nor a minimum: a shipment may be listed twice, or its scans or void not read (#132).
function amount(n,kind,unsure){return kind==="full"?String(n):kind==="loading"?"…":kind==="partial"&&n?n+(unsure?"?":"+"):"—"}
function coverageText(view){
  if(!view.clients.length)return "This client is no longer on the client list, so nothing is shown.";
  const group=(label,kind,why)=>{
    const byReason=new Map();
    for(const c of view.clients)if(c.state===kind)byReason.set(c.reason,[...(byReason.get(c.reason)||[]),c.name]);
    const parts=[...byReason].map(([reason,names])=>names.join(", ")+(why?` (${reason.replace(/\.$/,"")})`:""));
    return parts.length?` ${label}: ${parts.join(", ")}.`:"";
  };
  const total=view.clients.length;
  return ((total>1?`${view.clients.filter(c=>c.state==="full").length} of ${total} clients fully read.`:"")
    +group("Partly read","partial",true)+group("Loading","loading")+group("Not read","unread",true)+group("Unclear","unclear",true)
    +(view.strays?` ${view.strays} shipment${view.strays===1?"":"s"} came back without a known client and ${view.strays===1?"is":"are"} not shown.`:"")).trim();
}
const exception = r => ["watch","urgent","critical"].includes(r.tier);
function toast(message){$("toast").textContent=message;$("toast").hidden=false;clearTimeout(toast.timer);toast.timer=setTimeout(()=>$("toast").hidden=true,5000)}
function filtered(view=coverage()){
  const q=state.search.toLowerCase();
  return view.rows.filter(r=>(state.carrier==="all" || r.carrier===state.carrier) && (!q || `${r.order_number} ${r.tracking_number} ${clientName(r.client_id)}`.toLowerCase().includes(q)))
  .filter(r=>state.filter==="all" || state.filter==="exceptions" && exception(r) || state.filter==="never" && r.never_scanned && !["delivered","cancelled"].includes(r.tier) || state.filter===r.tier)
  .sort((a,b)=> (a.tier==="delivered" || a.tier==="cancelled")-(b.tier==="delivered" || b.tier==="cancelled") || (b.days??-1)-(a.days??-1) || a.id-b.id);
}
function render(){
  if(!state.data)return;
  const view=coverage(), {rows,kind}=view, count=n=>amount(n,kind,view.unsure), ssk=state.data.mode==="ssk";
  const nokey=view.clients.length>0&&view.clients.every(c=>c.nokey);
  $("count-exceptions").textContent=count(rows.filter(exception).length);
  for(const tier of ["watch","urgent","critical"])$("count-"+tier).textContent=count(rows.filter(r=>r.tier===tier).length);
  $("nav-count").textContent=count(rows.filter(exception).length);
  document.querySelector('[data-filter="data_gap"]').textContent="Missing data ("+count(rows.filter(r=>r.tier==="data_gap").length)+")";
  $("coverage-line").hidden=kind==="full";$("coverage-line").textContent=kind==="full"?"":coverageText(view);
  document.querySelectorAll("[data-tier]").forEach(el=>{el.classList.toggle("selected",state.filter===el.dataset.tier);el.setAttribute("aria-pressed",state.filter===el.dataset.tier)});
  document.querySelectorAll("[data-filter]").forEach(el=>{el.classList.toggle("active",state.filter===el.dataset.filter);el.setAttribute("aria-pressed",state.filter===el.dataset.filter)});
  const found=filtered(view), pages=Math.max(1,Math.ceil(found.length/PAGE_SIZE));
  state.page=Math.min(state.page,pages);
  const start=(state.page-1)*PAGE_SIZE, page=found.slice(start,start+PAGE_SIZE);
  $("queue-total").textContent=count(found.length);
  $("queue-description").textContent=`${state.filter==="all"?"All shipments, oldest open cases first":"Oldest matching shipments first"} · ${state.client==="all"?`All ${state.data.clients.length} clients`:clientName(state.client)+(kind==="unread"&&nokey?" · Not connected: no shipment source yet":"")}`;
  $("shipment-rows").innerHTML=page.length?page.map(r=>`<tr><td><strong>${esc(orderName(r)||"Order not linked")}</strong><small>${esc(clientName(r.client_id))}</small></td><td><span class="tracking">${esc(r.tracking_number)}</span><small>${esc(carrierName(r.carrier))} · ${esc(r.fulfillment_status)}</small>${isUnread(r,"id")?'<small class="finding">May be listed twice</small>':""}</td><td><span class="badge ${esc(r.carrier_status)}">${esc(nameOf(statusNames,r.carrier_status))}</span></td><td>${r.last_movement_at?esc(date(r.last_movement_at)):"<span class=\"muted\">No scan recorded</span>"}<small>${r.last_movement_at?"Last physical scan":r.shipped_at?"Shipped "+esc(date(r.shipped_at)):r.label_created_at?"Label "+esc(date(r.label_created_at)):"Date needed"}</small></td><td>${["delivered","cancelled","data_gap"].includes(r.tier)?"":`<span class="age">${r.days}d</span>`}<span class="badge ${r.tier}">${tierNames[r.tier]}</span></td><td><span class="badge">${esc(Object.hasOwn(caseNames,r.case_status)?caseNames[r.case_status]:"Not started")}</span></td><td><button class="row-open" data-detail="${r.id}" aria-label="View shipment ${esc(r.order_number||r.tracking_number)}">↗</button></td></tr>`).join(""):emptyQueue(view,nokey);
  $("showing").textContent=found.length?`Showing ${start+1}–${Math.min(start+PAGE_SIZE,found.length)} of ${count(found.length)} shipments`:{full:"0 shipments",loading:"Loading…",partial:"None found in what was read",unread:nokey?"Not connected":"Not loaded"}[kind];
  $("page-number").textContent=`${state.page} / ${pages}`;$("previous").disabled=state.page===1;$("next").disabled=state.page===pages;
  // ShipSidekick is never asked for delivered shipments, so no delivered count is shown for it.
  $("monitoring-count").textContent=`${count(rows.filter(r=>r.tier==="monitoring").length)} under 5 days`+(ssk?"":` · ${count(rows.filter(r=>r.tier==="delivered").length)} delivered`);
  updateExport(view);
  document.querySelectorAll(".selected-client-name").forEach(el=>el.textContent=state.client==="all"?"all clients":clientName(state.client));
  if(state.section==="inventory"){renderInventory();renderDaily();renderCompare();renderStock()}
}
function emptyQueue(view,nokey){
  const [title,text]={
    full:["No shipments match this view",view.rows.length?"Try another filter, search, or client store.":state.data.mode==="ssk"?"The server read this queue and found no open shipments.":"Import this client's shipments after live tracking is configured."],
    loading:["Loading shipments from ShipSidekick","The site restarted, so it is reading every store again. Counts appear here as each store finishes; this page checks every few seconds."],
    partial:["None found in what was read","Some shipments were not read or not fully readable, so this is not a zero. "+coverageText(view)],
    unread:[nokey?"Not connected":"Not loaded","No count is shown. "+coverageText(view)]}[view.kind];
  return `<tr><td colspan="7" class="empty-cell"><strong>${title}</strong>${esc(text)}</td></tr>`;
}
function renderInventory(){
  const sources=state.inventorySources||[], loaded=sources.filter(s=>!s.error), selected=state.client==="all"?null:loaded[0];
  const labels=selected?["Products tracked","Units on hand","Need ordering","Out of stock"]:["Workbooks loaded","Products listed","Workbooks in review","Read errors"];
  ["products","remaining","reorder","out"].forEach((key,i)=>$("inventory-label-"+key).textContent=labels[i]);
  const values=selected?[selected.summary.products,selected.summary.on_hand,selected.summary.reorder,selected.summary.out]:[
    `${loaded.length}/${sources.length||state.data?.clients.length||"—"}`,loaded.reduce((n,s)=>n+s.rows.length,0),
    sources.filter(s=>s.report_status==="REVIEW"||s.warnings?.length).length,
    sources.filter(s=>s.error&&s.error_code!=="not_configured").length];
  ["products","remaining","reorder","out"].forEach((key,i)=>$("inventory-"+key).textContent=state.inventorySources?String(values[i]??"—"):"—");
  $("inventory-status").textContent=selected?selected.report_status:"Source values";
  $("inventory-description").textContent=selected?`Dashboard as of ${selected.as_of||"unknown"} · read ${date(selected.fetched_at,true)}`:"Values are read from each client's Dashboard tab; select a client to see its source totals.";
  const rows=loaded.flatMap(source=>source.rows.map(row=>({...row,client:source.id,url:source.source_url,as_of:source.as_of,report_status:source.report_status,fetched_at:source.fetched_at})));
  $("inventory-rows").innerHTML=rows.length?rows.map(r=>`<tr><td><strong>${esc(r.product)}</strong><small>${esc(clientName(r.client))}</small></td>${["starting","shipped","remaining","demand","cover","status"].map(k=>`<td${(r.flags||[]).includes(k)?' class="source-flag" title="Pending, formula-error, or negative value in the source sheet"':""}>${esc(r[k]||"—")}</td>`).join("")}<td class="inventory-source"><span class="badge${r.report_status==="REVIEW"?" watch":""}">${esc(r.report_status)}</span><small>As of ${esc(r.as_of||"unknown")} · read ${esc(date(r.fetched_at,true))}${r.url?` · <a href="${esc(r.url)}" target="_blank" rel="noopener noreferrer">Open sheet ↗</a>`:""}</small></td></tr>`).join(""):'<tr><td colspan="8" class="empty-cell"><strong>No sheet data available</strong>Check the connection status above.</td></tr>';
  const problems=sources.map(s=>({s,text:s.error||[s.report_status==="REVIEW"?"Report marked REVIEW":"",...(s.warnings||[])].filter(Boolean).join(" · ")})).filter(p=>p.text);
  // Three different situations, never shown alike: no Sheet set up, a Sheet that failed to read, and a loaded Sheet whose values disagree.
  const kind=s=>s.error_code==="not_configured"?["unmapped"," — no Sheet connected"]:s.error?["failed"," — could not be read"]:["review"," — loaded, values need review"];
  $("inventory-error").innerHTML=problems.map(({s,text})=>{const [cls,label]=kind(s);return `<div class="source-problem ${cls}" data-kind="${cls}"><strong>${esc(clientName(s.id))}${label}</strong> ${esc(text)}</div>`}).join("");
  $("inventory-error").hidden=!problems.length;
  updateDailyButton();
  $("inventory-sync").textContent=state.inventoryAsOf?`Checked ${date(state.inventoryAsOf,true)} · updates about every minute while this tab is open.`:"Google Sheets access is not connected yet.";
}
function renderCalculated(){
  const clients=state.calculated||[], fmt=n=>n==null?"—":Number(n).toLocaleString();
  const badge={VERIFIED:"delivered",REVIEW:"watch",INCOMPLETE:"data_gap",ESTIMATE:"watch"};
  const thru=t=>t?`through ${esc(t.date)} (${esc(t.moment)})`:"";
  // #111: a withheld balance is a dash with the day it needs and the day the data is proven to, never 0.
  const cover=r=>r.calculated!=null?thru(r.calculated_through):r.required_through?`Needed ${thru(r.required_through)} · proven ${r.proven_through?thru(r.proven_through):"through: unknown"}`:"";
  const startCell=r=>r.basis==="ESTIMATE"&&r.estimate?`${fmt(r.estimate.quantity)}<small class="finding">Estimate, not a count</small><small>${esc(r.estimate.cutoff_day||"")} · ${esc(String(r.estimate.timing||"").replace("_"," "))} · ${esc(r.estimate.source)} · set by ${esc(r.estimate.set_by)}</small>`:r.baseline?`${fmt(r.baseline.quantity)}<small>${esc(r.baseline.date)} · ${esc(r.baseline.timing.replace("_"," "))} · ${esc(r.baseline.approved_by)}</small>`:"—";
  const used=r=>r.calculated!=null;
  const rows=clients.filter(c=>!c.error).flatMap(c=>c.skus.map(r=>({...r,client:c.client_id})));
  const failed=clients.filter(c=>c.error&&!["not_configured","no_rules"].includes(c.error_code));
  const failedRows=failed.map(c=>`<tr><td><strong>${esc(clientName(c.client_id))}</strong><small>All products</small></td>${"<td>—</td>".repeat(4)}<td><strong>—</strong>${cover(c)?`<small>${cover(c)}</small>`:""}</td><td class="inventory-source"><span class="badge data_gap">INCOMPLETE</span><small>${esc(c.error)}</small></td></tr>`).join("");
  $("calculated-rows").innerHTML=rows.length||failed.length?failedRows+rows.map(r=>`<tr><td><strong>${esc(r.sku)} · ${esc(r.label)}</strong><small>${esc(clientName(r.client))}</small></td><td>${startCell(r)}</td><td>${fmt(used(r)?r.usage:null)}</td><td>${fmt(used(r)?r.receipts:null)}</td><td>${fmt(used(r)?r.adjustments:null)}</td><td><strong>${fmt(r.calculated)}</strong>${cover(r)?`<small>${r.basis==="ESTIMATE"?"Estimate-based · ":""}${cover(r)}</small>`:""}</td><td class="inventory-source"><span class="badge ${badge[r.status]||""}">${esc(r.status)}</span>${(r.reasons||[]).concat(r.notes||[]).map(t=>`<small>${esc(t)}</small>`).join("")}</td></tr>`).join(""):(state.calculated===null?'<tr><td colspan="7" class="empty-cell"><strong>Loading…</strong>Calculating.</td></tr>':'<tr><td colspan="7" class="empty-cell"><strong>No calculated inventory</strong>'+esc(state.calculatedError||"No client has rules and a readable export yet.")+'</td></tr>');
  const problems=clients.filter(c=>c.error).map(c=>`<div class="source-problem failed"><strong>${esc(clientName(c.client_id))}</strong> ${esc(c.error)}</div>`)
    .concat(clients.filter(c=>!c.error).flatMap(c=>(c.source_errors||[]).map(t=>`<div class="source-problem failed"><strong>${esc(clientName(c.client_id))} — fix in the Sheet</strong> ${esc(t)}</div>`)));
  $("calculated-error").innerHTML=problems.join("");$("calculated-error").hidden=!problems.length;
  $("calculated-eod").innerHTML=clients.filter(c=>c.latest_eod).map(c=>{const e=c.latest_eod;return `<div class="eod-card"><strong>${esc(clientName(c.client_id))} — latest EOD ${esc(e.date)}</strong><span>${fmt(e.orders)} orders · ${fmt(e.missions)} missions · ${e.held?"units withheld (INCOMPLETE)":`${fmt(e.total_units)} units`}${e.needs_review?" · needs review":""}</span><small>${esc(e.audit)}</small>${(e.findings||[]).slice(0,5).map(f=>`<small class="finding">${esc(f)}</small>`).join("")}</div>`}).join("");
  const counts=rows.concat(failed.map(()=>({status:"INCOMPLETE"}))).reduce((m,r)=>(m[r.status]=(m[r.status]||0)+1,m),{});
  $("calculated-status").textContent=rows.length||failed.length?Object.entries(counts).map(([k,v])=>`${v} ${k.toLowerCase()}`).join(" · "):"Read-only";
  // Where each client's daily usage came from (#100): the Sheet's Daily Sales, or a read-only ShipSidekick read.
  const usageSource=c=>c.sales_source&&c.sales_source.source==="ssk"?`${esc(clientName(c.client_id))}: usage read from ShipSidekick ${esc(c.sales_source.covered_from||"")} to ${esc(c.sales_source.covered_through||"")} · read ${date(c.sales_source.read_at,true)}`:`${esc(clientName(c.client_id))}: usage from the Sheet's Daily Sales tab`;
  $("calculated-sources").innerHTML=clients.filter(c=>!c.error).map(c=>`<small>${usageSource(c)}</small>`).join("");
  // Usage still loading from ShipSidekick: check again shortly instead of leaving the client empty.
  clearTimeout(renderCalculated.soon);
  if(clients.some(c=>c.error_code==="sales_loading"))renderCalculated.soon=setTimeout(()=>loadCalculated(),10000);
}
const incomingFlagNames={missing_boxes:"Missing boxes",receipt_not_recorded:"Receipt not recorded",needs_transfer:"Needs transfer",sku_unverified:"SKU not verified",past_expected:"Past expected date"};
function incomingCard(group){
  const flags=group.flags.map(f=>`<span class="badge watch">${esc(incomingFlagNames[f]||f)}</span>`).join(" ");
  const lines=group.lines.map(l=>`<tr><td><strong>${esc(l.product||"Product not named")}</strong><small>${esc(l.sku||"SKU not set")}</small></td><td>${esc(l.units||"—")}</td><td>${esc(l.boxes_expected||"—")} / ${esc(l.boxes_received||"—")}</td><td>${esc(l.units_received||"—")}</td><td>${esc(l.status||"—")}${l.flags.length?`<small>${l.flags.map(f=>esc(incomingFlagNames[f]||f)).join(" · ")}</small>`:""}</td></tr>`).join("");
  const first=group.lines[0]||{};
  return `<article class="incoming-shipment"><header><div><strong>${esc(group.po)}</strong><span class="tracking">${esc(group.tracking||"No tracking number")}</span></div><div>${flags}</div></header><p class="incoming-where">${esc(first.where||"Location not recorded")}${first.expected_date?` · Expected in Miami: ${esc(first.expected_date)}`:""}</p><div class="table-scroll"><table><thead><tr><th>Product / SKU</th><th>Units expected</th><th>Boxes expected / received</th><th>Units received</th><th>Status</th></tr></thead><tbody>${lines}</tbody></table></div></article>`;
}
function renderIncoming(){
  const source=state.incoming, fmt=n=>Number(n).toLocaleString();
  $("incoming-error").hidden=!state.incomingError&&!source?.error;
  $("incoming-error").textContent=state.incomingError||source?.error||"";
  $("incoming-history-toggle").hidden=true;$("incoming-history").hidden=true;$("incoming-totals").innerHTML="";
  if(state.client==="all"){$("incoming-status").textContent="Read-only";$("incoming-shipments").innerHTML='<p class="empty-cell"><strong>Select one client</strong>Incoming shipments are shown one client at a time.</p>';return}
  if(!source||source.error){$("incoming-status").textContent="Read-only";$("incoming-shipments").innerHTML=source?"":'<p class="empty-cell"><strong>Loading incoming shipments…</strong></p>';return}
  if(!source.available){$("incoming-status").textContent="Not available";$("incoming-shipments").innerHTML='<p class="empty-cell"><strong>No Incoming Stocks tab</strong>This client\'s workbook does not track incoming shipments yet.</p>';return}
  $("incoming-status").textContent=`${source.shipments.length} open`+(source.truncated?" · INCOMPLETE":"");
  if(source.truncated){$("incoming-error").hidden=false;$("incoming-error").textContent="The Incoming Stocks tab is longer than ShipMode reads; later rows are not shown."}
  $("incoming-totals").innerHTML=source.incoming_by_sku.map(t=>`<div><span>${esc(t.sku)} · ${esc(t.product)}</span><strong>${fmt(t.units)}</strong><small>incoming, not in on-hand</small></div>`).join("")+(source.unverified_lines?`<p class="incoming-note">${source.unverified_lines} line(s) have no verified SKU or no whole-number quantity and are not included in these totals.</p>`:"");
  $("incoming-shipments").innerHTML=source.shipments.length?source.shipments.map(incomingCard).join(""):'<p class="empty-cell"><strong>No open incoming shipments</strong>Everything listed in the tab is already included in the latest count.</p>';
  $("incoming-history-toggle").hidden=!source.history.length;
  $("incoming-history-toggle").textContent=state.incomingHistory?"Hide received history":`Show received history (${source.history.length})`;
  $("incoming-history-toggle").setAttribute("aria-expanded",String(state.incomingHistory));
  $("incoming-history").hidden=!state.incomingHistory;
  $("incoming-history").innerHTML=state.incomingHistory?source.history.map(incomingCard).join(""):"";
}
async function loadIncoming(){
  const request=++state.incomingRequest,client=state.client;
  state.incoming=null;state.incomingError=null;
  if(client==="all"){renderIncoming();return}
  renderIncoming();
  try{const result=await api(`/api/incoming?client_id=${encodeURIComponent(client)}`);if(request!==state.incomingRequest)return;state.incoming=result.source}
  catch(error){if(request!==state.incomingRequest)return;state.incomingError=error.message}
  renderIncoming();
}
async function openDailyUpdate(){
  const button=$("daily-update-button"),client=state.client;button.disabled=true;
  try{
    const result=await api(`/api/daily-update?client_id=${encodeURIComponent(client)}`);
    if(client!==state.client)return;  // the client changed while loading: never show another client's text
    $("update-text").value=result.text;
    const notes=[result.draft?"The text starts with an internal DRAFT line: check the Sheet, then remove that line before posting. Balances are labelled as Sheet estimates until they are reconciled with a verified count.":"",result.incoming_error?`Incoming shipments were left out: ${result.incoming_error}`:"",result.held_back?.length?`Not included (fully or partly) because no verified SKU or quantity: ${result.held_back.join(", ")}. Check them in the Incoming panel.`:"",result.incoming_truncated?"The Incoming Stocks tab is longer than ShipMode reads; later shipments may be missing from this text.":""].filter(Boolean);
    $("update-warning").textContent=notes.join(" ");$("update-warning").hidden=!notes.length;
    $("update-read-at").textContent=`Built from the Sheet as read ${result.sheet_read_at?date(result.sheet_read_at,true):"just now"}.`;
    $("update-dialog").showModal();
    loadInventory();  // the panel behind the dialog shows the same snapshot the text was built from
  }catch(error){toast(error.message)}
  finally{updateDailyButton()}
}
// #9: the standard EOD report for one client. Read-only: it is built from the Sheet and checked against
// ShipSidekick; a person copies the text and image into the client's own channel.
async function openEodReport(noShipments=false,fromToggle=false){
  const button=$("eod-button"),client=state.client,ticket=state.eodRequest=(state.eodRequest||0)+1;button.disabled=true;
  try{
    const result=await api("/api/eod-report",{method:"POST",body:JSON.stringify({client_id:client,no_shipments_confirmed:noShipments,as_of:noShipments?state.eodAsOf:undefined})});
    if(client!==state.client||ticket!==state.eodRequest)return;  // never show another client's report
    const r=result.report,ready=result.draft.ready_to_send,holds=[...r.hold_reasons,...(r.ready_to_send&&result.draft.note?[result.draft.note]:[])];
    $("eod-client").textContent=clientName(client);
    // Ready only when the draft is: a verified report with no Slack channel mapped is still held.
    $("eod-status").textContent=ready?"Ready to send":r.status;$("eod-status").className="badge "+(ready?"verified":r.status==="REVIEW"?"watch":"");
    $("eod-hold").innerHTML=ready?"":`<strong>Hold, do not send (${esc(r.status)})</strong><ul>${(holds.length?holds:["Not verified."]).map(t=>`<li>${esc(t)}</li>`).join("")}</ul>`;$("eod-hold").hidden=ready;
    const notes=[...(r.notes||[]),r.ready_to_send?"":result.draft.note||""].filter(Boolean);
    $("eod-note").textContent=notes.join(" ");$("eod-note").hidden=!notes.length;
    state.eodAsOf=r.as_of;  // a confirmation is sent with the date it was made for
    $("eod-no-shipments").checked=Boolean(r.check.no_shipments_confirmed);
    $("eod-image").src=result.image;$("eod-download").href=result.image;$("eod-download").download=result.draft.attach;
    // #81: optional local export for later comparison. Not a sent record; nothing is saved by the app.
    if(state.eodPackageUrl)URL.revokeObjectURL(state.eodPackageUrl);
    state.eodPackageUrl=result.diagnostic_package?URL.createObjectURL(new Blob([JSON.stringify(result.diagnostic_package,null,1)],{type:"application/json"})):null;
    $("eod-package").hidden=!state.eodPackageUrl;if(state.eodPackageUrl){$("eod-package").href=state.eodPackageUrl;$("eod-package").download=`${client}-eod-diagnostic-${r.as_of||"undated"}.json`.replace(/[^A-Za-z0-9._-]+/g,"-");}
    $("eod-text").value=r.text;
    $("eod-read-at").textContent=`Built from the Sheet as read ${result.sheet_read_at?date(result.sheet_read_at,true):"just now"}.`+(result.diagnostic_package_error?` No diagnostic package: ${result.diagnostic_package_error}`:"");
    if(!$("eod-dialog").open)$("eod-dialog").showModal();
  }catch(error){
    // A failed confirmation leaves the earlier, unconfirmed report on screen: the box must say so too.
    // The report on screen is still the one from before the toggle, so the box goes back to match it.
    if(fromToggle&&client===state.client&&ticket===state.eodRequest)$("eod-no-shipments").checked=!noShipments;
    toast(error.message)}
  finally{updateDailyButton()}
}
async function copyEod(){
  const text=$("eod-text").value;
  try{await navigator.clipboard.writeText(text);toast("Report copied. Paste it into the client's channel and attach the image.")}
  catch{$("eod-text").select();toast("Select-all is ready; press Ctrl+C (⌘C) to copy.")}
}
async function copyDailyUpdate(){
  const text=$("update-text").value;
  try{await navigator.clipboard.writeText(text);toast("Update copied. Paste it into the client's channel.")}
  catch{$("update-text").select();toast("Select-all is ready; press Ctrl+C (⌘C) to copy.")}
}
function updateDailyButton(){
  const source=(state.inventorySources||[])[0];
  $("daily-update-button").disabled=state.client==="all"||!source||!!source.error;
  $("eod-button").disabled=$("daily-update-button").disabled;
}
const loadCalculated=makePanelLoader(state,(...a)=>api(...a),"calculated","/api/inventory/calculated",()=>renderCalculated());
function shopifyRows(){return (state.shopify||[]).filter(c=>!c.error).flatMap(c=>c.variants.map(r=>({...r,client:c.client_id})))}
function renderShopify(){
  const clients=state.shopify||[], rows=shopifyRows();
  const badge={mapped:"delivered",component:"in_transit",unmapped:"critical",no_rules:"data_gap"};
  const shown=rows.slice(0,state.shopifyShown);
  $("shopify-rows").innerHTML=rows.length?shown.map(r=>`<tr><td><strong>${esc(r.product)}${r.variant&&r.variant!=="Default Title"?" · "+esc(r.variant):""}</strong><small>${esc(clientName(r.client))} · ${esc(r.product_status.toLowerCase())}</small></td><td>${r.sku?esc(r.sku):'<span class="muted">blank</span>'}</td><td>${r.internal_sku?`<strong>${esc(r.internal_sku)}</strong><small>${esc(r.label)}</small>`:"—"}</td><td class="inventory-source"><span class="badge ${badge[r.status]||""}">${esc(r.status_text)}</span><small>${esc(r.how)}</small></td><td class="inventory-source">${r.flag_text.length?r.flag_text.map(t=>`<small class="finding">${esc(t)}</small>`).join(""):'<small>OK</small>'}</td></tr>`).join(""):(state.shopify===null?'<tr><td colspan="5" class="empty-cell"><strong>Loading…</strong>Reading Shopify.</td></tr>':'<tr><td colspan="5" class="empty-cell"><strong>No Shopify products</strong>'+esc(state.shopifyError||"No connected store returned products.")+'</td></tr>');
  const problems=clients.filter(c=>c.error).map(c=>`<div class="source-problem failed"><strong>${esc(clientName(c.client_id))} — not loaded</strong> ${esc(c.error)}</div>`)
    .concat(clients.filter(c=>!c.error).flatMap(c=>(c.warnings||[]).map(w=>`<div class="source-problem"><strong>${esc(clientName(c.client_id))}</strong> ${esc(w)}</div>`)));
  $("shopify-error").innerHTML=problems.join("");$("shopify-error").hidden=!problems.length;
  const stateText={found:"In Shopify",inactive:"Only on draft/archived products",missing:"Not found in Shopify"};
  $("shopify-rules").innerHTML=clients.filter(c=>!c.error).map(c=>`<div class="eod-card"><strong>${esc(clientName(c.client_id))} — rules ${esc(ruleStatusText(c.rule_status))}</strong><span>${c.summary.mapped} mapped · ${c.summary.unmapped} not mapped · ${c.summary.flagged} with checks · ${c.summary.variants} variants</span>${c.rules.length?c.rules.map(r=>`<small class="${r.state==="found"?"":"finding"}">${esc(r.internal_sku)} ${esc(r.label)}: ${esc(stateText[r.state])}</small>`).join(""):"<small>No rule package for this client yet; nothing can be mapped.</small>"}</div>`).join("");
  const review=clients.filter(c=>!c.error).reduce((n,c)=>n+c.summary.needs_review,0);
  const complete=clients.length&&clients.every(c=>!c.error&&!c.truncated);
  $("shopify-status").textContent=state.shopify===null?"Not loaded":!clients.some(c=>!c.error)?"Not connected":review?`${review} to review`:complete?"All mapped":"Incomplete · not all stores loaded";
  $("shopify-export").disabled=!rows.length&&!clients.some(c=>c.error);
  $("shopify-more").hidden=rows.length<=state.shopifyShown;
  $("shopify-more").textContent=`Show more (${Math.min(state.shopifyShown,rows.length).toLocaleString()} of ${rows.length.toLocaleString()} shown · CSV export has all)`;
}
const loadShopify=makePanelLoader(state,(...a)=>api(...a),"shopify","/api/shopify/sku-check",()=>renderShopify());
function exportShopify(){
  const rows=shopifyRows();if(!rows.length&&!(state.shopify||[]).some(c=>c.error))return;
  const cell=v=>'"'+String(v??"").replace(/^[=+@\-\t\r]/,"'$&").replace(/"/g,'""')+'"';
  const clients=state.shopify||[], done={};
  for(const c of clients)done[c.client_id]=c.error?"NOT LOADED: "+c.error:c.truncated?"INCOMPLETE: catalog cut off; later variants not checked":"complete";
  const data=[["client","catalog","shopify_product","shopify_variant","product_status","shopify_sku","internal_sku","mapping","how","checks"],
    ...clients.filter(c=>c.error).map(c=>[clientName(c.client_id),done[c.client_id],"","","","","","","",""]),
    ...rows.map(r=>[clientName(r.client),done[r.client],r.product,r.variant,r.product_status,r.sku,r.internal_sku,r.status_text,r.how,r.flag_text.join("; ")]),
    ...clients.filter(c=>!c.error).flatMap(c=>c.rules.filter(r=>r.state!=="found").map(r=>[clientName(c.client_id),done[c.client_id],"","","","",r.internal_sku,r.state==="missing"?"RULE SKU NOT IN SHOPIFY":"RULE SKU ONLY ON DRAFT/ARCHIVED",r.label,""]))];
  const url=URL.createObjectURL(new Blob([data.map(row=>row.map(cell).join(",")).join("\r\n")],{type:"text/csv;charset=utf-8"}));
  const a=document.createElement("a");a.href=url;a.download="shipmode-shopify-sku-mapping.csv";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function sskRows(){return (state.ssk||[]).filter(c=>!c.error).flatMap(c=>c.skus.map(r=>({...r,client:c.client_id})))}
function renderSsk(){
  const clients=state.ssk||[], rows=sskRows(), fmt=n=>n==null?"—":Number(n).toLocaleString();
  const diff=n=>n==null?"—":(n>0?"+":"")+Number(n).toLocaleString();
  const badge={MATCH:"delivered",DIFFERENT:"critical",REVIEW:"watch"};
  $("ssk-rows").innerHTML=rows.length?rows.map(r=>`<tr><td><strong>${esc(r.sku)} · ${esc(r.label)}</strong><small>${esc(clientName(r.client))}${r.ssk_skus.length?" · SSK "+esc(r.ssk_skus.join(", ")):""}</small>${r.basis?`<small>${esc(r.basis)}</small>`:""}</td><td>${fmt(r.sheet_remaining)}</td><td><strong>${fmt(r.ssk&&r.ssk.available)}</strong></td><td>${fmt(r.ssk&&r.ssk.committed)}</td><td>${fmt(r.ssk&&r.ssk.incoming)}</td><td>${fmt(r.ssk&&r.ssk.damaged)}</td><td>${diff(r.vs_available)}</td><td>${diff(r.vs_available_committed)}</td><td class="inventory-source"><span class="badge ${badge[r.status]||""}">${esc(r.status)}</span>${r.notes.map(t=>`<small>${esc(t)}</small>`).join("")}</td></tr>`).join(""):(state.ssk===null?'<tr><td colspan="9" class="empty-cell"><strong>Loading…</strong>Reading ShipSidekick.</td></tr>':'<tr><td colspan="9" class="empty-cell"><strong>No ShipSidekick stock</strong>'+esc(state.sskError||"No store with rules returned stock yet.")+'</td></tr>');
  const problems=clients.filter(c=>c.error).map(c=>`<div class="source-problem failed"><strong>${esc(clientName(c.client_id))} — not loaded</strong> ${esc(c.error)}</div>`)
    .concat(clients.filter(c=>!c.error).flatMap(c=>(c.warnings||[]).concat(c.sheet_error?["Sheet: "+c.sheet_error]:[]).map(w=>`<div class="source-problem"><strong>${esc(clientName(c.client_id))}</strong> ${esc(w)}</div>`)));
  $("ssk-error").innerHTML=problems.join("");$("ssk-error").hidden=!problems.length;
  $("ssk-extra").innerHTML=clients.filter(c=>!c.error&&(c.unmatched_ssk.length||c.unmatched_sheet.length||c.components.length||c.blank_skus||c.duplicate_skus.length)).map(c=>`<div class="eod-card"><strong>${esc(clientName(c.client_id))} — needs mapping review</strong>${c.unmatched_ssk.slice(0,50).map(v=>`<small class="finding">ShipSidekick SKU not in rules: ${esc(v.sku||"(blank)")} · ${esc(v.title)} · ${fmt(v.available)} available</small>`).join("")}${c.components.slice(0,50).map(v=>`<small>${esc(v.sku)} · ${esc(v.title)}: ${esc(v.note)}</small>`).join("")}${c.components.length>50?`<small>…and ${(c.components.length-50).toLocaleString()} more not matched to one SKU</small>`:""}${c.unmatched_ssk.length>50?`<small class="finding">…and ${(c.unmatched_ssk.length-50).toLocaleString()} more ShipSidekick SKUs not in rules</small>`:""}${c.unmatched_sheet.map(p=>`<small class="finding">Sheet row not matched to a SKU: ${esc(p)}</small>`).join("")}${c.blank_skus?`<small class="finding">${c.blank_skus} ShipSidekick item(s) with a blank SKU</small>`:""}${c.duplicate_skus.slice(0,50).map(s=>`<small class="finding">SKU used by more than one ShipSidekick product: ${esc(s)}</small>`).join("")}${c.duplicate_skus.length>50?`<small class="finding">…and ${(c.duplicate_skus.length-50).toLocaleString()} more duplicated SKUs</small>`:""}</div>`).join("");
  const counts=rows.reduce((m,r)=>(m[r.status]=(m[r.status]||0)+1,m),{});
  const loaded=clients.filter(c=>!c.error);
  $("ssk-status").textContent=state.ssk===null?"Not loaded":rows.length?Object.entries(counts).map(([k,v])=>`${v} ${k.toLowerCase()}`).join(" · "):loaded.length?"Connected · no rules yet":"Not connected";
  const read=loaded.filter(c=>c.fetched_at).map(c=>`${clientName(c.client_id)} read ${new Date(c.fetched_at).toLocaleTimeString([], {hour:"numeric",minute:"2-digit"})}`);
  if(read.length)$("ssk-status").textContent+=" · "+read.join(", ");
  $("ssk-export").disabled=!rows.length&&!sskReviewRows().length;
}
const loadSsk=makePanelLoader(state,(...a)=>api(...a),"ssk","/api/ssk/inventory",()=>renderSsk());
function sskReviewRows(){return (state.ssk||[]).filter(c=>!c.error).flatMap(c=>[
  ...c.unmatched_ssk.map(v=>[clientName(c.client_id),"",v.title,v.sku,"",v.available??"UNKNOWN",v.committed??"UNKNOWN","","","","","NOT IN RULES","ShipSidekick SKU not in this client's rules"]),
  ...c.components.map(v=>[clientName(c.client_id),"",v.title,v.sku,"",v.available??"UNKNOWN","","","","","","NOT MATCHED",v.note])])}
function exportSsk(){
  const rows=sskRows(), review=sskReviewRows();if(!rows.length&&!review.length)return;
  const cell=v=>'"'+String(v??"").replace(/^[=+@\-\t\r]/,"'$&").replace(/"/g,'""')+'"';
  const q=(r,k)=>r.ssk?r.ssk[k]??"UNKNOWN":"";
  const src={};for(const c of state.ssk||[])src[clientName(c.client_id)]=[c.environment==="test"?"TEST (not production)":"production",c.fetched_at||""];
  const data=[["client","ssk_environment","ssk_read_at","sku","label","shipsidekick_skus","sheet_remaining","ssk_available","ssk_committed","ssk_incoming","ssk_damaged","diff_vs_available","diff_vs_available_committed","status","notes"],...[...rows.map(r=>[clientName(r.client),r.sku,r.label,r.ssk_skus.join(" "),r.sheet_remaining,q(r,"available"),q(r,"committed"),q(r,"incoming"),q(r,"damaged"),r.vs_available,r.vs_available_committed,r.status,r.notes.join("; ")]),...review].map(r=>[r[0],...(src[r[0]]||["",""]),...r.slice(1)])];
  const url=URL.createObjectURL(new Blob([data.map(row=>row.map(cell).join(",")).join("\r\n")],{type:"text/csv;charset=utf-8"}));
  const a=document.createElement("a");a.href=url;a.download="shipmode-shipsidekick-vs-sheet.csv";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function renderDaily(){
  const d=state.daily, r=d&&d.status==="done"?d.result:null, one=state.client!=="all";
  const fmt=n=>n==null?"—":Number(n).toLocaleString(), diff=n=>n==null?"—":n===0?"0":`<strong>${n>0?"+":""}${Number(n).toLocaleString()}</strong>`;
  const mapped=Array.isArray(state.data?.daily_orders)&&state.data.daily_orders.includes(state.client);
  $("daily-check").disabled=!one||!mapped||d?.status==="running";
  $("daily-error").hidden=!(d&&(d.status==="failed"||r?.error));
  $("daily-error").textContent=d?.status==="failed"?d.error:r?.error||"";
  const empty=(title,text)=>`<tr><td colspan="8" class="empty-cell"><strong>${esc(title)}</strong>${esc(text)}</td></tr>`;
  if(!one){$("daily-rows").innerHTML=empty("Choose one client","The comparison runs for one client and one day at a time.");$("daily-extra").innerHTML="";$("daily-export").disabled=true;return}
  if(!mapped){$("daily-rows").innerHTML=empty("Not available for this client","Needs this client's Shopify store mapped in the private deployment settings and approved SKU rules.");$("daily-extra").innerHTML="";$("daily-export").disabled=true;return}
  if(!d){$("daily-rows").innerHTML=empty("Not checked","Choose a day, then Compare.");$("daily-extra").innerHTML="";$("daily-export").disabled=true;return}
  if(d.status==="running"){$("daily-rows").innerHTML=empty("Reading Shopify…",`${Number(d.orders_read||0).toLocaleString()} orders read so far. Shopify paces reads, so a busy day can take a minute or two.`);$("daily-extra").innerHTML="";$("daily-export").disabled=true;return}
  if(!r||r.error){$("daily-rows").innerHTML=empty("No comparison",r?.error||d.error||"");$("daily-extra").innerHTML="";$("daily-export").disabled=true;return}
  const t=r.totals;
  // #123: a column whose items could not be identified says so; a dash still means the data is missing.
  const held=k=>(r.withheld||[]).includes(k)?"withheld":null,num=(x,k)=>held(k)||fmt(x[k]),gap=(x,k)=>held(k)||diff(x[k]);
  $("daily-rows").innerHTML=r.rows.map(x=>`<tr><td><strong>${esc(x.sku)} · ${esc(x.label)}</strong></td><td>${num(x,"shopify_ordered")}</td><td>${num(x,"eod_shipped")}</td><td>${num(x,"sheet_sold")}</td><td>${gap(x,"eod_minus_shopify")}</td><td>${num(x,"timing")}</td><td>${gap(x,"unexplained")}</td><td>${gap(x,"sheet_minus_eod")}</td></tr>`).join("")+`<tr><td><strong>Total</strong><small>${esc(r.date)} · ${r.counts.orders.toLocaleString()} Shopify orders · ${r.counts.eod_orders.toLocaleString()} EOD orders</small></td><td><strong>${num(t,"shopify_ordered")}</strong></td><td><strong>${num(t,"eod_shipped")}</strong></td><td><strong>${num(t,"sheet_sold")}</strong></td><td>${gap(t,"eod_minus_shopify")}</td><td>${num(t,"timing")}</td><td>${gap(t,"unexplained")}</td><td>${gap(t,"sheet_minus_eod")}</td></tr>`;
  const list=g=>`<div class="eod-card"><strong>${esc(g.text)} (${g.count.toLocaleString()})</strong>${g.orders.map(o=>`<small${g.type==="shipped_later"||g.type==="ordered_earlier"?"":' class="finding"'}>${esc(o.order)}${o.detail?" · "+esc(o.detail):""}${Object.keys(o.units).length?" · "+Object.entries(o.units).filter(([,v])=>v).map(([k,v])=>`${esc(k)} ${v>0&&g.type==="quantity_mismatch"?"+":""}${v}`).join(", "):""}</small>`).join("")}${g.count>g.orders.length?`<small>…and ${(g.count-g.orders.length).toLocaleString()} more (not listed)</small>`:""}</div>`;
  const info=[r.counts.cancelled_orders?`${r.counts.cancelled_orders} cancelled order(s) not counted`:"",r.counts.test_orders?`${r.counts.test_orders} test order(s) not counted`:"",r.counts.digital_orders?`${r.counts.digital_orders} digital-only order(s) (no label needed) not counted`:"",r.counts.not_checked?`${r.counts.not_checked} shipped order(s) not checked against Shopify (not looked up, or the search was cut off)`:"",r.rules_status!=="APPROVED"?`SKU rules are ${ruleStatusText(r.rules_status)}`:"",...r.notes].filter(Boolean);
  $("daily-extra").innerHTML=(r.exceptions.length?"":'<div class="eod-card"><strong>No order exceptions</strong><small>Every order matched, apart from any timing below.</small></div>')+r.exceptions.map(list).join("")+r.timing_orders.map(list).join("")+(info.length?`<div class="eod-card"><strong>Notes</strong>${info.map(n=>`<small>${esc(n)}</small>`).join("")}</div>`:"");
  $("daily-export").disabled=false;
}
// #16: a finished ShipSidekick result leaves the page at its deadline. The server says how many seconds are left, and
// they are counted from before the request was sent, so a result can only leave early. One timer waits for the exact
// deadline; the five-second check catches a computer clock that changes. Timers never hold the result itself.
function requestStart(){
  return {wall:Date.now(),steady:performance.now()};
}
function resultLimit(seconds,began){
  return Number.isInteger(seconds)&&seconds>=1&&seconds<=1800?{...began,ms:seconds*1000}:null;
}
function timeLeft(limit){
  if(!limit)return 0;
  const wall=Date.now()-limit.wall,steady=performance.now()-limit.steady;
  return wall<0?0:Math.max(0,limit.ms-Math.max(wall,steady));
}
function stopExpiry(card){
  const timers=stopExpiry.timers||(stopExpiry.timers={});
  if(timers[card]){clearTimeout(timers[card].exact);clearInterval(timers[card].fallback);delete timers[card]}
  return timers;
}
function dropExpired(card){
  if(state[card]?.state!=="done"||timeLeft(state[card].limit)>0)return;
  state[card]={state:"expired"};stopExpiry(card);
}
function watchExpiry(card,draw){
  const timers=stopExpiry(card),ticket=state.panelRequests[card];
  if(state[card]?.state!=="done")return;
  const due=()=>{if(state.panelRequests[card]===ticket)checkExpiry(card,draw)};
  timers[card]={exact:setTimeout(due,Math.ceil(timeLeft(state[card].limit))),fallback:setInterval(due,5000)};
}
function checkExpiry(card,draw){
  if(state[card]?.state!=="done")return;
  if(timeLeft(state[card].limit)>0)watchExpiry(card,draw);else draw();  // drawing drops an expired result first
}
function checkResults(){
  checkExpiry("compare",renderCompare);checkExpiry("stock",renderStock);
}
function clearChecks(){
  // After a client change: also when the Inventory section is not the one shown.
  stopExpiry("compare");stopExpiry("stock");renderCompare();renderStock();
}
// #100: one-day ShipSidekick vs. Daily Sales check. Numbers show only for the two statuses that prove them.
function renderCompare(){
  dropExpired("compare");
  const c=state.compare,r=c&&c.state==="done"?c.result:null,one=state.client!=="all",running=c?.state==="running";
  const fmt=n=>n==null?"—":Number(n).toLocaleString();
  const names={EQUAL_ON_THIS_DAY:"Equal on this day",DIFFERENT:"Different",REVIEW:"Needs review",NO_OVERLAP:"Nothing to compare",INCOMPLETE:"Incomplete",UNKNOWN:"Unknown"};
  const proven=!!r&&["EQUAL_ON_THIS_DAY","DIFFERENT"].includes(r.status);
  const empty=(title,text)=>`<tr><td colspan="4" class="empty-cell"><strong>${esc(title)}</strong>${esc(text)}</td></tr>`;
  $("compare-start").disabled=!one||running;
  $("compare-status").textContent=r?names[r.status]||"Unknown":running?"Comparing…":c?.state==="expired"?"Expired":"Not checked";
  $("compare-error").hidden=c?.state!=="failed";$("compare-error").textContent=c?.state==="failed"?c.error:"";
  $("compare-rows").innerHTML=proven?r.units.map(u=>`<tr><td><strong>${esc(u.sku)}</strong></td><td>${fmt(u.sheet)}</td><td>${fmt(u.shipsidekick)}</td><td>${fmt(u.difference)}</td></tr>`).join("")
    :r?empty("No numbers shown",r.reasons.map(x=>`${x.text}${x.count>1?` (${x.count})`:""}`).join(" "))
    :running?empty("Comparing…","ShipSidekick is read slowly on purpose. This can take a few minutes.")
    :c?.state==="expired"?empty("Expired","This result has expired. Press Compare day to read again.")
    :one?empty("Not checked","Choose a finished day, then Compare day."):empty("Choose one client","The check runs for one client and one day.");
  const read=t=>t?`${date(t.from,true)} to ${date(t.to,true)}`:"not completed",check=name=>esc(r.checks?.[name]||"UNKNOWN");
  $("compare-extra").innerHTML=r?`<div class="eod-card"><strong>${esc(clientName(r.client_id))} · ${esc(r.date)} · Provisional</strong>${proven?`<span>${fmt(r.rows.sheet)} Daily Sales rows · ${fmt(r.rows.shipsidekick)} ShipSidekick shipments</span><small>Only in Daily Sales: ${fmt(r.rows.only_in_sheet)} · only in ShipSidekick: ${fmt(r.rows.only_in_shipsidekick)} · same shipment, other items: ${fmt(r.rows.different_items)}</small>`:""}<small>This compares two records of what was shipped. It is not a stock check and approves no rule.</small><small>Checks: dates ${check("dates")} · complete list ${check("paging")} · record IDs ${check("identity")} · right store ${check("store")}</small><small>Daily Sales read ${esc(read(r.sheet_read))} · ShipSidekick read ${esc(read(r.shipsidekick_read))} · ${fmt(r.requests)} of 60 requests</small><small>SKU rules: ${esc(ruleStatusText(r.rules_status))} · version ${esc(r.rules_version)}</small></div>`:"";
}
async function runCompare(day,wait=ms=>new Promise(r=>setTimeout(r,ms))){
  const client=state.client,path="/api/inventory/sales-parity",ticket=state.panelRequests.compare=(state.panelRequests.compare||0)+1;
  const current=()=>state.panelRequests.compare===ticket&&state.client===client;
  const show=value=>{if(current()){state.compare=value;renderCompare();watchExpiry("compare",renderCompare)}};
  show({state:"running"});
  try{
    let began=requestStart(),answer=await api(path,{method:"POST",body:JSON.stringify({client_id:client,date:day})});
    for(let i=0;i<450&&answer.state==="running";i++){  // longer than the slowest run the server allows
      await wait(3000);
      if(!current())return;
      began=requestStart();answer=await api(`${path}?client_id=${encodeURIComponent(client)}&date=${encodeURIComponent(day)}`);
    }
    const mine=answer.state==="done"&&[answer,answer.result].every(x=>x&&x.client_id===client&&x.date===day),limit=resultLimit(answer.expires_in,began);
    show(mine&&limit?{state:"done",result:answer.result,limit}:{state:"failed",error:"No result is available for this client and day. Wait ten minutes, then try again."});
  }catch(error){show({state:"failed",error:error.message})}
}
function renderStock(){
  dropExpired("stock");
  // #16: ShipSidekick's own quantities. Each is separate; an unknown one is a dash, never 0.
  const s=state.stock,r=s&&s.state==="done"?s.result:null,one=state.client!=="all",running=s?.state==="running";
  const fields=[["on_hand","on hand"],["available","available"],["committed","committed"],["reserved","reserved"],["damaged","damaged"],["safety_stock","safety stock"],["quality_control","quality control"],["incoming","incoming"]];
  const names={READ:"Read from ShipSidekick",REVIEW:"Needs review",INCOMPLETE:"Incomplete",UNKNOWN:"Unknown"};
  const proven=!!r&&["READ","REVIEW"].includes(r.status)&&Array.isArray(r.skus),fmt=n=>n==null?"—":Number(n).toLocaleString();
  const empty=(title,text)=>`<tr><td colspan="10" class="empty-cell"><strong>${esc(title)}</strong>${esc(text)}</td></tr>`;
  const why=r?r.reasons.map(x=>`${x.text}${x.count>1?` (${x.count})`:""}`):[],text=code=>r.reasons.find(x=>x.code===code)?.text||code;
  $("stock-start").disabled=!one||running;
  $("stock-status").textContent=r?names[r.status]||"Unknown":running?"Reading…":s?.state==="expired"?"Expired":"Not checked";
  $("stock-error").hidden=s?.state!=="failed";$("stock-error").textContent=s?.state==="failed"?s.error:"";
  $("stock-rows").innerHTML=proven?r.skus.map(x=>`<tr><td><strong>${esc(x.sku)}</strong><small>${esc(x.label)}</small></td>${fields.map(([k])=>`<td>${fmt(x.quantities?.[k])}</td>`).join("")}<td>${x.notes.map(n=>`<small class="finding">${esc(text(n))}</small>`).join("")}</td></tr>`).join("")
    :r?empty("No numbers shown",why.join(" "))
    :running?empty("Reading…","ShipSidekick is read slowly on purpose. This can take a few minutes.")
    :s?.state==="expired"?empty("Expired","This result has expired. Press Check stock to read again.")
    :one?empty("Not checked","Press Check stock."):empty("Choose one client","The check runs for one client.");
  const check=name=>esc(r.checks?.[name]||"UNKNOWN");
  $("stock-extra").innerHTML=r?`<div class="eod-card"><strong>${esc(clientName(r.client_id))} · Provisional</strong>${proven?why.map(t=>`<span>${esc(t)}</span>`).join(""):""}<small>This is ShipSidekick's record, not a physical count.</small><small>Checks: right store ${check("store")} · complete lists ${check("complete")} · record IDs ${check("identity")} · product links ${check("links")} · kit labels ${check("kit_labels")}</small><small>Quantities given for every row: ${fields.map(([k,label])=>`${label} ${esc(r.fields?.[k]||"UNKNOWN")}`).join(" · ")}</small><small>${r.read?`${r.checks?.complete==="PASS"?"Read":"Stopped before everything was read: tried"} ${esc(date(r.read.from,true))} to ${esc(date(r.read.to,true))}`:"Nothing was read"} · ${fmt(r.requests)} of 20 requests</small><small>SKU rules: ${esc(ruleStatusText(r.rules_status))} · version ${esc(r.rules_version)}</small></div>`:"";
}
async function runStock(wait=ms=>new Promise(r=>setTimeout(r,ms))){
  const client=state.client,path="/api/inventory/ssk-stock",ticket=state.panelRequests.stock=(state.panelRequests.stock||0)+1;
  const current=()=>state.panelRequests.stock===ticket&&state.client===client;
  const show=value=>{if(current()){state.stock=value;renderStock();watchExpiry("stock",renderStock)}};
  show({state:"running"});
  try{
    let began=requestStart(),answer=await api(path,{method:"POST",body:JSON.stringify({client_id:client})});
    for(let i=0;i<160&&answer.state==="running";i++){  // longer than the slowest run the server allows
      await wait(3000);
      if(!current())return;
      began=requestStart();answer=await api(`${path}?client_id=${encodeURIComponent(client)}`);
    }
    const mine=answer.state==="done"&&[answer,answer.result].every(x=>x&&x.client_id===client),limit=resultLimit(answer.expires_in,began);
    show(mine&&limit?{state:"done",result:answer.result,limit}:{state:"failed",error:"No result is available for this client. Wait ten minutes, then try again."});
  }catch(error){show({state:"failed",error:error.message})}
}
const checkDaily=makeDailyLoader(state,(...a)=>api(...a),()=>renderDaily());
function exportDaily(){
  const r=state.daily?.result;if(!r||r.error)return;
  const cell=v=>'"'+String(v??"").replace(/^[=+@\-\t\r]/,"'$&").replace(/"/g,'""')+'"';
  const data=[["client","date","sku","label","shopify_ordered","eod_shipped","sheet_units_sold","eod_minus_shopify","timing","unexplained","sheet_minus_eod"],
    ...r.rows.map(x=>[clientName(r.client_id),r.date,x.sku,x.label,...["shopify_ordered","eod_shipped","sheet_sold","eod_minus_shopify","timing","unexplained","sheet_minus_eod"].map(k=>(r.withheld||[]).includes(k)?"withheld":x[k])]),
    [],["client","date","type","order","detail","units"],
    ...[...r.exceptions,...r.timing_orders].flatMap(g=>g.orders.map(o=>[clientName(r.client_id),r.date,g.text,o.order,o.detail,Object.entries(o.units).map(([k,v])=>`${k} ${v}`).join("; ")]))];
  const url=URL.createObjectURL(new Blob([data.map(row=>row.map(cell).join(",")).join("\r\n")],{type:"text/csv;charset=utf-8"}));
  const a=document.createElement("a");a.href=url;a.download=`shipmode-shopify-vs-shipped-${r.date}.csv`;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
async function loadEvidence(){
  // #86 slice A: each source separate. Never adds incoming; on-hand stays unknown until reconciled.
  const client=state.client;if(client==="all")return;
  const fmt=n=>n==null?"—":Number(n).toLocaleString(), when=v=>v&&v!=="unknown"?date(v,true):"unknown", cell=v=>v&&v.state==="UNAVAILABLE"?`<span class="muted">Unavailable</span><small>${esc(v.reason)}</small>`:"";
  // The day a balance covers, or the day it needs and the day it is proven to. The newest sales day is neither.
  const day=t=>`${esc(t.date)} (${esc(t.moment)})`, through=(c,newest)=>c.calculated_through?`calculated through ${day(c.calculated_through)}`:c.required_through?`needed through ${day(c.required_through)} · proven through ${c.proven_through?day(c.proven_through):"unknown"}`:`data through ${esc(newest)}`;
  $("evidence-load").disabled=true;$("evidence-rows").innerHTML='<tr><td colspan="8" class="empty-cell">Loading…</td></tr>';
  try{
    const r=await api("/api/inventory/evidence?client_id="+encodeURIComponent(client));
    if(client!==state.client)return;
    const unavailable=Object.entries(r.sources||{}).filter(([,v])=>v!=="loaded").map(([,v])=>v);
    const notes=(r.note?[r.note]:[]).concat(r.mapping?.note?[r.mapping.note]:[]).concat(unavailable);
    $("evidence-notes").innerHTML=notes.map(n=>`<div class="source-problem">${esc(n)}</div>`).join("");$("evidence-notes").hidden=!notes.length;
    $("evidence-rows").innerHTML=r.skus.length?r.skus.map(x=>`<tr><td><strong>${esc(x.sku)}</strong><small>${esc(x.label)}</small>${x.mapping?.provisional?'<small class="finding">Provisional mapping</small>':""}</td>`+
      `<td>${cell(x.sheet)||`${fmt(x.sheet.remaining)}<small>Sheet as of ${esc(x.sheet.as_of)} · read ${esc(when(x.sheet.read_at))}${x.sheet.report_status==="REVIEW"?" · REVIEW":""}</small>`}</td>`+
      `<td>${cell(x.ssk)||`${fmt(x.ssk.available)} available<small>${fmt(x.ssk.committed)} committed · read ${esc(when(x.ssk.read_at))}</small>`}</td>`+
      `<td>${x.last_count?`${fmt(x.last_count.quantity)}<small>Counted ${esc(x.last_count.date)}</small>`:x.estimate?`<span class="muted">Estimate ${fmt(x.estimate.quantity)}</span><small>Estimate, not a count · cutoff ${esc(x.estimate.cutoff_day||"")} · ${esc(x.estimate.source)}</small>`:x.count_known?'<span class="muted">No approved count</span>':`<span class="muted">Count unavailable</span><small>${esc(x.count_note||'Count records could not be read')}</small>`}</td>`+
      `<td>${x.calculated.state==="UNAVAILABLE"?`—<small>Incomplete · ${esc(x.calculated.reason)}${x.calculated.required_through?" · "+through(x.calculated):""}</small>`:`${fmt(x.calculated.value)}<small>Provisional · ${x.calculated.ledger_status==="VERIFIED"?"ledger checks pass, not reconciled":esc(String(x.calculated.ledger_status||"").toLowerCase())} · ${x.calculated.basis==="ESTIMATE"&&x.calculated.calculated_through?`estimate-based, calculated through ${esc(x.calculated.calculated_through.date)} (${esc(x.calculated.calculated_through.moment)})`:through(x.calculated,x.calculated.data_through)} · read ${esc(when(x.calculated.read_at))}</small>`}</td>`+
      `<td>${x.incoming_verified_units==null?'<span class="muted">—</span>':fmt(x.incoming_verified_units)}<small>${esc(x.incoming_note)}${x.incoming_read_at?" Read "+esc(when(x.incoming_read_at))+".":""}</small></td>`+
      `<td><span class="badge watch">Unknown</span><small>${esc(x.physical_on_hand.reason)}</small></td>`+
      `<td>${x.issues.slice(0,6).map(i=>`<small class="finding">${esc(i)}</small>`).join("")}${x.issues.length>6?`<small>…and ${x.issues.length-6} more</small>`:""}</td></tr>`).join(""):'<tr><td colspan="8" class="empty-cell">No SKUs to show for this client.</td></tr>';
  }catch(e){$("evidence-rows").innerHTML="";$("evidence-notes").textContent=e.message;$("evidence-notes").hidden=false}
  finally{$("evidence-load").disabled=state.client==="all"}
}
async function loadInventory(){
  if(!state.data)return;
  const request=++state.inventoryRequest,client=state.client;
  state.inventorySources=null;state.inventoryAsOf=null;renderInventory();
  $("inventory-refresh").disabled=true;
  $("inventory-sync").textContent="Reading Google Sheets…";
  // Independent panels start now, so a slow Sheet never delays ShipSidekick or Shopify.
  loadCalculated();loadShopify();loadSsk();loadIncoming();
  try{
    const result=await api(`/api/inventory?client_id=${encodeURIComponent(client)}`);
    if(request!==state.inventoryRequest)return;
    state.inventorySources=result.sources;state.inventoryAsOf=result.as_of;renderInventory();
  }catch(error){
    if(request!==state.inventoryRequest)return;
    state.inventorySources=[];state.inventoryAsOf=null;renderInventory();
    $("inventory-error").textContent=error.message;$("inventory-error").hidden=false;
  }finally{if(request===state.inventoryRequest)$("inventory-refresh").disabled=false}
}
function section(name){
  state.section=name;
  const title={movement:"No Movement",inventory:"Inventory",invoices:"Invoices"}[name];
  document.querySelectorAll("[data-section]").forEach(el=>{el.classList.toggle("active",el.dataset.section===name);el.setAttribute("aria-current",el.dataset.section===name?"page":"false")});
  for(const key of ["movement","inventory","invoices"])$(key+"-section").hidden=key!==name;
  $("mode-notice").hidden=name!=="movement";
  $("movement-actions").hidden=name!=="movement";$("crumb").textContent=title;
  $("title").innerHTML=esc(title)+'<span class="title-dot"></span>';
  $("eyebrow").textContent=name==="movement"?"SHIPMENT EXCEPTIONS":"CLIENT OPERATIONS";
  $("subtitle").textContent={movement:"Catch stalled shipments before your customers do.",inventory:"Stock visibility, organized by client.",invoices:"Client billing, in one place."}[name];
  render();
  if(name==="inventory"){loadInventory();loadRegistry();loadInbound()}
}
function evidenceText(e){
  // #85 B0: receiving facts the Sheet shows. Never "verified": SHEET_COMPLETE is complete on the Sheet only.
  if(!e)return "";
  const head={NONE:"Receiving facts: none on the Sheet",PARTIAL:"Receiving facts: partial",BOX_SHORT:"Receiving facts: boxes short",SHEET_COMPLETE:"Receiving facts: complete on the Sheet, not verified"}[e.state]||e.state;
  return `<small class="${e.state==="SHEET_COMPLETE"?"":"finding"}">${esc(head)}</small>`+e.missing.slice(0,5).map(m=>`<small>${esc(m)}</small>`).join("")+(e.missing.length>5?`<small>…and ${e.missing.length-5} more row(s) with gaps</small>`:"");
}
async function loadInbound(){
  // #85 A0: a proposal from the current Incoming Stocks reads. Nothing is sent, requested or closed.
  const names={UPCOMING:"Upcoming",REVIEW_DUE:"Review due",PAST_ETA:"Past expected date",BLOCKED:"Blocked",COLLISION_REVIEW:"Possible duplicate"};
  const request=state.client;
  try{
    const q=await api("/api/inbound/queue?client_id="+encodeURIComponent(request));
    if(request!==state.client)return;
    $("inbound-rows").innerHTML=q.items.length?q.items.map(i=>`<tr><td><strong>${esc(i.client_name)}</strong>${i.provisional?"<small>Provisional row</small>":""}</td><td>${esc(i.po||"PO missing")}<small>${esc(i.tracking||"No tracking number")} · Sheet row ${esc(i.rows.join(", "))}</small></td><td>${esc(i.eta||"—")}</td><td>${esc(i.review_on||"—")}${i.dates_note?`<small class="finding">${esc(i.dates_note)}</small>`:""}</td><td><span class="badge${["PAST_ETA","BLOCKED","COLLISION_REVIEW"].includes(i.state)?" watch":""}">${esc(names[i.state]||i.state)}</span>${i.past_eta&&i.state!=="PAST_ETA"?"<small>Past expected date</small>":""}</td><td>${esc(i.owner==="UNSET"?"Owner not set":i.owner==="ERROR"?"Owner setting invalid":i.owner)}<small>${esc(typeof i.escalation==="number"?"Escalation level "+i.escalation:i.escalation||"")}</small></td><td>${i.reasons.concat(i.sheet_claims).map(r=>`<small>${esc(r)}</small>`).join("")}${evidenceText(i.receipt_evidence)}</td></tr>`).join(""):'<tr><td colspan="7" class="empty-cell"><strong>No open incoming rows were read</strong>See the source notes above; a client that could not be read is not "nothing due".</td></tr>';
    const gaps=q.sources.filter(s=>s.state!=="READ").map(s=>`${clientName(s.client_id)}: ${s.state==="SOURCE_GAP"?"not read":"old read"} — ${s.reason}`);
    const read=q.sources.filter(s=>s.source_read_at).map(s=>`${clientName(s.client_id)} read ${date(s.source_read_at,true)}`);
    const policies=Object.entries(q.policies).filter(([,p])=>p.state!=="SET").map(([k,p])=>p.error||`${{holidays:"Holiday calendar",owner:"Owner",escalation:"Escalation",max_age:"Source age limit"}[k]} not set`);
    const counted=q.sources.filter(s=>s.counted_rows_not_listed).map(s=>`${clientName(s.client_id)}: ${s.counted_rows_not_listed} row(s) marked "Included in latest count" on the Sheet are not listed`);
    const notes=gaps.concat(policies).concat(counted).concat(read.length?["Sheet last changed: unknown. "+read.join("; ")]:[]);
    $("inbound-notes").innerHTML=notes.map(n=>`<div class="source-problem">${esc(n)}</div>`).join("");$("inbound-notes").hidden=!notes.length;
    $("inbound-status").textContent=`${q.items.length} item(s) · proposal`;
  }catch(e){$("inbound-rows").innerHTML="";$("inbound-notes").textContent=e.message;$("inbound-notes").hidden=false;$("inbound-status").textContent="Not loaded"}
}
async function loadRegistry(){
  // #88: which sources each client has. Values and IDs are never sent to the page.
  const st={CONFIGURED:"Setting present (not a read check)",NOT_CONFIGURED:"Not set up",ERROR:"Setting error"};
  try{
    const r=await api("/api/registry");
    $("registry-rows").innerHTML=r.clients.map(c=>`<tr><td><strong>${esc(c.name)}</strong></td><td>${esc(ruleStatusText(c.rule_status))}</td>${["sheets","shopify","shipsidekick","slack"].map(k=>`<td><span class="badge${c.sources[k]==="CONFIGURED"?"":" watch"}">${esc(st[c.sources[k]]||c.sources[k])}</span></td>`).join("")}</tr>`).join("");
    const notes=Object.values(r.sources).filter(s=>s.error).map(s=>s.error).concat(r.findings);
    $("registry-notes").innerHTML=notes.map(n=>`<div class="source-problem failed">${esc(n)}</div>`).join("");$("registry-notes").hidden=!notes.length;
  }catch(e){$("registry-notes").textContent=e.message;$("registry-notes").hidden=false}
}
function trackingUrl(row){
  if(state.data.mode==="demo")return null;
  if(row.tracking_url&&/^https:\/\//.test(row.tracking_url))return row.tracking_url;
  const code=encodeURIComponent(row.tracking_number);
  const links={usps:`https://tools.usps.com/go/TrackConfirmAction?tLabels=${code}`,ups:`https://www.ups.com/track?tracknum=${code}`,fedex:`https://www.fedex.com/fedextrack/?trknbr=${code}`};
  return Object.hasOwn(links,row.carrier)?links[row.carrier]:null;
}
function details(id){
  const r=coverage().rows.find(r=>r.id===id);if(!r)return;state.selected=id;
  state.orderRequest++;  // a row number can be another shipment after a refresh: an earlier order answer is not for this window (#132)
  const others=(r.unread||[]).filter(k=>k!=="id"&&k!=="order").map(k=>unreadNames[k]);
  const doubts=[isUnread(r,"id")?"ShipSidekick sent no usable ID for this shipment, so it may be listed twice and Shopify is not searched for it.":"",
    isUnread(r,"order")?"This shipment's order number could not be read, so Shopify is not searched for it.":"",
    others.length?`Not fully readable: ${others.join(", ")}. Check it in ShipSidekick.`:""].filter(Boolean);
  const link=trackingUrl(r), demo=state.data.mode!=="live", draft=demo?null:openDraft(r), ssk=state.data.mode==="ssk";
  $("detail-content").innerHTML=`<div class="detail-title"><h2>${esc(orderName(r)||"Unlinked order")}</h2><span class="badge ${r.tier}">${tierNames[r.tier]}</span></div><div class="detail-client">${esc(clientName(r.client_id))} · ${esc(carrierName(r.carrier))}</div><div class="tracking">${esc(r.tracking_number)}</div><div class="detail-summary"><span class="eyebrow">${r.tier==="delivered"?"CARRIER CONFIRMED":"SHIPMENT EVIDENCE"}</span><strong>${r.tier==="delivered"?"Delivered":r.days==null?"Date needed":r.days+" days without movement"}</strong><p>${esc(r.reason)}</p>${r.anchor_at?`<span class="muted">Clock starts from: ${esc(r.anchor_source)} · ${esc(date(r.anchor_at,true))}</span>`:""}</div><dl class="detail-grid"><div><dt>Order fulfillment</dt><dd>${esc(r.fulfillment_status)}</dd></div><div><dt>Carrier status</dt><dd>${esc(nameOf(statusNames,r.carrier_status))}</dd></div><div><dt>Shipped</dt><dd>${esc(date(r.shipped_at,true))}</dd></div><div><dt>Latest update received</dt><dd>${esc(date(r.last_received_at,true))}</dd></div></dl>${doubts.map(t=>`<div class="setup-note finding">${esc(t)}</div>`).join("")}<div class="setup-note">${ssk?"Read from ShipSidekick (read-only). Saving follow-up notes needs the database and is off.":demo?"Sample shipment — this tracking number is illustrative.":"Latest update received is not a fresh carrier lookup. Missing or delayed feeds require reconciliation."}</div>${link?`<a class="button secondary" href="${esc(link)}" target="_blank" rel="noopener noreferrer">Open carrier tracking ↗</a>`:""}<h3 class="detail-section-title">Carrier event history</h3><ul class="timeline">${[...(r.events||[])].reverse().map(e=>`<li>${esc(e.description)}<small>${esc(date(e.at,true))}${e.movement===true?" · Physical scan":e.movement===false?" · Does not reset movement clock":" · Scan type not reported"}</small></li>`).join("")||"<li>No scan history available. Import the shipping date and connect tracking updates.</li>"}</ul><h3 class="detail-section-title">Follow-up</h3><label class="field-label" for="case-status">Case status</label><select id="case-status" ${demo?"disabled":""}>${Object.entries(caseNames).map(([key,value])=>`<option value="${key}" ${r.case_status===key?"selected":""}>${value}</option>`).join("")}</select><label class="field-label" for="case-notes">Notes</label><textarea id="case-notes" maxlength="4000" ${demo?"disabled":""} placeholder="Carrier case number, last contact, next action…">${esc(r.notes)}</textarea><p class="muted">${ssk?"Follow-up notes are not saved yet in ShipSidekick mode.":demo?"Notes and follow-up are read-only in the sample workspace.":"Follow-up does not clear an aging exception. Carrier evidence determines priority."}</p><div id="case-notice" role="status"></div><div class="dialog-actions"><button id="case-discard" class="button secondary" hidden>Use the saved version</button><button id="save-case" class="button primary" ${demo?"disabled":""}>Save follow-up</button></div>${demo?"":'<div id="case-history"></div>'}`;
  openCase=draft;closePast();
  if(draft){
    fillCase(draft);
    const typed=()=>{
      const now={status:$("case-status").value,notes:lines($("case-notes").value)};if(sameCase(now,draft))return;
      Object.assign(draft,now,{touched:true,edits:draft.edits+1,message:""});showCase(draft);
    };
    $("case-notes").addEventListener("input",typed);$("case-status").addEventListener("change",typed);
    $("save-case").addEventListener("click",saveCase);$("case-discard").addEventListener("click",()=>useSaved(draft));
    $("case-history").addEventListener("click",e=>{
      const hit=name=>e.target.closest(`[data-${name}]`);
      if(hit("past"))loadPast(false);else if(hit("more"))loadPast(true);else if(hit("use"))usePast(Number(hit("use").dataset.use));
    });
  }
  if(ssk&&Array.isArray(state.data.shopify_orders)&&state.data.shopify_orders.includes(r.client_id)&&r.ssk_id&&!isUnread(r,"id")&&!isUnread(r,"order")){
    $("detail-content").insertAdjacentHTML("beforeend",`<h3 class="detail-section-title">Shopify order</h3><div id="order-panel"><p class="muted">Read-only. The shipping address is shown here only and is never saved.</p><button class="button secondary" id="order-load">Show Shopify order and address</button></div>`);
    $("order-load").addEventListener("click",()=>loadOrder(r));
  }
  if(!$("detail-dialog").open)$("detail-dialog").showModal();
  if(draft){syncCase(draft);showCase(draft)}
}
async function loadOrder(r){
  const panel=$("order-panel"),id=r.id,ticket=++state.orderRequest;if(!panel)return;
  panel.innerHTML='<p class="muted">Reading Shopify…</p>';
  try{
    const res=await api(`/api/shopify/order?client_id=${encodeURIComponent(r.client_id)}&shipment=${encodeURIComponent(r.ssk_id)}`);
    // Closing the dialog or opening another shipment invalidates this request (no stale address).
    if(ticket!==state.orderRequest||state.selected!==id||!$("detail-dialog").open)return;
    const o=res.order, a=o&&o.address;
    const flags=res.flag_text.map(t=>`<span class="badge watch">${esc(t)}</span>`).join(" ");
    panel.innerHTML=(flags?`<div class="order-flags">${flags}</div>`:"")+(o?`<dl class="detail-grid"><div><dt>Order</dt><dd>${esc(o.name)} · ${esc(date(o.created_at,true))}</dd></div><div><dt>Payment</dt><dd>${esc(o.financial.toLowerCase().replace(/_/g," "))}</dd></div><div><dt>Fulfillment</dt><dd>${esc(o.fulfillment.toLowerCase().replace(/_/g," "))}</dd></div><div><dt>Cancelled</dt><dd>${o.cancelled_at?esc(date(o.cancelled_at,true)):"No"}</dd></div></dl><h4>Items in Shopify${o.items_truncated?" (list incomplete)":""}</h4><ul class="timeline">${o.items.map(i=>`<li>${esc(i.name||i.sku)} × ${esc(i.qty??"unknown")}<small>${esc(i.sku||"no SKU")}</small></li>`).join("")}</ul><h4>Items in this shipment${r.items_truncated?" (list incomplete)":""}</h4><ul class="timeline">${(r.items||[]).map(i=>`<li>${esc(i.name||i.sku)} × ${esc(i.qty??"unknown")}<small>${esc(i.sku||"no SKU")}</small></li>`).join("")||"<li>Not listed by ShipSidekick</li>"}</ul><h4>Ship to (current, in Shopify)</h4>${a?`<address class="ship-to">${[a.name,a.address1,a.address2,[a.city,a.provinceCode,a.zip].filter(Boolean).join(" "),a.countryCodeV2].filter(Boolean).map(esc).join("<br>")}</address>`:`<p class="muted">${o.address_withheld?"Address hidden: Shopify could only search its last 60 days of orders, so this match is not confirmed. Ask the client to add read_all_orders to the ShipMode app.":o.address_visible?"No shipping address on this order.":"Address not available: Shopify has not approved address access for the ShipMode app."}</p>`}`:"")+'<p class="muted">Flags are for review only; they do not change the shipment\'s age or priority.</p>';
  }catch(error){if(ticket===state.orderRequest&&state.selected===id&&$("order-panel"))$("order-panel").innerHTML=`<p class="error">${esc(error.message)}</p>`}
}
async function api(url,options={}){
  const response=await fetch(url,{...options,headers:{"Content-Type":"application/json","X-CSRF-Token":document.querySelector('meta[name="csrf-token"]').content,...options.headers}});
  let body;try{body=await response.json()}catch{throw Object.assign(new Error("The server returned an unexpected response. Please try again."),{status:response.status})}
  if(!response.ok)throw Object.assign(new Error(body?.error||"Request failed."),{status:response.status,body});return body;
}
// ---- Follow-up notes, live database mode only (#119). What a person types lives in a draft for that exact shipment,
// in this page's memory only: notes can hold customer details, so they never go to browser storage. The server
// numbers each change (case_revision) and refuses a save that was not based on the newest one.
const drafts=new Map(), savedCases=new Map();  // savedCases: the newest saved version read from the server, per shipment
let openCase=null;  // the draft in the open window
const caseKey=r=>JSON.stringify([r.client_id,r.carrier,r.tracking_number,r.id]);
const sameCase=(a,b)=>a.status===b.status&&a.notes===b.notes;
const caseOf=r=>({status:r.case_status??"open",notes:lines(r.notes),revision:r.case_revision??0,at:r.reviewed_at});
// The one form a review time is ever written in: the server's own pattern (app.REVIEW_TIME), then a day that month has.
function reviewTime(v){
  const m=typeof v==="string" && /^(2\d{3})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])T([01]\d|2[0-3]):[0-5]\d:[0-5]\d(\.\d{6})?(Z|\+00:00)$/.exec(v);
  return !!m && +m[3]<=new Date(Date.UTC(m[1],m[2],0)).getUTCDate();
}
// The server's rule for a stored follow-up (app.saved_follow_up); a test runs both on the same list. Only one that was
// never changed under a revision may lack a status, a note or a review time.
function goodCase(r){
  const revision=r.case_revision===undefined?0:r.case_revision, given=v=>v!==undefined||revision===0;
  return goodRevision(revision) && given(r.case_status) && given(r.notes)
    && (r.case_status===undefined||typeof r.case_status==="string"&&Object.hasOwn(caseNames,r.case_status))
    && (r.notes===undefined||typeof r.notes==="string"&&textOk(r.notes)&&!r.notes.includes("\0"))
    && (reviewTime(r.reviewed_at)||revision===0&&r.reviewed_at==null);
}
// The server's own words about this very shipment, or null. Anything else is not an answer to this save.
const readCase=(c,d)=>c&&c.id===d.id&&c.client_id===d.client&&[c.case_status,c.notes,c.case_revision].every(v=>v!==undefined)&&goodCase(c)?caseOf(c):null;
// Untouched: nothing was typed or saved here since this version was shown, so a newer one may take its place.
// Text typed back to where it started is still the person's own choice.
function openDraft(r){
  const key=caseKey(r), old=drafts.get(key);
  if(old?.touched)return old;
  const base=caseOf(r), d={key,id:r.id,client:r.client_id,order:r.order_number||"Unlinked order",status:base.status,notes:base.notes,base,conflict:null,saving:false,touched:false,edits:0,unsure:false,message:""};
  drafts.set(key,d);return d;
}
function fillCase(d){$("case-status").value=d.status;$("case-notes").value=d.notes}
// Remembers a saved version if it is newer. False: it contradicts what was already read under the same number.
function learnCase(key,c){
  const known=savedCases.get(key);
  if(known&&known.revision===c.revision)return sameCase(known,c);
  if(!known||known.revision<c.revision){savedCases.set(key,c);newestCase.changes++}
  return true;
}
// A row that passed every check, with the newest follow-up read so far; null when it contradicts that one,
// or when its own follow-up is damaged.
function newestCase(r){
  if(!goodCase(r))return null;
  const now=caseOf(r), known=savedCases.get(caseKey(r));
  if(!known||known.revision<now.revision)return r;
  if(known.revision===now.revision)return sameCase(known,now)?r:null;
  return {...r,case_status:known.status,notes:known.notes,case_revision:known.revision,reviewed_at:known.at};
}
newestCase.changes=0;
const caseRow=d=>state.data?.mode==="live"?coverage("all").rows.find(r=>caseKey(r)===d.key):undefined;
// Compares a draft with the newest saved version known. Typed text is never replaced; it becomes a conflict instead.
function syncCase(d){
  if(d.saving)return;
  const now=savedCases.get(d.key);
  if(!now||now.revision<=d.base.revision)return;
  if(sameCase(d,now)){Object.assign(d,{base:now,conflict:null,unsure:false,message:"The saved follow-up matches your text."})}
  else if(!d.touched){
    Object.assign(d,{status:now.status,notes:now.notes,base:now,message:"This follow-up was changed after you opened it. The newest version is shown."});
    if(openCase===d)fillCase(d);
  }else d.conflict=now;
}
function useSaved(d){
  if(d.saving)return;
  const now=d.conflict||d.base;
  Object.assign(d,{status:now.status,notes:now.notes,base:now,conflict:null,touched:false,unsure:false,message:""});
  if(openCase===d)fillCase(d);
  syncCase(d);showCase(d);
}
function showCase(d){
  if(openCase!==d||!$("detail-dialog").open)return;
  const c=d.conflict, unsaved=d.unsure||!sameCase(d,d.base), say=text=>`<p class="muted">${esc(text)}</p>`;
  $("case-notice").innerHTML=d.saving?say("Saving… You can keep typing."):(d.message?say(d.message):"")
    +(c?`<div class="setup-note" role="alert"><strong>${d.unsure?"The saved follow-up is not the one you opened. Someone else changed it, or an earlier save of yours did go through.":"Someone else changed this follow-up after you opened it."} Yours is not saved.</strong><p>Saved now: ${esc(nameOf(caseNames,c.status))}${c.at?" · "+esc(date(c.at,true)):""}</p><p class="case-saved">${esc(c.notes)||"(no note)"}</p></div>`:"")
    +(unsaved?say((d.unsure?"":"Not saved yet. ")+"This text is kept only while this page stays open."):"");
  $("save-case").textContent=c?"Replace with my version":"Save follow-up";$("save-case").disabled=d.saving;
  $("case-discard").hidden=d.saving||!unsaved&&!c;
  showPast();
}
// Everything after the wait uses this draft, never whichever shipment is open by then.
async function saveCase(){
  const d=openCase;if(!d||d.saving)return;
  if(!caseRow(d)){d.message="Not saved: this shipment is not on the current live list. Your text is still here.";showCase(d);return}
  const over=d.conflict||d.base, sent={status:d.status,notes:d.notes,revision:over.revision}, edits=d.edits;let saved=null,changed=false;
  d.saving=d.touched=true;d.message="";$("toast").hidden=true;showCase(d);
  try{
    const reply=await api(`/api/shipments/${d.id}`,{method:"PATCH",signal:AbortSignal.timeout(45000),body:JSON.stringify({case_status:sent.status,notes:sent.notes,case_revision:sent.revision})});
    const c=reply?.saved===true?readCase(reply,d):null;
    // The server says whether this request wrote it. A write gives a change the very next number; without one, the
    // number is the one that was sent only if nothing was changed, or a later one.
    const fits=c&&sameCase(c,sent)&&(reply.changed===true?c.revision===sent.revision+1&&!sameCase(sent,over)
      :reply.changed===false&&(c.revision>sent.revision||c.revision===sent.revision&&sameCase(sent,over)));
    if(!fits||!learnCase(d.key,c))throw new Error("Not a confirmation of this save.");
    saved=c;changed=reply.changed;
  }catch(e){
    const newer=e.status===409?readCase(e.body?.conflict,d):null;
    if(newer&&newer.revision>sent.revision&&learnCase(d.key,newer));
    else if(e.status>=400&&e.status<500||e.body?.saved===false)d.message=d.unsure?`This attempt was not saved: ${e.message} An earlier one may have been.`:"Not saved: "+e.message;
    else{d.unsure=true;d.message="Not confirmed. Your text is still here. Press Save again."}
  }
  d.saving=false;
  if(saved)Object.assign(d,{base:saved,conflict:null,unsure:false,touched:d.edits!==edits});
  if(state.data)render();
  syncCase(d);showCase(d);
  if(saved)toast(changed?"Follow-up saved.":saved.revision===sent.revision?"Nothing to change: the saved follow-up already matches.":"The saved follow-up matches your text.");
  else if(openCase!==d)toast(`The follow-up for ${d.order} was not confirmed as saved. Open it to see why.`);
  if(saved&&await load()==="failed"&&!d.saving&&d.base===saved&&sameCase(d,saved)){d.message=(changed?"Saved":"The saved follow-up matches your text")+", but the page could not update.";showCase(d)}
}
// ---- Earlier versions of the open follow-up (#119): read only when asked, held only while that window shows them,
// and never used to decide what a save is based on. "Use this text" copies the words into the box; saving stays a
// person's own act. Each list is its own object, so an answer to an older question finds that its list is gone.
let past=null;
const UNSHOWN="The earlier versions could not be shown. Try again.";
const pastTime=p=>Math.max(Date.now()-p.at.wall,performance.now()-p.at.steady);  // either clock may stop or be set back
const untouched=d=>!!caseRow(d)&&!d.saving&&!d.unsure&&!d.conflict&&sameCase(d,d.base);
// The server's list for this very shipment, or null. Every part must agree with the others, or none of it is shown.
function readPast(a,d,before){
  const list=a?.versions;
  if(!Array.isArray(list)||list.length>50||a.id!==d.id||a.client_id!==d.client||![a.case_revision,a.kept,a.unavailable].every(goodRevision)
    ||a.kept+a.unavailable!==a.case_revision||a.kept<list.length||!reviewTime(a.as_of))return null;
  let below=Math.min(a.case_revision,before??Infinity);const versions=[], given=v=>v===null?undefined:v;  // null: never recorded
  for(const v of list){
    if(!v||[v.case_status,v.notes,v.written_at].includes(undefined)||!goodRevision(v.case_revision)||v.case_revision>=below
      ||!goodCase({case_revision:v.case_revision,case_status:given(v.case_status),notes:given(v.notes),reviewed_at:v.written_at})
      ||!reviewTime(v.replaced_at)||!reviewTime(v.expires_at))return null;
    const [replaced,asOf,expires]=[v.replaced_at,a.as_of,v.expires_at].map(t=>Date.parse(t)), left=expires-asOf;
    if(v.written_at!==null&&Date.parse(v.written_at)>replaced||replaced>asOf||left<=0)return null;  // saved, replaced, read, expired: in that order
    below=v.case_revision;
    versions.push({revision:below,status:v.case_status,notes:v.notes===null?null:lines(v.notes),written:v.written_at,replaced:v.replaced_at,left});
  }
  if(a.next!==null&&(a.next!==below||list.length!==50))return null;
  return {revision:a.case_revision,kept:a.kept,unavailable:a.unavailable,next:a.next,versions};
}
// Null for any failure. How long each version may stay is counted from before the question was sent.
async function askPast(p,before){
  const from=pastTime(p);
  try{
    const a=readPast(await api(`/api/shipments/${p.d.id}/follow-up-history${before===undefined?"":"?before="+before}`,{signal:AbortSignal.timeout(45000)}),p.d,before);
    a?.versions.forEach(v=>{v.until=from+v.left});return a;
  }catch{return null}
}
function closePast(){past=null;clearTimeout(expirePast.timer);showPast()}
function failPast(note){Object.assign(past,{loaded:false,list:[],next:null,note});showPast()}
async function loadPast(more){
  const d=openCase;if(!d||!caseRow(d)||past?.busy||more&&past?.next==null)return;
  if(!more){if(past?.loaded){closePast();return}past={d,at:{wall:Date.now(),steady:performance.now()},list:[],count:0,loaded:false,next:null}}
  const p=past;Object.assign(p,{busy:true,note:"Reading earlier versions…"});showPast();
  const a=await askPast(p,more?p.next:undefined);
  if(past!==p)return;
  p.busy=false;
  if(!a)return failPast(UNSHOWN);
  if(a.revision!==d.base.revision)return failPast("The saved follow-up has changed since this page read it. Refresh the page, then open the earlier versions again.");
  if(more&&a.kept!==p.kept)return failPast("The list of earlier versions has changed. Open it again.");
  const count=p.count+a.versions.length;
  if(a.next===null?count!==a.kept:count>=a.kept)return failPast(UNSHOWN);
  Object.assign(p,{loaded:true,note:"",revision:a.revision,kept:a.kept,unavailable:a.unavailable,next:a.next,count,list:[...p.list,...a.versions]});
  expirePast();showPast();
}
async function usePast(revision){
  const p=past, d=openCase, v=p?.list.find(v=>v.revision===revision);
  if(!v||v.notes===null||p.busy||p.d!==d||!untouched(d))return;
  const edits=d.edits;Object.assign(p,{busy:true,note:"Checking that this version is still kept…"});showPast();
  const a=await askPast(p,revision+1);
  if(past!==p)return;
  p.busy=false;
  // This answer's own expiry counts from now on too, never to a later time, and is applied right before the copy.
  a?.versions.forEach(n=>{const old=p.list.find(o=>o.revision===n.revision);if(old)old.until=Math.min(old.until,n.until)});
  expirePast();
  const now=a?.versions[0];
  if(!a)return failPast(UNSHOWN);
  if(a.revision!==p.revision)return failPast("The saved follow-up has changed since this page read it. Refresh the page, then open the earlier versions again.");
  if(!p.list.includes(v)||now?.revision!==revision||now.status!==v.status||now.notes!==v.notes)return failPast("That version is no longer available. Open the earlier versions again.");
  if(!untouched(d)||d.edits!==edits){p.note="You changed the follow-up meanwhile. Nothing was copied.";showPast();return}
  p.note="";
  Object.assign(d,{notes:v.notes,touched:true,edits:d.edits+1,message:"The text of an earlier version was copied into the note. The case status was not changed."});
  fillCase(d);syncCase(d);showCase(d);
}
// Takes away what has expired, also when the page wakes up, and sets the timer for the next one.
function expirePast(){
  clearTimeout(expirePast.timer);
  const p=past;if(!p?.loaded||!p.list.length)return;
  const time=pastTime(p), list=p.list.filter(v=>v.until>time), gone=p.list.length-list.length;
  if(gone){Object.assign(p,{list,count:p.count-gone,kept:p.kept-gone,unavailable:p.unavailable+gone});showPast()}
  if(list.length)expirePast.timer=setTimeout(expirePast,Math.min(Math.max(1,Math.ceil(Math.min(...list.map(v=>v.until))-time)),2**31-1));
}
function showPast(){
  const cell=$("case-history"), d=openCase;if(!cell)return;
  if(past&&(past.d!==d||!caseRow(d)||past.loaded&&past.revision!==d.base.revision))past=null;
  const p=past, off=d&&untouched(d)&&!p?.busy?"":" disabled", say=text=>`<p class="muted">${esc(text)}</p>`;
  const html=!d?"":`<button type="button" class="button secondary" data-past="1"${caseRow(d)&&!p?.busy?"":" disabled"}>${p?.loaded?"Hide earlier versions":"Earlier versions"}</button>`
    +(p?.note?`<div role="status">${say(p.note)}</div>`:"")
    +(!p?.loaded?"":(p.list.length?`<ul class="timeline case-past">${p.list.map(v=>`<li><strong>${v.status===null?"Status not recorded":esc(nameOf(caseNames,v.status))}</strong><small>${v.written?`Saved ${esc(date(v.written,true))} · `:""}Replaced ${esc(date(v.replaced,true))}</small><p class="case-saved">${v.notes===null?"(note not recorded)":esc(v.notes)||"(no note)"}</p>${v.notes===null?"":`<button type="button" class="button secondary" data-use="${v.revision}"${off}>Use this text</button>`}</li>`).join("")}</ul>`:"")
      +(p.next!==null?`<button type="button" class="button secondary" data-more="1"${p.busy?" disabled":""}>Show older versions</button>`:"")
      +(p.unavailable?say(`${p.unavailable.toLocaleString()} earlier version${p.unavailable===1?" is":"s are"} not available: no longer kept, or never recorded.`):p.kept?"":say("No earlier versions."))
      +(p.list.length&&!untouched(d)?say("To use an earlier text, first save your own or go back to the saved version."):""));
  if(cell.shown===html)return;  // typing must not rebuild the list
  const held=cell.contains?.(document.activeElement);
  cell.shown=html;cell.innerHTML=html;
  if(held)cell.querySelector("button:not(:disabled)")?.focus();
}
// Why the export is off, or "" when it is on. The export itself checks this too, not only the button.
function exportBlocked(view){
  if(!state.data||state.stale)return "Export is off until the page updates again.";
  if(!view.clients.length)return "Export is off: this client is no longer on the client list.";
  return view.kind==="loading"?"Export is off while shipments are still loading.":"";
}
function updateExport(view){
  const why=exportBlocked(view);
  $("export-button").disabled=!!why;$("export-note").textContent=why;$("export-note").hidden=!why;
}
// How old the shipments are. A failed refresh adds its warning and keeps the original read time.
function showReadTime(){
  const data=state.data;let text="";
  if(data?.mode==="ssk"){
    const read=coverage("all").clients.map(c=>c.read).filter(Boolean).sort((a,b)=>Date.parse(a)-Date.parse(b))[0];
    const age=Math.max(0,Math.round((Date.now()-Date.parse(read))/60000));
    text=read?`ShipSidekick read · ${date(read,true)} (${age<1?"just now":age<60?age+" min ago":Math.floor(age/60)+" h "+(age%60)+" min ago"})`:"Nothing read yet";
  }else if(data)text=(data.mode==="demo"?"Sample data · ":"Queue calculated · ")+(realTime(data.as_of)?date(data.as_of,true):"time not reported");
  $("as-of").textContent=state.stale?"Update failed — data may be stale"+(text?" · "+text:""):text;
}
function showSources(){
  const view=coverage("all"), of=kind=>view.clients.filter(c=>c.state===kind), names=list=>list.map(c=>c.name).join(", ");
  const read=view.clients.filter(c=>c.state==="full"||c.state==="partial"), waiting=of("loading");
  const shown=view.clients.filter(c=>read.includes(c)||c.state==="unclear"&&c.rows);
  const failed=view.clients.filter(c=>c.state==="unread"&&!c.nokey||c.state==="unclear"&&!c.rows), nokey=view.clients.filter(c=>c.nokey);
  const each=c=>c.state==="full"?`${c.name} ${c.rows.toLocaleString()}`:`${c.name} ${c.rows?c.rows.toLocaleString()+(c.unsure?"?":"+"):"none found in the part read"} (${c.state==="unclear"?"server answer unclear":c.reason})`;
  const sum=key=>read.reduce((n,c)=>n+(wholeNumber(c.source[key])?c.source[key]:0),0), odd=key=>read.filter(c=>!wholeNumber(c.source[key]));
  const leftOut=sum("left_out"), unknown=sum("order_date_unknown"), start=state.data.queue_start, year=words(start)&&new Date(start+"T12:00:00Z").getUTCFullYear();
  const notes=[leftOut?`${leftOut.toLocaleString()} left out: ordered or shipped before ${year||"the cut-off date"}, so carriers no longer show their tracking.`:"",
    unknown?`${unknown.toLocaleString()} kept with an unconfirmed order date.`:""].filter(Boolean);
  const title=read.some(c=>c.source.environment==="test")?"ShipSidekick TEST environment — not production shipments":"ShipSidekick shipments (read-only)";
  const text=(shown.length?`Not delivered: ${shown.map(each).join(", ")}.`:"No store loaded.")
    +(notes.length?" From the shipments actually read: "+notes.join(" "):"")
    +(odd("left_out").length?` Left-out count not reported for ${names(odd("left_out"))}.`:"")
    +(odd("order_date_unknown").length?` Unconfirmed order dates not reported for ${names(odd("order_date_unknown"))}.`:"")
    +(view.strays?` ${view.strays.toLocaleString()} without a known client, not shown.`:"")
    +(failed.length?" Not loaded: "+failed.map(c=>`${c.name} — ${c.reason.replace(/\.$/,"")}`).join("; ")+".":"")
    +(nokey.length?` Main ShipSidekick key not set up, so no shipments shown: ${names(nokey)}.`:"")
    +(waiting.length?` Still loading from ShipSidekick: ${names(waiting)} (this page updates by itself).`:"");
  // Stores are read in the background; check back shortly until every store has loaded.
  if(waiting.length)load.soon=setTimeout(autoLoad,5000);
  showNotice(title,text,read.length?`Connected · ${read.map(c=>c.name+(c.state==="partial"?" (partly read)":"")).join(", ")}`:waiting.length?"Loading from ShipSidekick…":"Not connected");
}
// The notice, sidebar and setup button are set in every mode, so nothing from an earlier mode or failure can stay.
function showNotice(title,text,side){
  $("mode-notice").querySelector("strong").textContent=title;$("mode-notice").querySelector(":scope > div > span").textContent=text;
  $("side-connection").textContent=side;$("setup-button").hidden=state.data?.mode==="ssk";
}
function showAll(){
  clearTimeout(load.soon);
  if(state.data.mode==="ssk")showSources();
  else if(state.data.mode==="live")showNotice("Live workspace","Check each client’s tracking feed before relying on coverage.","Verify client feeds");
  else showNotice("Sample workspace","Illustrative shipments only. Live carrier tracking is not connected.","Not connected");
  showReadTime();
  render();
}
// Nothing has ever been read, so no number may stay on the page.
function showNothing(){
  for(const id of ["count-exceptions","count-watch","count-urgent","count-critical","nav-count","queue-total","monitoring-count"])$(id).textContent="—";
  document.querySelector('[data-filter="data_gap"]').textContent="Missing data";
  $("showing").textContent="Not loaded";$("coverage-line").hidden=true;
  showNotice("Shipments not loaded","The workspace could not be read, so no count is shown.","Not connected");
  $("shipment-rows").innerHTML='<tr><td colspan="7" class="empty-cell">Unable to load shipments. Refresh to retry.</td></tr>';
}
// Shows a new answer completely or not at all: if any part of drawing it fails, the last good answer is put back.
function accept(answer){
  checkAnswer(answer);
  const before={...state};  // all of it: also the table page
  try{
    state.data=answer;state.stale=false;
    if(!before.data)try{const saved=localStorage.getItem("shipmode-client");if(saved==="all"||answer.clients.some(c=>c.id===saved))state.client=saved}catch{}
    showAll();
  }catch(e){
    Object.assign(state,before);
    if(before.data)showAll();
    throw e;
  }
  if(answer.mode==="live")for(const r of coverage("all").rows)learnCase(caseKey(r),caseOf(r));  // only once it is shown
}
async function load(){
  const ticket=load.waiting=++state.refresh;  // a late answer or failure from an older refresh changes nothing
  try{
    // Every refresh ends, so a stalled one is reported.
    const answer=await api("/api/workspace",{signal:AbortSignal.timeout(45000)});
    if(ticket!==state.refresh)return "replaced";
    const first=!state.data;accept(answer);$("load-error").hidden=true;
    if(first){
      for(const c of state.data.clients){$("client-select").add(new Option(c.name,c.id));$("import-client").add(new Option(c.name,c.id))}
      $("client-select").value=state.client;$("evidence-load").disabled=state.client==="all";
      if(state.section==="inventory")loadInventory();
    }
    if(openCase){syncCase(openCase);showCase(openCase)}
    return "done";
  }catch(e){
    if(ticket!==state.refresh)return "replaced";
    state.stale=true;$("load-error").textContent=e.name==="TimeoutError"?"The server took too long to answer.":e.message;$("load-error").hidden=false;
    if(!state.data)showNothing();
    showReadTime();updateExport(state.data&&coverage());
    return "failed";
  }finally{if(load.waiting===ticket)load.waiting=0}
}
// Both timers (each minute, and the short check while a store is loading) come through here: neither may replace a
// refresh that is still waiting, or its failure would never be shown. Only something the user does may replace it.
function autoLoad(){if(!load.waiting)load()}
// What a CSV record says about its client. alone: the record stands for a client with no shipment row in the file,
// and says COVERAGE ONLY, because a real shipment can also have no tracking number.
function clientData(c,view,alone){
  const mode=state.data.mode, none="; NO MATCHING ROWS IN WHAT WAS READ", empty="; NO ROWS MATCH THIS VIEW", unread="NOT LOADED: "+c.reason;
  const unclear="INCOMPLETE: server answer unclear"+(alone?none:""), label=mode==="demo"?"SAMPLE DATA":"NOT PROVEN: live feeds have no completeness record";
  const says=c.state==="unclear"?(mode==="ssk"?"":label+"; ")+unclear
    :mode!=="ssk"&&!(alone&&c.state==="unread")?label+(alone?mode==="demo"?empty:none:"")
    :mode==="demo"?label+"; "+unread
    :c.state==="full"?`SERVER-REPORTED FULL READ of open shipments at ${c.read}`+(alone?empty:"")
    :c.state==="partial"?`INCOMPLETE: ${c.reason}, read at ${c.read}`+(alone?none:"")
    :unread;
  return (alone?"COVERAGE ONLY; ":"")+says+(view.strays?`; ALL-CLIENTS LIST INCOMPLETE: ${view.strays} without a known client left out`:"");
}
function exportQueue(){
  const view=state.data&&coverage();
  if(exportBlocked(view))return;
  const columns=["client","order_number","tracking_number","carrier","carrier_status","fulfillment_status","shipped_at","last_movement_at","days_without_movement","priority","case_status","client_data"];
  const cell=v=>'"'+String(v??"").replace(/^(\s*[=+@\-＝＋＠－]|[\t\r\n])/,"'$&").replace(/"/g,'""')+'"';
  const rows=filtered(view), has=new Set(rows.map(r=>r.client_id)), byId=Object.fromEntries(view.clients.map(c=>[c.id,c]));
  const data=[columns,...rows.map(r=>[clientName(r.client_id),r.order_number,r.tracking_number,r.carrier,r.carrier_status,r.fulfillment_status,r.shipped_at,r.last_movement_at,r.days,r.tier,r.case_status,clientData(byId[r.client_id],view)]),
    ...view.clients.filter(c=>!has.has(c.id)).map(c=>[c.name,...Array(10).fill(""),clientData(c,view,true)])];
  const url=URL.createObjectURL(new Blob([data.map(row=>row.map(cell).join(",")).join("\r\n")],{type:"text/csv;charset=utf-8"}));
  const a=document.createElement("a");a.href=url;a.download=(state.data.mode==="demo"?"SAMPLE-":"")+"shipmode-no-movement.csv";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
document.querySelectorAll("[data-section]").forEach(el=>el.addEventListener("click",()=>section(el.dataset.section)));
document.querySelectorAll("[data-tier],[data-filter]").forEach(el=>el.addEventListener("click",()=>{state.filter=el.dataset.tier||el.dataset.filter;state.page=1;render()}));
$("client-select").addEventListener("change",e=>{$("evidence-load").disabled=e.target.value==="all";$("evidence-rows").innerHTML='<tr><td colspan="8" class="empty-cell">Select one client, then load.</td></tr>';$("evidence-notes").hidden=true;if($("eod-dialog").open)$("eod-dialog").close();state.client=e.target.value;state.page=1;resetPanels(state,["calculated","shopify","ssk","daily","compare","stock"]);clearChecks();state.shopifyShown=200;renderCalculated();renderShopify();renderSsk();try{localStorage.setItem("shipmode-client",state.client)}catch{}render();if(state.section==="inventory"){loadInventory();loadInbound()}});
$("search").addEventListener("input",e=>{state.search=e.target.value;state.page=1;render()});
$("carrier-filter").addEventListener("change",e=>{state.carrier=e.target.value;state.page=1;render()});
$("previous").addEventListener("click",()=>{state.page--;render()});$("next").addEventListener("click",()=>{state.page++;render()});
$("shipment-rows").addEventListener("click",e=>{const button=e.target.closest("[data-detail]");if(button)details(Number(button.dataset.detail))});
for(const id of ["setup-button","connection-details"])$(id).addEventListener("click",()=>$("setup-dialog").showModal());
document.querySelectorAll(".close-dialog").forEach(el=>el.addEventListener("click",()=>el.closest("dialog").close()));
$("detail-dialog").addEventListener("close",()=>{
  if(!$("detail-dialog").open){
    if(openCase&&!openCase.saving&&!openCase.conflict&&!openCase.unsure&&sameCase(openCase,openCase.base))drafts.delete(openCase.key);
    openCase=null;closePast();
  }
  state.orderRequest++;const panel=$("order-panel");if(panel)panel.innerHTML=""});  // customer address leaves the page
$("export-button").addEventListener("click",exportQueue);
$("inventory-refresh").addEventListener("click",loadInventory);
{// The comparison day is US Eastern, whatever the browser's time zone.
const eastern=d=>new Intl.DateTimeFormat("en-CA",{timeZone:"America/New_York",year:"numeric",month:"2-digit",day:"2-digit"}).format(d);
const today=eastern(new Date()),yesterday=new Date(Date.parse(today+"T12:00:00Z")-864e5).toISOString().slice(0,10);
$("daily-date").value=yesterday;$("daily-date").max=today;$("compare-date").max=yesterday}
$("daily-check").addEventListener("click",()=>{if($("daily-date").value)checkDaily($("daily-date").value)});
$("daily-export").addEventListener("click",exportDaily);
document.addEventListener("visibilitychange",checkResults);addEventListener("focus",checkResults);addEventListener("pageshow",checkResults);
document.addEventListener("visibilitychange",expirePast);addEventListener("pageshow",expirePast);
$("stock-start").addEventListener("click",()=>runStock());
$("compare-start").addEventListener("click",()=>{if($("compare-date").value)runCompare($("compare-date").value)});
$("daily-update-button").addEventListener("click",openDailyUpdate);
$("eod-button").addEventListener("click",()=>openEodReport(false));
$("eod-copy").addEventListener("click",copyEod);
$("eod-no-shipments").addEventListener("change",e=>openEodReport(e.target.checked,true));
$("eod-dialog").addEventListener("close",()=>{state.eodRequest=(state.eodRequest||0)+1;$("eod-text").value="";$("eod-image").removeAttribute("src")});
$("update-copy").addEventListener("click",copyDailyUpdate);
$("incoming-history-toggle").addEventListener("click",()=>{state.incomingHistory=!state.incomingHistory;renderIncoming()});
$("shopify-export").addEventListener("click",exportShopify);
$("shopify-more").addEventListener("click",()=>{state.shopifyShown+=200;renderShopify()});
$("ssk-export").addEventListener("click",exportSsk);
  $("import-button").addEventListener("click",()=>{if(!state.data||state.data.mode!=="live"){$("setup-dialog").showModal();return}if(state.client!=="all")$("import-client").value=state.client;$("import-result").textContent="";$("import-dialog").showModal()});
$("confirm-import").addEventListener("click",async()=>{
  const file=$("import-file").files[0];if(!file){$("import-result").textContent="Choose a CSV file.";return}
  if(file.size>5*1024*1024){$("import-result").textContent="File exceeds 5 MB.";return}
  $("confirm-import").disabled=true;
  try{const result=await api("/api/import",{method:"POST",body:JSON.stringify({client_id:$("import-client").value,csv:await file.text()})});$("import-result").textContent=`${result.inserted} added, ${result.updated} updated.`;await load()}catch(e){$("import-result").textContent=e.message}finally{$("confirm-import").disabled=false}
});
$("evidence-load").addEventListener("click",loadEvidence);
load();setInterval(()=>{if(!document.hidden && !$("detail-dialog").open && !$("import-dialog").open && !$("update-dialog").open && !$("eod-dialog").open){autoLoad();if(state.section==="inventory")loadInventory()}},60000);
