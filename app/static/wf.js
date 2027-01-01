/* process: upload experience -> live node workflow (popover inspector + backend log) */
const SAMPLE = { "01": ["Happy path", "Exact PO, price and receipt match → straight-through", "approved"], "02": ["Split PO", "Partial billing of a part-billed PO · date “20 Dec 2026”", "approved"], "03": ["Over-billing", "Bills 13 trips, 5 left on the PO", "rejected"], "04": ["Duplicate invoice", "Same invoice re-sent as “INV 0088213”", "rejected"], "05": ["No PO on invoice", "PO inferred from vendor + amount", "review"], "06": ["Scanned image PDF", "No text layer → a person, no guessing", "review"], "07": ["Unlisted line + overage", "Extra line not on the PO, 2.6% over", "review"], "08": ["Blocked vendor", "Vendor is on the blocked list", "rejected"], "09": ["Missing fields", "No invoice number or date", "review"], "10": ["Tax ID mismatch", "GSTIN differs from the vendor master", "review"], "11": ["Foreign currency", "EUR invoice against a USD PO", "review"], "12": ["Stale invoice", "300 days old → confirm still payable", "review"], "13": ["Three-way mismatch", "Bills 30 grinders, only 18 received", "review"], "14": ["Bank details changed", "New bank account + “our details have changed”", "review"], "15": ["Price creep", "Total matches the PO, one unit price +15%", "review"], "16": ["High-value approval", "$18,000 → Finance Manager sign-off", "review"], "17": ["Credit note", "Credit applied to PO-1002", "approved"], "18": ["Statement, not invoice", "Statement of account → non-payable", "rejected"], "19": ["Just under the limit", "New vendor, $9,950, Sunday date → risk hold", "review"], "20": ["Line math error", "10 × $450 billed as $4,950", "review"], "21": ["5-page · clean approval", "12 lines, PO + goods receipt match → straight-through", "approved"], "22": ["5-page · price + short delivery", "Line +6% over PO, 120 billed vs 90 received", "review"], "23": ["5-page · re-billed contract", "6 months billed, 5 already invoiced → reject", "rejected"], "24": ["5-page · bank details changed", "New bank account on a $9,900 freight invoice", "review"], "25": ["Complex · QuickBooks layout", "No SKUs, “Balance Due”, dates as “Dec 26, 2026”", "approved"], "26": ["Complex · SAP layout", "Continued table, carry-forward lines, DD.MM.YYYY dates", "approved"], "27": ["Complex · narrative prose", "Amounts in sentences → read by the LLM fallback", "approved"], "28": ["Complex · unknown vendor", "Supplier not in the vendor master, no PO", "rejected"], "29": ["Complex · services invoice", "Days × rate, zero-rated, no SKUs", "approved"] };
const DESC = {
  intake: "Accepts the file, confirms it opens as a PDF and stores it, recording size, page count and a SHA-256 fingerprint. Password-protected, corrupt or empty files are rejected and the sender is asked to resend.",
  text: "Reads the machine-readable text of every page and classifies the document: tax invoice, credit note, statement or something else. OCR is the fallback for scans — not enabled in this build, so scans go to a person rather than being guessed at.",
  extract: "Finds the vendor, invoice number, dates, payment terms, PO and receipt references, line items, discount, shipping, tax, total, currency, tax ID and bank details — each with a confidence score and the page/line it came from.",
  validate: "Re-does the arithmetic without trusting the invoice: qty × unit price per line, lines sum to the subtotal, tax recomputed from each line's rate, and subtotal − discount + shipping + tax = total.",
  vendor: "Matches the vendor against the vendor master (unknown or blocked vendors are rejected), then verifies tax ID, bank account, IFSC and payee against what is on file, the tax rate against the vendor's registration, the risk tier against policy and the vendor's age.",
  po: "Finds the purchase order — from the explicit reference, or inferred from vendor + amount — and compares the total with the PO's open balance using the policy tolerances.",
  lines: "Financial reconciliation: compares every invoice line with the PO's lines (SKU first, description as fallback). Flags lines not on the PO, unit prices above the agreed price and quantities beyond what is still open.",
  grn: "The three-way match: invoice vs PO vs goods receipt. For each line, quantity billed must not exceed what was received and not yet billed. Whether a shortfall blocks the invoice is a policy setting.",
  dup: "Three tests: the file's SHA-256 fingerprint, the invoice number normalised for prefixes, zeros and punctuation, and a look-alike (same vendor + amount, plus the same date unless the policy is strict).",
  risk: "Adds fraud and error signals into a 0–100 score: changed bank details, tax-ID mismatch, new vendor, amount just under the approval limit, round numbers, weekend dates, inferred PO. The policy sets where escalation and payment hold begin.",
  route: "Applies the approval authority matrix from the policy to the total, assigns GL accounts and cost centre per line, and schedules payment — including early-pay discount capture.",
  decide: "The decision engine: combines every rule result under the active policy version — any reject → reject; any review → a person decides; otherwise approve — and writes the plain-language explanation.",
  post: "Approved: books a balanced journal entry, updates PO balances and schedules the payment. Review: parks it in the exception queue — nothing is posted until a person approves. Rejected: blocked."
};
const ORDER = ["intake", "text", "extract", "validate", "vendor", "po", "lines", "grn", "dup", "risk", "route", "decide", "post"];
const SSL = { ok: "Completed", warn: "Needs a human", fail: "Failed", running: "Running", pending: "Pending", skip: "Skipped" };
const P = { file: null, url: null, popKey: null, paused: false, logN: 0, endDone: false, interacted: false, t0: 0, timer: null, nav: null };
const fastOn = () => localStorage.getItem("fast") === "1";
const phaseOf = k => S.state.phases.find(p => p.stages.includes(k));
const sizeOf = b => b > 1e6 ? (b / 1e6).toFixed(1) + " MB" : Math.max(1, Math.round(b / 1e3)) + " KB";
const pdfObj = (url, extra = "") => `<object data="${url}${extra}" type="application/pdf"><div class="empty"><b>This browser can't show PDFs inline</b><a href="${url}" target="_blank">Open the PDF in a new tab</a></div></object>`;
function rulesList(rules) {
  if (!rules.length) return `<div class="muted" style="font-size:13px">No rules apply to this step.</div>`; const M = { pass: "✓", review: "!", reject: "✕", info: "i", na: "–" };
  return rules.map(r => `<div class="rl"><span class="m ${r.status}">${M[r.status]}</span><div><b>${esc(r.name)}</b><small>${esc(r.evidence)}</small>${r.threshold ? `<small class="th">threshold · ${esc(r.threshold)}</small>` : ""}</div></div>`).join("");
}
async function retryRun(id, policy) { const j = await post(`/api/retry?id=${id}${policy ? "&policy=" + policy : ""}${fastOn() ? "&fast=1" : ""}`); beginRun(j.id); }
function beginRun(id) { P.active = true; followRun(id); P.t0 = Date.now(); Object.assign(P, { popKey: null, paused: false, logN: 0, endDone: false, interacted: false }); clearTimeout(P.nav); if (cur === "process" && $("#pRun")) showRun(); else location.hash = "#/process"; }
async function runSample(name) { const j = await post("/api/run?sample=" + encodeURIComponent(name) + (fastOn() ? "&fast=1" : "")); beginRun(j.id); }

