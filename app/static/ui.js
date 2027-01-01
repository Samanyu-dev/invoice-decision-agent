/* ui: helpers, icons, charts, api, router, dynamic island, live-run poller */
const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const usd = n => n == null ? "—" : (n < 0 ? "−$" : "$") + Math.abs(Number(n)).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const usd0 = n => n == null ? "—" : "$" + Math.round(Number(n)).toLocaleString("en-US");
const hms = t => t ? new Date(t * 1000).toLocaleTimeString([], { hour12: false }) : "—";
const fdur = ms => ms == null ? "—" : ms < 1000 ? ms + " ms" : (ms / 1000).toFixed(1) + " s";
const fdate = t => new Date(t * 1000).toLocaleString([], { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
const ago = t => { const s = Math.max(0, Date.now() / 1000 - t); return s < 45 ? "just now" : s < 3600 ? Math.round(s / 60) + " min ago" : s < 86400 ? Math.round(s / 3600) + " h ago" : Math.round(s / 86400) + " d ago"; };
const shortName = f => (f || "").replace(/^\d{9,}_/, "");
const go = h => { location.hash = h; };
const IC = {
  home: '<path d="M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><polyline points="9 22 9 12 15 12 15 22"/>', intake: '<polyline points="22 12 16 12 14 15 10 15 8 12 2 12"/><path d="M5.45 5.11L2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>',
  text: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/>', extract: '<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>',
  validate: '<polyline points="9 11 12 14 22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/>', vendor: '<rect x="2" y="7" width="20" height="14" rx="2"/><path d="M16 21V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16"/>',
  po: '<path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><rect x="8" y="2" width="8" height="4" rx="1"/>', lines: '<line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/>',
  grn: '<line x1="16.5" y1="9.4" x2="7.5" y2="4.21"/><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><polyline points="3.27 6.96 12 12.01 20.73 6.96"/><line x1="12" y1="22.08" x2="12" y2="12"/>', box: '<line x1="16.5" y1="9.4" x2="7.5" y2="4.21"/><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><polyline points="3.27 6.96 12 12.01 20.73 6.96"/><line x1="12" y1="22.08" x2="12" y2="12"/>',
  dup: '<rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>', risk: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/>',
  route: '<line x1="6" y1="3" x2="6" y2="15"/><circle cx="18" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M18 9a9 9 0 0 1-9 9"/>', decide: '<rect x="4" y="4" width="16" height="16" rx="2"/><rect x="9" y="9" width="6" height="6"/><line x1="9" y1="1" x2="9" y2="4"/><line x1="15" y1="1" x2="15" y2="4"/><line x1="9" y1="20" x2="9" y2="23"/><line x1="15" y1="20" x2="15" y2="23"/><line x1="20" y1="9" x2="23" y2="9"/><line x1="20" y1="14" x2="23" y2="14"/><line x1="1" y1="9" x2="4" y2="9"/><line x1="1" y1="14" x2="4" y2="14"/>',
  post: '<path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/>', upload: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/>',
  check: '<polyline points="20 6 9 17 4 12"/>', x: '<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>', warn: '<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>',
  clock: '<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>', arrow: '<line x1="5" y1="12" x2="19" y2="12"/><polyline points="12 5 19 12 12 19"/>', back: '<line x1="19" y1="12" x2="5" y2="12"/><polyline points="12 19 5 12 12 5"/>',
  download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/>', refresh: '<polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/>',
  plus: '<line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>', minus: '<line x1="5" y1="12" x2="19" y2="12"/>', max: '<polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/>',
  list: '<line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h0a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51h0a1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v0a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>',
  chart: '<line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/>', bell: '<path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/>',
  search: '<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>', hash: '<line x1="4" y1="9" x2="20" y2="9"/><line x1="4" y1="15" x2="20" y2="15"/><line x1="10" y1="3" x2="8" y2="21"/><line x1="16" y1="3" x2="14" y2="21"/>',
  user: '<path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>', pause: '<rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/>', play: '<polygon points="5 3 19 12 5 21 5 3"/>',
  flask: '<path d="M10 2v7.31L4.5 19a2 2 0 0 0 1.73 3h11.54a2 2 0 0 0 1.73-3L14 9.31V2"/><line x1="8.5" y1="2" x2="15.5" y2="2"/>', dollar: '<line x1="12" y1="1" x2="12" y2="23"/><path d="M17 5H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6"/>',
  cal: '<rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/>', file: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/>',
  bolt: '<polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>', sliders: '<line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/>',
  chev: '<polyline points="9 18 15 12 9 6"/>', users: '<path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>', pen: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>', mail: '<path d="M4 4h16a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z"/><polyline points="22,6 12,13 2,6"/>'
};
const ico = (n, c = "") => `<svg class="${c}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${IC[n] || ""}</svg>`;
const DL = { approved: "Approved", review: "Needs review", rejected: "Rejected" }, DCOL = { approved: "#1F9D6B", review: "#D68A06", rejected: "#D4435A" }, DICON = { approved: "check", review: "warn", rejected: "x" };
const chip = (d, t) => `<span class="chip ${d}">${t || DL[d] || d}</span>`;
function jhtml(o) {
  return esc(JSON.stringify(o, null, 2) ?? "null").replace(/(&quot;.*?&quot;)(\s*:)?|(-?\b\d+\.?\d*\b)|\b(true|false|null)\b/g,
    (m, s, col, n, k) => s ? (col ? `<span class="k">${s}</span>${col}` : `<span class="s">${s}</span>`) : n ? `<span class="n">${n}</span>` : `<span class="z">${k}</span>`);
}
function toast(m, ok) { const d = document.createElement("div"); d.className = "toast" + (ok ? " ok" : ""); d.textContent = m; $("#toasts").appendChild(d); setTimeout(() => d.remove(), 5200); }
async function api(url, opt) {
  let r; try { r = await fetch(url, opt); } catch (e) { toast("Can't reach the server — is it still running?"); throw e; }
  const j = await r.json().catch(() => ({ error: "Unexpected response from the server" }));
  if (!r.ok) { toast(j.error || "Error " + r.status); throw new Error(j.error || r.status); }
  return j;
}
const post = (u, b) => api(u, { method: "POST", body: JSON.stringify(b || {}) });
function countUp(root) {
  $$("[data-n]", root).forEach(el => { const to = +el.dataset.n, f = el.dataset.f || "int", d = +el.dataset.d || 0, t0 = performance.now(), dur = 900;
    const fmt = v => f === "usd" ? usd0(v) : f === "pct" ? v.toFixed(d) + "%" : f === "sec" ? v.toFixed(1) + "s" : Math.round(v).toLocaleString();
    const step = t => { const k = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - k, 3); el.textContent = fmt(to * e); if (k < 1) requestAnimationFrame(step); }; requestAnimationFrame(step); });
}

/* ---------- charts (hand-rolled SVG) ---------- */
const niceMax = v => { if (v <= 0) return 1; const p = Math.pow(10, Math.floor(Math.log10(v))), m = v / p; return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10) * p; };
function lineChart({ labels, series, h = 220, w = 640, area = true, fmt = v => v, stacked = false, ticks = 4, int = false }) {
  const L = 38, R = 12, T = 12, B = 26, iw = w - L - R, ih = h - T - B, n = labels.length;
  const tot = labels.map((_, i) => series.reduce((a, s) => a + (s.values[i] || 0), 0)), raw = stacked ? Math.max(...tot, 1) : Math.max(...series.flatMap(s => s.values.map(v => v || 0)), 1), max = int && raw <= 40 ? Math.max(4, Math.ceil(raw / 4) * 4) : niceMax(raw);
  const x = i => L + (n < 2 ? iw / 2 : i * iw / (n - 1)), y = v => T + ih - v / max * ih; let g = "", out = "";
  for (let k = 0; k <= ticks; k++) { const v = max * k / ticks; g += `<line x1="${L}" x2="${w - R}" y1="${y(v)}" y2="${y(v)}"/><text x="${L - 8}" y="${y(v) + 4}" text-anchor="end">${fmt(v)}</text>`; }
  const step = Math.ceil(n / 7); labels.forEach((l, i) => { if (i % step === 0 || i === n - 1) g += `<text x="${x(i)}" y="${h - 6}" text-anchor="middle">${l}</text>`; });
  let acc = new Array(n).fill(0);
  series.forEach((s, si) => { const base = stacked ? acc.slice() : new Array(n).fill(0), top = s.values.map((v, i) => (stacked ? acc[i] : 0) + (v || 0)); if (stacked) acc = top;
    const pts = top.map((v, i) => [x(i), y(v)]), path = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + "," + p[1].toFixed(1)).join(" ");
    const id = "g" + Math.random().toString(36).slice(2, 7);
    if (area) out += `<defs><linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${s.color}" stop-opacity=".28"/><stop offset="1" stop-color="${s.color}" stop-opacity="0"/></linearGradient></defs><path d="${path} L${x(n - 1)},${y(0)} L${x(0)},${y(0)} Z" fill="url(#${id})"/>`;
    out += `<path class="ln" d="${path}" stroke="${s.color}"/>`; if (n < 15) pts.forEach(p => out += `<circle cx="${p[0]}" cy="${p[1]}" r="3" fill="#fff" stroke="${s.color}" stroke-width="2"/>`); });
  const hit = labels.map((l, i) => `<rect x="${x(i) - iw / n / 2}" y="${T}" width="${iw / n}" height="${ih}" fill="transparent"><title>${l}\n${series.map(s => s.name + ": " + fmt(s.values[i] || 0)).join("\n")}</title></rect>`).join("");
  return `<svg class="ch" viewBox="0 0 ${w} ${h}" width="100%" role="img"><g class="grid">${g}</g>${out}${hit}</svg>`;
}
function barChart({ labels, series, h = 200, w = 640, fmt = v => v, int = true }) {
  const L = 34, R = 8, T = 10, B = 26, iw = w - L - R, ih = h - T - B, n = labels.length, tot = labels.map((_, i) => series.reduce((a, s) => a + (s.values[i] || 0), 0)), raw = Math.max(...tot, 1), max = int && raw <= 40 ? Math.max(4, Math.ceil(raw / 4) * 4) : niceMax(raw);
  let g = "", out = ""; for (let k = 0; k <= 4; k++) { const v = max * k / 4, y = T + ih - v / max * ih; g += `<line x1="${L}" x2="${w - R}" y1="${y}" y2="${y}"/><text x="${L - 7}" y="${y + 4}" text-anchor="end">${fmt(v)}</text>`; }
  const bw = Math.min(26, iw / n * .56), step = Math.ceil(n / 7);
  labels.forEach((l, i) => { const cx = L + iw / n * (i + .5); let acc = 0; series.forEach(s => { const v = s.values[i] || 0, hh = v / max * ih; out += `<rect x="${cx - bw / 2}" y="${T + ih - (acc + v) / max * ih}" width="${bw}" height="${Math.max(0, hh)}" rx="${hh > 6 ? 4 : 1}" fill="${s.color}"><title>${l} · ${s.name}: ${fmt(v)}</title></rect>`; acc += v; }); if (i % step === 0 || i === n - 1) g += `<text x="${cx}" y="${h - 6}" text-anchor="middle">${l}</text>`; });
  return `<svg class="ch" viewBox="0 0 ${w} ${h}" width="100%"><g class="grid">${g}</g>${out}</svg>`;
}
function donut(parts, size = 170, center = "", sub = "") {
  const r = size / 2 - 14, C = 2 * Math.PI * r, tot = parts.reduce((a, p) => a + p.v, 0); let off = 0, s = `<circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="#F0EDF6" stroke-width="16"/>`;
  parts.forEach(p => { const l = tot ? p.v / tot * C : 0; s += `<circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="${p.c}" stroke-width="16" stroke-dasharray="${Math.max(0, l - 3)} ${C - Math.max(0, l - 3)}" stroke-dashoffset="${-off}" stroke-linecap="round"><title>${p.n}: ${p.v}</title></circle>`; off += l; });
  return `<div style="position:relative;width:${size}px;height:${size}px;flex:none"><svg width="${size}" height="${size}" style="transform:rotate(-90deg)">${s}</svg><div style="position:absolute;inset:0;display:grid;place-items:center;text-align:center"><div><div style="font:400 ${size / 4.2}px/1 var(--serif)">${center}</div><div class="dim" style="font-size:12px;margin-top:3px">${sub}</div></div></div></div>`;
}
const spark = (vals, color = "#B9A9FF", w = 120, h = 44) => { if (vals.length < 2) return ""; const mx = Math.max(...vals, 1), mn = Math.min(...vals, 0), p = vals.map((v, i) => `${(i * (w - 4) / (vals.length - 1) + 2).toFixed(1)},${(h - 4 - (v - mn) / ((mx - mn) || 1) * (h - 8)).toFixed(1)}`); return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}"><polyline points="${p.join(" ")}" fill="none" stroke="${color}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/><circle cx="${p[p.length - 1].split(",")[0]}" cy="${p[p.length - 1].split(",")[1]}" r="3.5" fill="${color}"/></svg>`; };
const hbars = (rows, fmt = v => v) => { const mx = Math.max(...rows.map(r => r[1]), 1); return rows.length ? rows.map(([n, v]) => `<div class="hbar"><span>${esc(n)}</span><b>${fmt(v)}</b><div class="t"><i style="width:${v / mx * 100}%"></i></div></div>`).join("") : `<div class="muted">Nothing to show yet.</div>`; };
const ringSvg = (p, size = 22, c = "#B9A9FF") => { const r = size / 2 - 2.5, C = 2 * Math.PI * r; return `<svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" style="transform:rotate(-90deg)"><circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="rgba(255,255,255,.18)" stroke-width="2.5"/><circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="${c}" stroke-width="2.5" stroke-linecap="round" stroke-dasharray="${C * p} ${C}" style="transition:stroke-dasharray .5s"/></svg>`; };

