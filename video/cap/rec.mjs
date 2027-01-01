import { chromium } from "playwright";
import fs from "fs"; import path from "path";
const HOME = process.env.HOME;
const EXE = (() => { const d = `${HOME}/Library/Caches/ms-playwright/chromium-1223/chrome-mac-arm64`; const app = fs.readdirSync(d).find(x => x.endsWith(".app")); return `${d}/${app}/Contents/MacOS/${app.replace(".app", "")}`; })();
export const BASE = process.env.BASE || "http://localhost:8765";
export const OUT = path.resolve("raw"); fs.mkdirSync(OUT, { recursive: true });
const CURSOR = `(() => { if (window.__cur) return; const c = document.createElement("div"); c.id = "__cur";
 c.style.cssText = "position:fixed;left:0;top:0;width:28px;height:28px;z-index:2147483647;pointer-events:none;transform:translate(-100px,-100px);transition:none;filter:drop-shadow(0 3px 6px rgba(0,0,0,.35))";
 c.innerHTML = '<svg width="28" height="28" viewBox="0 0 24 24"><path d="M4 2 L4 19 L8.5 15 L11.5 22 L14.5 20.7 L11.6 13.8 L17.5 13.8 Z" fill="#fff" stroke="#1E1433" stroke-width="1.6" stroke-linejoin="round"/></svg>';
 const r = document.createElement("div"); r.style.cssText = "position:fixed;width:18px;height:18px;border-radius:50%;border:3px solid #6C4DF0;z-index:2147483646;pointer-events:none;opacity:0;left:0;top:0";
 const add = () => { document.documentElement.append(c, r); }; document.documentElement ? add() : addEventListener("DOMContentLoaded", add); window.__cur = 1;
 addEventListener("mousemove", e => { c.style.transform = 'translate(' + (e.clientX - 4) + 'px,' + (e.clientY - 2) + 'px)'; r.style.left = (e.clientX - 9) + "px"; r.style.top = (e.clientY - 9) + "px"; }, true);
 addEventListener("mousedown", () => { r.animate([{ opacity: 1, transform: "scale(.4)" }, { opacity: 0, transform: "scale(3.2)" }], { duration: 520, easing: "ease-out" }); }, true); })();`;
export async function session(name, fn, { fast = false, w = 1920, h = 1080 } = {}) {
  const b = await chromium.launch({ executablePath: EXE, args: ["--hide-scrollbars", "--force-device-scale-factor=1"] });
  const ctx = await b.newContext({ viewport: { width: w, height: h }, recordVideo: { dir: OUT, size: { width: w, height: h } }, deviceScaleFactor: 1 });
  await ctx.addInitScript(CURSOR); await ctx.addInitScript(`localStorage.setItem("fast","${fast ? 1 : 0}")`);
  const page = await ctx.newPage(); const t0 = Date.now();
  const api = {
    page, t: () => ((Date.now() - t0) / 1000).toFixed(1),
    sleep: ms => page.waitForTimeout(ms),
    async move(x, y, ms = 700) { const steps = Math.max(8, Math.round(ms / 16)); await page.mouse.move(x, y, { steps }); },
    async click(sel, ms = 700) { const el = page.locator(sel).first(); await el.scrollIntoViewIfNeeded(); const bb = await el.boundingBox(); await api.move(bb.x + bb.width / 2, bb.y + bb.height / 2, ms); await page.waitForTimeout(150); await page.mouse.down(); await page.waitForTimeout(60); await page.mouse.up(); },
    async dropPdf(file) { const b64 = fs.readFileSync(file).toString("base64"); await page.evaluate(([b64, n]) => { const bin = atob(b64), u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i); const f = new File([u], n, { type: "application/pdf" }); const dt = new DataTransfer(); dt.items.add(f); window.__dt = dt; window.dispatchEvent(new DragEvent("dragenter", { dataTransfer: dt, bubbles: true, cancelable: true })); }, [b64, path.basename(file)]); await page.waitForTimeout(1300); await page.evaluate(() => window.dispatchEvent(new DragEvent("drop", { dataTransfer: window.__dt, bubbles: true, cancelable: true }))); },
    async scrollTo(y, ms = 1500) { await page.evaluate(([y, ms]) => new Promise(r => { const y0 = scrollY, t0 = performance.now(); const f = t => { const k = Math.min(1, (t - t0) / ms), e = k < .5 ? 2 * k * k : 1 - Math.pow(-2 * k + 2, 2) / 2; scrollTo(0, y0 + (y - y0) * e); k < 1 ? requestAnimationFrame(f) : r(); }; requestAnimationFrame(f); }), [y, ms]); },
  };
  try { await fn(api); } finally { const v = page.video(); await ctx.close(); await b.close(); const p = await v.path(); const dest = `${OUT}/${name}.webm`; fs.renameSync(p, dest); console.log("saved", dest, api.t() + "s"); }
}
export const post = async (p) => (await fetch(BASE + p, { method: "POST" })).json();
export const get = async (p) => (await fetch(BASE + p)).json();
export const SAMPLES = "/Users/apple/Desktop/zamp/samples";