/* ---------- picking + uploading a file ---------- */
function pickFile(f) {
  if (!f) return;
  if (!/\.pdf$/i.test(f.name) && f.type !== "application/pdf") return toast("That file isn't a PDF — please choose the invoice as a PDF.");
  if (!f.size) return toast("That file is empty.");
  if (f.size > 10e6) return toast("That file is larger than 10 MB.");
  if (P.url) URL.revokeObjectURL(P.url); P.file = f; P.url = URL.createObjectURL(f); if ($("#pPick")) drawPick();
}
$("#file").onchange = e => { const f = e.target.files[0]; e.target.value = ""; pickFile(f); };
function removeFile() { if (P.url) URL.revokeObjectURL(P.url); P.file = P.url = null; drawPick(); }
function startUpload() {
  const f = P.file; if (!f) return; $("#goBtn").disabled = true; $("#goBtn").innerHTML = `<span class="spin"></span> Uploading…`; $("#upBar").hidden = false;
  const x = new XMLHttpRequest(); x.open("POST", "/api/run" + (fastOn() ? "?fast=1" : "")); x.setRequestHeader("X-Filename", f.name.replace(/[^\x20-\x7E]/g, "_"));
  x.upload.onprogress = e => { if (e.lengthComputable) $("#upBar i").style.width = (e.loaded / e.total * 100) + "%"; };
  x.onload = () => { let j = {}; try { j = JSON.parse(x.responseText); } catch (e) { } if (x.status !== 200) { toast(j.error || "Upload failed"); drawPick(); return; } if (P.url) URL.revokeObjectURL(P.url); P.file = P.url = null; beginRun(j.id); };
  x.onerror = () => { toast("Upload failed — can't reach the server."); drawPick(); }; x.send(f);
}
function drawPick() {
  const el = $("#pPick"), f = P.file;
  el.innerHTML = f ? `<div class="stage-pick"><div>
      <div class="eyebrow">Step 1 of 2</div><h2 class="h2" style="margin:8px 0 20px">Ready when you are</h2>
      <div class="filecard"><div class="fi">PDF</div><div style="flex:1;min-width:0"><b style="display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(f.name)}</b><span class="dim">${sizeOf(f.size)} · validated as a PDF</span></div><button class="btn sm" onclick="removeFile()" aria-label="Remove file">${ico("x")}Remove</button></div>
      <div class="upbar" id="upBar" hidden><i></i></div>
      <div style="display:flex;gap:14px;align-items:center;margin-top:26px;flex-wrap:wrap"><button class="btn vio" id="goBtn" onclick="startUpload()">${ico("bolt")}Process invoice</button>${pacingToggle()}</div>
      <p class="dim" style="margin-top:18px;max-width:420px;font-size:13.5px">The file is uploaded to the server and read by the real pipeline — you'll watch every stage run, then get the full decision report.</p></div>
      <div><div class="eyebrow" style="margin-bottom:10px">Preview</div><div class="pv">${pdfObj(P.url, "#toolbar=0&navpanes=0")}</div></div></div>`
    : `<div class="pagehead"><div><div class="eyebrow">Process an invoice</div><h1 class="display" style="margin-top:12px;font-size:clamp(38px,4.6vw,56px)">Drop an invoice. <em>Watch it get decided.</em></h1><p class="lede">Upload a vendor invoice as a PDF. The real pipeline reads it, validates it, matches it to a purchase order, scores the risk and decides — every step visible, every rule explained.</p></div></div><div class="drop" id="dz" tabindex="0" role="button" aria-label="Choose an invoice PDF"><div class="ic">${ico("upload")}</div><div class="t">Drop an invoice PDF here</div><p>or click to browse · PDF up to 10 MB · scanned, locked and malformed files are handled too</p></div>
      <div style="display:flex;justify-content:center;margin-top:18px">${pacingToggle()}</div>
      <div class="mt2"><div class="sect"><h2>Or try a sample invoice</h2><span class="sp"></span><div class="pills" id="sf"><button class="on" data-f="">All</button><button data-f="approved">Approve</button><button data-f="review">Review</button><button data-f="rejected">Reject</button></div></div><div class="samples" id="smp"></div></div>`;
  const dz = $("#dz"); if (dz) { dz.onclick = () => $("#file").click(); dz.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("#file").click(); } }; dz.ondragover = () => dz.classList.add("over"); dz.ondragleave = () => dz.classList.remove("over");
    const smp = S.state.samples.map(f => { const n = f.slice(0, 2), m = SAMPLE[n] || [f, "", "review"]; return { f, n, name: m[0], desc: m[1], exp: m[2] }; });
    const draw = fl => { $("#smp").innerHTML = smp.filter(s => !fl || s.exp === fl).map(s => `<button class="sc" data-f="${s.f}"><div class="top"><b>${s.name}</b>${chip(s.exp, { approved: "Approve", review: "Review", rejected: "Reject" }[s.exp])}</div><small>${s.desc}</small><span class="no">sample ${s.n}</span></button>`).join(""); $$(".sc").forEach(c => c.onclick = () => runSample(c.dataset.f)); };
    draw(""); $$("#sf button").forEach(b => b.onclick = () => { $$("#sf button").forEach(x => x.classList.toggle("on", x === b)); draw(b.dataset.f); }); }
  $$(".pace").forEach(b => b.onclick = () => { localStorage.setItem("fast", fastOn() ? "0" : "1"); drawPick(); });
}
const pacingToggle = () => `<button class="tgl pace ${fastOn() ? "" : "on"}" role="switch" aria-checked="${!fastOn()}" title="Demo pacing keeps each stage on screen for a moment so you can follow it"><i></i><span>Demo pacing <span class="dim" style="font-weight:500">${fastOn() ? "— off, full speed" : "— on, each stage stays visible"}</span></span></button>`;