/* ---------- state, router, island ---------- */
const S = { state: null, pol: null, runs: [], health: null, live: null, liveId: null, hooks: [] };
const stOf = (run, k) => run.stages.find(s => s.key === k);
const PAGES = {}; let cleanup = null, cur = "dashboard";
const NAV = [["dashboard", "Dashboard", "home"], ["process", "Process Invoice", "upload"], ["history", "History", "list"], ["exceptions", "Exceptions", "warn"], ["procurement", "Procurement", "box"], ["analytics", "Analytics", "chart"], ["settings", "Settings", "gear"]];
function mount(html) { const p = $("#page"); p.className = "shell"; p.innerHTML = html; p.classList.add("page-in"); window.scrollTo(0, 0); countUp(p); }
async function route() {
  if (cleanup) { try { cleanup(); } catch (e) { } cleanup = null; }
  const [name, ...args] = (location.hash.replace(/^#\/?/, "") || "dashboard").split("/"); cur = PAGES[name] ? name : "dashboard";
  const nav = cur === "invoice" ? "history" : cur; $$("#island nav a").forEach(a => a.classList.toggle("on", a.dataset.p === nav)); moveInd();
  try { cleanup = await PAGES[cur](...args); } catch (e) { console.error(e); if (!$("#page").innerHTML) mount(`<div class="empty"><b>Something went wrong</b>${esc(e.message || e)}</div>`); }
  refreshMeta();
}
function moveInd() { const a = $("#island nav a.on"), i = $(".isl-ind"); if (!a) { i.style.opacity = 0; return; } const go2 = () => { i.style.opacity = 1; i.style.left = a.offsetLeft + "px"; i.style.width = a.offsetWidth + "px"; }; go2(); requestAnimationFrame(() => requestAnimationFrame(go2)); setTimeout(go2, 520); }
addEventListener("hashchange", route); addEventListener("resize", moveInd);
function island() {
  const L = S.live, run = L && L.status !== "done", el = $("#islRun"); if (!el) return;
  if (run) { const n = L.stages.filter(s => !["pending", "running"].includes(s.status)).length, t = L.stages.length, cs = L.stages.find(s => s.status === "running");
    el.innerHTML = `${ringSvg(n / t)}<span>Run #${L.id} <small>${n}/${t} · ${esc(cs ? cs.title : "starting")}</small></span>`; el.classList.add("on"); } else el.classList.remove("on");
}
async function refreshMeta() {
  try {
    const [runs, pol, h] = await Promise.all([fetch("/api/runs").then(r => r.json()), fetch("/api/policy").then(r => r.json()), fetch("/api/health").then(r => r.json())]);
    S.runs = runs; S.pol = pol; S.health = h; const n = runs.filter(r => r.decision === "review").length;
    $("#exBadge").innerHTML = n ? `<i>${n}</i>` : ""; moveInd();
  } catch (e) { }
}
setInterval(refreshMeta, 15000);
/* keep every data page in step with the backend: when any run appears or changes (new upload, decision, assignment, manual approval) re-render the page the user is on */
const DATA_PAGES = ["dashboard", "history", "exceptions", "procurement", "analytics"]; let runSig = "";
async function pollRuns() {
  try {
    const r = await api("/api/runs"), sg = r.map(x => [x.id, x.status, x.decision, x.assignee, x.manual].join(":")).join("|");
    if (runSig && sg !== runSig) { S.runs = r; const a = document.activeElement; if (DATA_PAGES.includes(cur) && !(a && /TEXTAREA|SELECT|INPUT/.test(a.tagName)) && !$(".drawer")) { const y = scrollY; await route(); scrollTo(0, y); } }
    runSig = sg;
  } catch (e) { }
}
setInterval(pollRuns, 2500);
/* profile menu */
function profileMenu() {
  const b = $("#avBtn"), m = $("#pmenu"), mine = (S.runs || []).filter(r => r.decision === "review" && r.assignee === "Admin (you)").length, open = (S.runs || []).filter(r => r.decision === "review").length;
  m.innerHTML = `<div class="pm-h"><span class="av big">AD</span><div><b>Admin</b><small>AP administrator · full access</small></div></div>
    <a role="menuitem" href="#/exceptions">${ico("warn")}<span>Exception queue</span><em>${open}</em></a>
    <a role="menuitem" href="#/exceptions">${ico("check")}<span>Assigned to me</span><em>${mine}</em></a>
    <a role="menuitem" href="#/settings">${ico("gear")}<span>Policy &amp; settings</span></a>
    <a role="menuitem" href="#/settings/system">${ico("list")}<span>System &amp; data</span></a>
    <div class="pm-f">Reviewer actions are recorded as “Admin (you)” in each invoice's audit trail.</div>`;
  const set = v => { m.hidden = !v; b.setAttribute("aria-expanded", v); }; b.onclick = e => { e.stopPropagation(); set(m.hidden); };
  m.onclick = e => { if (e.target.closest("a")) set(false); }; addEventListener("click", e => { if (!m.contains(e.target)) set(false); }); addEventListener("keydown", e => { if (e.key === "Escape") set(false); });
}
let pollT = null;
function followRun(id) {
  clearInterval(pollT); S.liveId = id; S.live = null;
  const tick = async () => { let j; try { j = await (await fetch("/api/runs/" + id)).json(); } catch (e) { return; }
    if (!j || j.error || S.liveId !== id) return; S.live = j; island(); S.hooks.forEach(h => h(j)); if (j.status === "done") { clearInterval(pollT); refreshMeta(); pollRuns(); } };
  tick(); pollT = setInterval(tick, 350);
}
let dc = 0;
addEventListener("dragover", e => e.preventDefault());
addEventListener("dragenter", e => { e.preventDefault(); dc++; $("#dropv").classList.add("on"); });
addEventListener("dragleave", () => { if (--dc <= 0) { dc = 0; $("#dropv").classList.remove("on"); } });
addEventListener("drop", e => { e.preventDefault(); dc = 0; $("#dropv").classList.remove("on"); const f = e.dataTransfer.files[0]; if (f) { if (cur !== "process") { location.hash = "#/process"; setTimeout(() => pickFile(f), 400); } else pickFile(f); } });
addEventListener("keydown", e => { if (e.key === "Escape" && window.closeOverlay) window.closeOverlay(); });
async function boot() {
  $("#island nav").innerHTML = `<span class="isl-ind"></span>` + NAV.map(([p, l, i]) => `<a href="#/${p}" data-p="${p}" title="${l}">${ico(i)}<span>${l}</span>${p === "exceptions" ? '<span id="exBadge" style="display:contents"></span>' : ""}</a>`).join("");
  S.state = await api("/api/state"); profileMenu(); await route();
}
