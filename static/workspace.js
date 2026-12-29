"use strict";
// One wording for rule status across panels (Issue #70). APPROVAL_RECORD_MISSING is a REVIEW state.
const ruleStatusText=s=>s==="NONE"?"no rules yet (REVIEW)":s==="APPROVED"?"approved":s==="APPROVAL_RECORD_MISSING"?"marked approved, but the approval record is missing (review)":s==="PROPOSED"?"proposed, not yet approved":String(s||"none").toLowerCase();
const $ = (id) => document.getElementById(id);
const state = {section:"movement", client:"all", filter:"exceptions", search:"", carrier:"all", page:1, data:null, selected:null, inventorySources:null, inventoryAsOf:null, inventoryRequest:0, calculated:null, calculatedError:null, shopify:null, shopifyError:null, ssk:null, sskError:null, panelRequests:{}, shopifyShown:200, incoming:null, incomingError:null, incomingRequest:0, incomingHistory:false, orderRequest:0};
const PAGE_SIZE = 10;
const tierNames = {critical:"Critical",urgent:"Urgent",watch:"Watch",monitoring:"Monitoring",delivered:"Delivered",cancelled:"Cancelled",data_gap:"Missing data"};
const statusNames = {pre_transit:"Label created",in_transit:"In transit",out_for_delivery:"Out for delivery",available_for_pickup:"Ready for pickup",delivered:"Delivered",unknown:"Unknown",failure:"Carrier exception",return_to_sender:"Returning",cancelled:"Cancelled"};
const caseNames = {open:"Not started",investigating:"Investigating",carrier_contacted:"Carrier contacted"};
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const date = (v, full=false) => v ? new Date(v).toLocaleString(undefined, full ? {month:"short",day:"numeric",year:"numeric",hour:"numeric",minute:"2-digit"} : {month:"short",day:"numeric"}) : "Not available";
const carrierName = c => c === "fedex" ? "FedEx" : c.toUpperCase();
const clientName = id => state.data?.clients.find(c=>c.id===id)?.name || id;
// #88: a client with no shipment source shows "Not connected", never a zero count.
const notConnected = id => id!=="all" && (state.data?.not_connected||[]).includes(id);
// Stores still being read from ShipSidekick (after a restart) must never show as 0 shipments.
const stillLoading = id => (state.data?.sources||[]).some(s=>s.loading&&(id==="all"||s.client_id===id));
const exception = r => ["watch","urgent","critical"].includes(r.tier);
function toast(message){$("toast").textContent=message;$("toast").hidden=false;clearTimeout(toast.timer);toast.timer=setTimeout(()=>$("toast").hidden=true,5000)}
function clientRows(){return state.data.shipments.filter(r=>state.client==="all" || r.client_id===state.client)}
function filtered(){
  const q=state.search.toLowerCase();
  return clientRows().filter(r=>(state.carrier==="all" || r.carrier===state.carrier) && (!q || `${r.order_number} ${r.tracking_number} ${clientName(r.client_id)}`.toLowerCase().includes(q)))
  .filter(r=>state.filter==="all" || state.filter==="exceptions" && exception(r) || state.filter==="never" && r.never_scanned && !["delivered","cancelled"].includes(r.tier) || state.filter===r.tier)
  .sort((a,b)=> (a.tier==="delivered" || a.tier==="cancelled")-(b.tier==="delivered" || b.tier==="cancelled") || (b.days??-1)-(a.days??-1) || a.id-b.id);
}
function render(){
  if(!state.data)return;
  const rows=clientRows();
  const off=notConnected(state.client), busy=stillLoading(state.client);
  $("count-exceptions").textContent=off?"—":busy?"…":rows.filter(exception).length;
  for(const tier of ["watch","urgent","critical"])$("count-"+tier).textContent=off?"—":busy?"…":rows.filter(r=>r.tier===tier).length;
  $("nav-count").textContent=busy?"…":rows.filter(exception).length;
  document.querySelector('[data-filter="data_gap"]').textContent="Missing data ("+rows.filter(r=>r.tier==="data_gap").length+")";
  document.querySelectorAll("[data-tier]").forEach(el=>{el.classList.toggle("selected",state.filter===el.dataset.tier);el.setAttribute("aria-pressed",state.filter===el.dataset.tier)});
  document.querySelectorAll("[data-filter]").forEach(el=>{el.classList.toggle("active",state.filter===el.dataset.filter);el.setAttribute("aria-pressed",state.filter===el.dataset.filter)});
  const found=filtered(), pages=Math.max(1,Math.ceil(found.length/PAGE_SIZE));
  state.page=Math.min(state.page,pages);
  const start=(state.page-1)*PAGE_SIZE, page=found.slice(start,start+PAGE_SIZE);
  $("queue-total").textContent=found.length;
  $("queue-description").textContent=`${state.filter==="all"?"All shipments, oldest open cases first":"Oldest matching shipments first"} · ${state.client==="all"?`All ${state.data.clients.length} clients`:clientName(state.client)+(off?" · Not connected: no shipment source yet":"")}`;
  $("shipment-rows").innerHTML=page.length?page.map(r=>`<tr><td><strong>${esc(r.order_number||"Order not linked")}</strong><small>${esc(clientName(r.client_id))}</small></td><td><span class="tracking">${esc(r.tracking_number)}</span><small>${esc(carrierName(r.carrier))} · ${esc(r.fulfillment_status)}</small></td><td><span class="badge ${esc(r.carrier_status)}">${esc(statusNames[r.carrier_status]||r.carrier_status)}</span></td><td>${r.last_movement_at?esc(date(r.last_movement_at)):"<span class=\"muted\">No scan recorded</span>"}<small>${r.last_movement_at?"Last physical scan":r.shipped_at?"Shipped "+esc(date(r.shipped_at)):r.label_created_at?"Label "+esc(date(r.label_created_at)):"Date needed"}</small></td><td>${["delivered","cancelled","data_gap"].includes(r.tier)?"":`<span class="age">${r.days}d</span>`}<span class="badge ${r.tier}">${tierNames[r.tier]}</span></td><td><span class="badge">${esc(caseNames[r.case_status]||"Not started")}</span></td><td><button class="row-open" data-detail="${r.id}" aria-label="View shipment ${esc(r.order_number||r.tracking_number)}">↗</button></td></tr>`).join(""):off?`<tr><td colspan="7" class="empty-cell"><strong>Not connected</strong>${esc(clientName(state.client))} has no shipment source yet, so no count is shown.</td></tr>`:`<tr><td colspan="7" class="empty-cell"><strong>${busy?"Loading shipments from ShipSidekick":"No shipments match this view"}</strong>${busy?"The site restarted, so it is reading every store again. Counts appear here as each store finishes; this page checks every few seconds.":rows.length?"Try another filter, search, or client store.":"Import this client's shipments after live tracking is configured."}</td></tr>`;
  $("showing").textContent=off?"Not connected":busy&&!found.length?"Loading…":found.length?`Showing ${start+1}–${Math.min(start+PAGE_SIZE,found.length)} of ${found.length} shipments`:"0 shipments";
  $("page-number").textContent=`${state.page} / ${pages}`;$("previous").disabled=state.page===1;$("next").disabled=state.page===pages;
  $("monitoring-count").textContent=`${rows.filter(r=>r.tier==="monitoring").length} under 5 days · ${rows.filter(r=>r.tier==="delivered").length} delivered`;
  document.querySelectorAll(".selected-client-name").forEach(el=>el.textContent=state.client==="all"?"all clients":clientName(state.client));
  if(state.section==="inventory"){renderInventory();renderDaily();renderCompare();renderStock()}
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
  $("calculated-eod").innerHTML=clients.filter(c=>c.latest_eod).map(c=>{const e=c.latest_eod;return `<div class="eod-card"><strong>${esc(clientName(c.client_id))} — latest EOD ${esc(e.date)}</strong><span>${fmt(e.orders)} orders · ${fmt(e.missions)} missions · ${fmt(e.total_units)} units${e.needs_review?" · needs review":""}</span><small>${esc(e.audit)}</small>${(e.findings||[]).slice(0,5).map(f=>`<small class="finding">${esc(f)}</small>`).join("")}</div>`}).join("");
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
  const mapped=(state.data?.daily_orders||[]).includes(state.client);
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
  $("daily-rows").innerHTML=r.rows.map(x=>`<tr><td><strong>${esc(x.sku)} · ${esc(x.label)}</strong></td><td>${fmt(x.shopify_ordered)}</td><td>${fmt(x.eod_shipped)}</td><td>${fmt(x.sheet_sold)}</td><td>${diff(x.eod_minus_shopify)}</td><td>${fmt(x.timing)}</td><td>${diff(x.unexplained)}</td><td>${diff(x.sheet_minus_eod)}</td></tr>`).join("")+`<tr><td><strong>Total</strong><small>${esc(r.date)} · ${r.counts.orders.toLocaleString()} Shopify orders · ${r.counts.eod_orders.toLocaleString()} EOD orders</small></td><td><strong>${fmt(t.shopify_ordered)}</strong></td><td><strong>${fmt(t.eod_shipped)}</strong></td><td><strong>${fmt(t.sheet_sold)}</strong></td><td>${diff(t.eod_minus_shopify)}</td><td>${fmt(t.timing)}</td><td>${diff(t.unexplained)}</td><td>${diff(t.sheet_minus_eod)}</td></tr>`;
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
    ...r.rows.map(x=>[clientName(r.client_id),r.date,x.sku,x.label,x.shopify_ordered,x.eod_shipped,x.sheet_sold,x.eod_minus_shopify,x.timing,x.unexplained,x.sheet_minus_eod]),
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
  return {usps:`https://tools.usps.com/go/TrackConfirmAction?tLabels=${code}`,ups:`https://www.ups.com/track?tracknum=${code}`,fedex:`https://www.fedex.com/fedextrack/?trknbr=${code}`}[row.carrier]||null;
}
function details(id){
  const r=state.data.shipments.find(r=>r.id===id);if(!r)return;state.selected=id;
  const link=trackingUrl(r), demo=state.data.mode!=="live", ssk=state.data.mode==="ssk";
  $("detail-content").innerHTML=`<div class="detail-title"><h2>${esc(r.order_number||"Unlinked order")}</h2><span class="badge ${r.tier}">${tierNames[r.tier]}</span></div><div class="detail-client">${esc(clientName(r.client_id))} · ${esc(carrierName(r.carrier))}</div><div class="tracking">${esc(r.tracking_number)}</div><div class="detail-summary"><span class="eyebrow">${r.tier==="delivered"?"CARRIER CONFIRMED":"SHIPMENT EVIDENCE"}</span><strong>${r.tier==="delivered"?"Delivered":r.days===null?"Date needed":r.days+" days without movement"}</strong><p>${esc(r.reason)}</p>${r.anchor_at?`<span class="muted">Clock starts from: ${esc(r.anchor_source)} · ${esc(date(r.anchor_at,true))}</span>`:""}</div><dl class="detail-grid"><div><dt>Order fulfillment</dt><dd>${esc(r.fulfillment_status)}</dd></div><div><dt>Carrier status</dt><dd>${esc(statusNames[r.carrier_status]||r.carrier_status)}</dd></div><div><dt>Shipped</dt><dd>${esc(date(r.shipped_at,true))}</dd></div><div><dt>Latest update received</dt><dd>${esc(date(r.last_received_at,true))}</dd></div></dl><div class="setup-note">${ssk?"Read from ShipSidekick (read-only). Saving follow-up notes needs the database and is off.":demo?"Sample shipment — this tracking number is illustrative.":"Latest update received is not a fresh carrier lookup. Missing or delayed feeds require reconciliation."}</div>${link?`<a class="button secondary" href="${esc(link)}" target="_blank" rel="noopener noreferrer">Open carrier tracking ↗</a>`:""}<h3 class="detail-section-title">Carrier event history</h3><ul class="timeline">${[...(r.events||[])].reverse().map(e=>`<li>${esc(e.description)}<small>${esc(date(e.at,true))}${e.movement?" · Physical scan":" · Does not reset movement clock"}</small></li>`).join("")||"<li>No scan history available. Import the shipping date and connect tracking updates.</li>"}</ul><h3 class="detail-section-title">Follow-up</h3><label class="field-label" for="case-status">Case status</label><select id="case-status" ${demo?"disabled":""}>${Object.entries(caseNames).map(([key,value])=>`<option value="${key}" ${r.case_status===key?"selected":""}>${value}</option>`).join("")}</select><label class="field-label" for="case-notes">Notes</label><textarea id="case-notes" maxlength="4000" ${demo?"disabled":""} placeholder="Carrier case number, last contact, next action…">${esc(r.notes)}</textarea><p class="muted">${ssk?"Follow-up notes are not saved yet in ShipSidekick mode.":demo?"Notes and follow-up are read-only in the sample workspace.":"Follow-up does not clear an aging exception. Carrier evidence determines priority."}</p><div class="dialog-actions"><button id="save-case" class="button primary" ${demo?"disabled":""}>Save follow-up</button></div>`;
  if(!demo)$("save-case").addEventListener("click",saveCase);
  if(ssk&&(state.data.shopify_orders||[]).includes(r.client_id)&&r.ssk_id){
    $("detail-content").insertAdjacentHTML("beforeend",`<h3 class="detail-section-title">Shopify order</h3><div id="order-panel"><p class="muted">Read-only. The shipping address is shown here only and is never saved.</p><button class="button secondary" id="order-load">Show Shopify order and address</button></div>`);
    $("order-load").addEventListener("click",()=>loadOrder(r));
  }
  if(!$("detail-dialog").open)$("detail-dialog").showModal();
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
    panel.innerHTML=(flags?`<div class="order-flags">${flags}</div>`:"")+(o?`<dl class="detail-grid"><div><dt>Order</dt><dd>${esc(o.name)} · ${esc(date(o.created_at,true))}</dd></div><div><dt>Payment</dt><dd>${esc(o.financial.toLowerCase().replace(/_/g," "))}</dd></div><div><dt>Fulfillment</dt><dd>${esc(o.fulfillment.toLowerCase().replace(/_/g," "))}</dd></div><div><dt>Cancelled</dt><dd>${o.cancelled_at?esc(date(o.cancelled_at,true)):"No"}</dd></div></dl><h4>Items in Shopify${o.items_truncated?" (first 30 only)":""}</h4><ul class="timeline">${o.items.map(i=>`<li>${esc(i.name||i.sku)} × ${esc(i.qty)}<small>${esc(i.sku||"no SKU")}</small></li>`).join("")}</ul><h4>Items in this shipment</h4><ul class="timeline">${(r.items||[]).map(i=>`<li>${esc(i.name||i.sku)} × ${esc(i.qty)}<small>${esc(i.sku||"no SKU")}</small></li>`).join("")||"<li>Not listed by ShipSidekick</li>"}</ul><h4>Ship to (current, in Shopify)</h4>${a?`<address class="ship-to">${[a.name,a.address1,a.address2,[a.city,a.provinceCode,a.zip].filter(Boolean).join(" "),a.countryCodeV2].filter(Boolean).map(esc).join("<br>")}</address>`:`<p class="muted">${o.address_withheld?"Address hidden: Shopify could only search its last 60 days of orders, so this match is not confirmed. Ask the client to add read_all_orders to the ShipMode app.":o.address_visible?"No shipping address on this order.":"Address not available: Shopify has not approved address access for the ShipMode app."}</p>`}`:"")+'<p class="muted">Flags are for review only; they do not change the shipment\'s age or priority.</p>';
  }catch(error){if(ticket===state.orderRequest&&state.selected===id&&$("order-panel"))$("order-panel").innerHTML=`<p class="error">${esc(error.message)}</p>`}
}
async function api(url,options={}){
  const response=await fetch(url,{...options,headers:{"Content-Type":"application/json","X-CSRF-Token":document.querySelector('meta[name="csrf-token"]').content,...options.headers}});
  let body;try{body=await response.json()}catch{throw new Error("The server returned an unexpected response. Please try again.")}
  if(!response.ok)throw new Error(body.error||"Request failed.");return body;
}
async function saveCase(){
  $("save-case").disabled=true;
  try{await api(`/api/shipments/${state.selected}`,{method:"PATCH",body:JSON.stringify({case_status:$("case-status").value,notes:$("case-notes").value})});await load();details(state.selected);toast("Follow-up saved.")}catch(e){toast(e.message);$("save-case").disabled=false}
}
async function load(){
  try{
    const first=!state.data;state.data=await api("/api/workspace");$("load-error").hidden=true;
    if(first){
      for(const c of state.data.clients){$("client-select").add(new Option(c.name,c.id));$("import-client").add(new Option(c.name,c.id))}
      const known=new Set(state.data.clients.map(c=>c.id));
      try{const saved=localStorage.getItem("shipmode-client");if(known.has(saved)||saved==="all")state.client=saved}catch{}
      $("client-select").value=state.client;$("evidence-load").disabled=state.client==="all";
    }
    if(state.data.mode==="ssk"){
      const sources=state.data.sources||[], ok=sources.filter(s=>!s.error_code&&!s.loading), waiting=sources.filter(s=>s.loading);
      const bad=sources.filter(s=>s.error_code&&s.error_code!=="not_configured"), nokey=sources.filter(s=>s.error_code==="not_configured");
      const partial=s=>s.truncated?" (INCOMPLETE: some shipments not listed)":s.skipped_statuses&&s.skipped_statuses.length?` (INCOMPLETE: ${s.skipped_statuses.join(", ")} not read)`:"";
      const leftOut=ok.reduce((n,s)=>n+(s.left_out||0),0), unknown=ok.reduce((n,s)=>n+(s.order_date_unknown||0),0);
      const test=ok.some(s=>s.environment==="test");
      $("mode-notice").querySelector("strong").textContent=test?"ShipSidekick TEST environment — not production shipments":"ShipSidekick shipments (read-only)";
      $("mode-notice").querySelector(":scope > div > span").textContent=(ok.length?`Not delivered: ${ok.map(s=>`${clientName(s.client_id)} ${s.shipments.toLocaleString()}${partial(s)}`).join(", ")}.`+(leftOut?` ${leftOut.toLocaleString()} left out: ordered or shipped before ${new Date(state.data.queue_start+"T12:00:00Z").getUTCFullYear()}, so carriers no longer show their tracking.`:"")+(unknown?` ${unknown.toLocaleString()} kept with an unconfirmed order date.`:""):"No store loaded.")+(bad.length?" Not loaded: "+bad.map(s=>`${clientName(s.client_id)} — ${s.error}`).join("; ")+".":"")+(nokey.length?" Main ShipSidekick key not set up, so no shipments shown: "+nokey.map(s=>clientName(s.client_id)).join(", ")+".":"")+(waiting.length?" Still loading from ShipSidekick: "+waiting.map(s=>clientName(s.client_id)).join(", ")+" (this page updates by itself).":"");
      // Stores are read in the background; check back shortly until every store has loaded.
      clearTimeout(load.soon);if(waiting.length)load.soon=setTimeout(load,5000);
      $("side-connection").textContent=ok.length?`Connected · ${ok.map(s=>clientName(s.client_id)).join(", ")}`:waiting.length?"Loading from ShipSidekick…":"Not connected";
      $("setup-button").hidden=true;
    }else if(state.data.mode==="live"){
      $("mode-notice").querySelector("strong").textContent="Live workspace";
      $("mode-notice").querySelector(":scope > div > span").textContent="Check each client’s tracking feed before relying on coverage.";
      $("side-connection").textContent="Verify client feeds";
    }
    const age=Math.max(0,Math.round((Date.now()-Date.parse(state.data.as_of))/60000));
    $("as-of").textContent=(state.data.mode==="demo"?"Sample data · ":state.data.mode==="ssk"?"ShipSidekick read · ":"Queue calculated · ")+date(state.data.as_of,true)+(state.data.mode==="ssk"&&!isNaN(age)?` (${age<1?"just now":age<60?age+" min ago":Math.floor(age/60)+" h "+(age%60)+" min ago"})`:"");
    render();
    if(first&&state.section==="inventory")loadInventory();
  }catch(e){$("load-error").textContent=e.message;$("load-error").hidden=false;$("as-of").textContent="Update failed — data may be stale";if(!state.data)$("shipment-rows").innerHTML='<tr><td colspan="7" class="empty-cell">Unable to load shipments. Refresh to retry.</td></tr>'}
}
function exportQueue(){
  if(!state.data)return;
  const columns=["client","order_number","tracking_number","carrier","carrier_status","fulfillment_status","shipped_at","last_movement_at","days_without_movement","priority","case_status"];
  const cell=v=>'"'+String(v??"").replace(/^[=+@\-\t\r]/,"'$&").replace(/"/g,'""')+'"';
  const data=[columns,...filtered().map(r=>[clientName(r.client_id),r.order_number,r.tracking_number,r.carrier,r.carrier_status,r.fulfillment_status,r.shipped_at,r.last_movement_at,r.days,r.tier,r.case_status])];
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
$("detail-dialog").addEventListener("close",()=>{state.orderRequest++;const panel=$("order-panel");if(panel)panel.innerHTML=""});  // customer address leaves the page
$("export-button").addEventListener("click",exportQueue);
$("inventory-refresh").addEventListener("click",loadInventory);
{// The comparison day is US Eastern, whatever the browser's time zone.
const eastern=d=>new Intl.DateTimeFormat("en-CA",{timeZone:"America/New_York",year:"numeric",month:"2-digit",day:"2-digit"}).format(d);
const today=eastern(new Date()),yesterday=new Date(Date.parse(today+"T12:00:00Z")-864e5).toISOString().slice(0,10);
$("daily-date").value=yesterday;$("daily-date").max=today;$("compare-date").max=yesterday}
$("daily-check").addEventListener("click",()=>{if($("daily-date").value)checkDaily($("daily-date").value)});
$("daily-export").addEventListener("click",exportDaily);
document.addEventListener("visibilitychange",checkResults);addEventListener("focus",checkResults);addEventListener("pageshow",checkResults);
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
load();setInterval(()=>{if(!document.hidden && !$("detail-dialog").open && !$("import-dialog").open && !$("update-dialog").open && !$("eod-dialog").open){load();if(state.section==="inventory")loadInventory()}},60000);