/* ---------- the page ---------- */
PAGES.process = async () => {
  mount(`<div id="pPick"></div><div id="pRun" hidden>
    <div class="wfh"><div class="grow"><div class="eyebrow" id="rEye">Live workflow</div><h1 class="h1" id="rTitle" style="margin-top:8px">Processing…</h1><p class="lede" id="rSub" style="margin-top:8px"></p></div>
      <div class="stats"><div><b id="sEl">0:00</b><small>Elapsed</small></div><div><b id="sDone">0/13</b><small>Stages</small></div><div><b id="sWarn">0</b><small>Issues</small></div></div></div>
    <div class="prog"><i id="pBar" style="width:0"></i></div>
    <div class="canvas" id="cv"><svg class="conn" id="conn"></svg><div class="nodes" id="nodes"></div></div>
    <div class="done-banner" id="doneB" hidden></div>
    <section class="log" aria-label="Execution log"><header><span>Execution log</span><span id="lgN" class="dim">0 events</span><span class="sp"></span><span class="live" id="lgLive">LIVE</span><button id="lgPause">${"Pause scroll"}</button></header><div class="logs" id="logs" tabindex="0"></div></section></div>`);
  buildNodes(); drawPick();
  const hook = j => paintRun(j); S.hooks.push(hook);
  const onRes = () => { layoutNodes(); paintRun(S.live); }; addEventListener("resize", onRes);
  const onDoc = e => { if (P.popKey && !e.target.closest(".pop") && !e.target.closest(".node")) closePop(); }; document.addEventListener("mousedown", onDoc);
  window.closeOverlay = closePop;
  $("#lgPause").onclick = () => { P.paused = !P.paused; P.interacted = true; $("#lgPause").textContent = P.paused ? "Resume scroll" : "Pause scroll"; if (!P.paused) $("#logs").scrollTop = 1e9; };
  if (P.active) { P.t0 = P.t0 || Date.now(); showRun(); }
  return () => { if (!S.live || S.live.status === "done") P.active = false; S.hooks = S.hooks.filter(h => h !== hook); removeEventListener("resize", onRes); document.removeEventListener("mousedown", onDoc); clearInterval(P.timer); clearTimeout(P.nav); window.closeOverlay = null; };
};
function showRun() {
  $("#pPick").hidden = true; $("#pRun").hidden = false; $("#logs").innerHTML = ""; P.logN = 0; P.endDone = false; closePop();
  $("#doneB").hidden = true; window.scrollTo(0, 0); layoutNodes(); paintRun(S.live); clearInterval(P.timer);
  P.timer = setInterval(() => { const s = S.live && S.live.status === "done" ? 0 : Math.floor((Date.now() - P.t0) / 1000); if (s || !(S.live && S.live.status === "done")) $("#sEl").textContent = Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0"); }, 250);
}
function buildNodes() {
  $("#nodes").innerHTML = ORDER.map((k, i) => `<button class="node pending" data-k="${k}" aria-label="${esc(S.state.stages[i].title)} — inspect"><span class="orb">${ico(k)}<span class="bd"></span></span><b>${esc(S.state.stages[i].title)}</b><small></small></button>`).join("");
  $$(".node").forEach(n => n.onclick = e => { e.stopPropagation(); P.interacted = true; P.popKey === n.dataset.k ? closePop() : openPop(n.dataset.k); });
}
function layoutNodes() {
  const g = $("#nodes"); if (!g) return; g.style.gridTemplateColumns = ""; const cols = getComputedStyle(g).gridTemplateColumns.split(" ").length;
  $$(".node").forEach((n, i) => { const row = Math.floor(i / cols), pos = i % cols; n.style.gridRow = row + 1; n.style.gridColumn = row % 2 ? cols - pos : pos + 1; });
  const c = $("#cv").getBoundingClientRect(), cn = $("#conn"); cn.setAttribute("width", c.width); cn.setAttribute("height", c.height); cn.setAttribute("viewBox", `0 0 ${c.width} ${c.height}`);
  const pts = $$(".node .orb").map(o => { const r = o.getBoundingClientRect(); return [r.left - c.left + r.width / 2, r.top - c.top + r.height / 2]; });
  cn.innerHTML = pts.slice(0, -1).map((p, i) => { const q = pts[i + 1], same = Math.abs(p[1] - q[1]) < 4, d = same ? `M${p[0]},${p[1]} L${q[0]},${q[1]}` : `M${p[0]},${p[1]} C${p[0] + (q[0] > p[0] ? 70 : -70) + (Math.abs(p[0] - q[0]) < 4 ? 70 : 0)},${p[1] + 30} ${q[0] + (Math.abs(p[0] - q[0]) < 4 ? 70 : 0)},${q[1] - 30} ${q[0]},${q[1]}`; return `<path data-i="${i}" d="${d}"/>`; }).join("");
}
function paintRun(run) {
  if (!$("#pRun") || $("#pRun").hidden) return;
  const st = run ? run.stages : [], n = st.filter(s => !["pending", "running"].includes(s.status)).length, tot = ORDER.length, rs = st.find(s => s.status === "running"), done = run && run.status === "done";
  $("#sDone").textContent = `${n}/${tot}`; $("#sWarn").textContent = run ? (run.flags || []).filter(f => f.level !== "info").length : 0; $("#pBar").style.width = (done ? 100 : n / tot * 100) + "%";
  $("#rTitle").textContent = run ? shortName(run.filename) : "Starting…"; $("#rEye").textContent = run ? `Run #${run.id} · policy v${(run.policy || {}).version} · ${done ? "finished" : "live workflow"}` : "Live workflow";
  $("#rSub").innerHTML = done ? `Finished in ${fdur(Math.round((run.ended - run.started) * 1000))}.` : rs ? `<span class="spin"></span> &nbsp;${esc(rs.title)} — ${esc(phaseOf(rs.key).sub.toLowerCase())}` : "Starting the workflow…";
  ORDER.forEach(k => { const s = run ? stOf(run, k) : null, a = s ? s.status : "pending", nd = $(`.node[data-k=${k}]`); if (!nd) return;
    nd.className = "node " + a + (P.popKey === k ? " sel" : ""); $("small", nd).textContent = a === "running" ? "running…" : a === "pending" ? "" : a === "skip" ? "skipped" : (s.out || "");
    $(".bd", nd).innerHTML = a === "ok" ? ico("check") : a === "warn" ? ico("warn") : a === "fail" ? ico("x") : ""; });
  $$("#conn path").forEach(p => { const i = +p.dataset.i, a = run && stOf(run, ORDER[i]), b = run && stOf(run, ORDER[i + 1]), ad = a && ["ok", "warn", "fail"].includes(a.status); p.setAttribute("class", b && b.status === "running" ? "run" : ad ? "done" : ""); });
  if (P.popKey) renderPop(false);
  if (run) { const lg = $("#logs"), near = lg.scrollHeight - lg.scrollTop - lg.clientHeight < 70, IC2 = { ok: "✓", warn: "!", err: "✕", info: "·" };
    run.events.slice(P.logN).forEach(e => { const d = document.createElement("div"), st = e.msg.startsWith("▶"); d.className = st ? "st" : e.lvl; d.innerHTML = `<time>${hms(e.ts)}</time><i>${st ? "▸" : IC2[e.lvl] || "·"}</i><span>${esc(st ? e.msg.slice(2) : e.msg)}</span>`; lg.appendChild(d); }); P.logN = run.events.length; $("#lgN").textContent = run.events.length + " events";
    if (!P.paused && (near || P.logN <= 12)) lg.scrollTop = lg.scrollHeight; }
  const lv = $("#lgLive"); lv.className = "live" + (done ? " off" : ""); lv.textContent = done ? "FINISHED" : "LIVE";
  if (done && !P.endDone) finishRun(run);
}
function finishRun(run) {
  P.endDone = true; const d = run.decision, F = run.fields || {};
  const b = $("#doneB"); b.hidden = false; b.innerHTML = `<span class="chip ${d}">${DL[d]}</span><div style="flex:1;min-width:220px"><b>${esc(run.result.summary)}</b><div class="muted" style="font-size:13.5px">${F.total != null ? usd(F.total) + " · " : ""}${esc(F.vendor_matched || F.vendor || "unknown vendor")} · ${(run.result.counts || {}).pass || 0} of ${Object.values(run.result.counts || {}).reduce((a, x) => a + x, 0) - ((run.result.counts || {}).info || 0)} rules passed</div></div><span class="dim" id="navNote" style="font-size:13px">Opening your report…</span><button class="btn" onclick="newInvoice()">Process another</button><a class="btn vio" href="#/invoice/${run.id}">Open iloveinvoice report ${ico("arrow")}</a>`;
  if (!P.interacted) P.nav = setTimeout(() => { if (cur === "process" && !P.interacted) { const pg = $("#page"); pg.style.transition = "opacity .4s,transform .4s"; pg.style.opacity = 0; pg.style.transform = "translateY(-10px)"; setTimeout(() => { go("#/invoice/" + run.id); }, 380); } }, 2600);
  else $("#navNote").textContent = "";
}
function newInvoice() { P.active = false; clearTimeout(P.nav); clearInterval(P.timer); closePop(); $("#pRun").hidden = true; $("#pPick").hidden = false; drawPick(); }
/* ---------- popover inspector ---------- */
function openPop(k) { P.popKey = k; renderPop(true); $$(".node").forEach(n => n.classList.toggle("sel", n.dataset.k === k)); }
function closePop() { P.popKey = null; const p = $(".pop"); if (p) p.remove(); $$(".node.sel").forEach(n => n.classList.remove("sel")); }
function renderPop(place) {
  const run = S.live, k = P.popKey, cv = $("#cv"); if (!k || !cv) return; const s = run ? stOf(run, k) : { status: "pending", lines: [] }, def = S.state.stages.find(x => x.key === k), idx = ORDER.indexOf(k) + 1, ph = phaseOf(k);
  const rules = run ? run.rules.filter(r => r.stage === k && r.status !== "na") : [], warns = rules.filter(r => r.status === "review"), st = s.status;
  const html = `<button class="x" aria-label="Close">${ico("x")}</button><h4>Step ${idx} of ${ORDER.length} · ${esc(ph.title)}</h4><h3>${esc(def.title)}</h3>
    <div class="row"><span class="chip ${st === "ok" ? "ok" : st === "warn" ? "warn" : st === "fail" ? "fail" : st === "running" ? "run" : "neutral"}">${SSL[st]}</span>${s.dur != null ? `<span class="mono dim">${fdur(s.dur)}</span>` : ""}${s.started ? `<span class="mono dim">started ${hms(s.started)}</span>` : ""}</div>
    <div class="kv"><span>What this step does</span><p>${DESC[k]}</p></div>
    ${st === "pending" ? `<div class="kv"><p>Waiting for the previous step to finish.</p></div>` : st === "running" ? `<div class="kv"><p><span class="spin"></span>&nbsp; Running — findings stream into the execution log.</p></div>` : `<div class="kv"><span>What happened</span>${(s.lines || []).map(l => `<div class="ln">${esc(l)}</div>`).join("") || '<p>No details recorded.</p>'}</div>`}
    ${s.inp ? `<div class="kv"><span>Input</span><pre class="js">${jhtml(s.inp)}</pre></div>` : ""}${s.outd ? `<div class="kv"><span>Output</span><pre class="js">${jhtml(s.outd)}</pre></div>` : ""}
    ${rules.length ? `<div class="kv"><span>Rules evaluated (${rules.length})</span>${rulesList(rules)}</div>` : ""}
    ${warns.length ? `<div class="kv"><div class="obs warn">${ico("warn")}<div><b>${warns.length} warning${warns.length > 1 ? "s" : ""}</b><small>${esc(warns[0].evidence)}</small></div></div></div>` : ""}
    ${s.error ? `<div class="kv"><div class="obs bad">${ico("x")}<div><b>Error</b><small>${esc(s.error)}</small></div></div>${run && run.status === "done" ? `<button class="btn sm" style="margin-top:8px" onclick="retryRun(${run.id})">${ico("refresh")}Retry run</button>` : ""}</div>` : ""}`;
  let pop = $(".pop"); const fresh = !pop; if (!pop) { pop = document.createElement("div"); pop.className = "pop"; pop.setAttribute("role", "dialog"); cv.appendChild(pop); }
  const keep = pop.scrollTop; pop.innerHTML = html; pop.scrollTop = keep; $(".x", pop).onclick = closePop;
  if (place || fresh) { const nd = $(`.node[data-k=${k}]`), c = cv.getBoundingClientRect(), r = nd.getBoundingClientRect(), w = Math.min(380, c.width - 20), cx = r.left - c.left + r.width / 2;
    pop.style.left = Math.max(10, Math.min(c.width - w - 10, cx - w / 2)) + "px"; const below = r.top - c.top < c.height / 2;
    pop.style.top = below ? (r.bottom - c.top + 12) + "px" : "auto"; pop.style.bottom = below ? "auto" : (c.bottom - r.top + 12) + "px"; pop.style.maxHeight = "470px"; }
}
