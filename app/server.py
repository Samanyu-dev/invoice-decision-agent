"""Invoice -> decision pipeline + tiny HTTP server (stdlib + pypdf). Run: .venv/bin/python app/server.py"""
import csv, datetime, difflib, io, json, os, re, sqlite3, threading, time, traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from pypdf import PdfReader

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA, SAMPLES, UPLOADS = f"{ROOT}/data", f"{ROOT}/samples", f"{ROOT}/data/uploads"
DB = f"{DATA}/app.db"
os.makedirs(UPLOADS, exist_ok=True)
DELAY = float(os.environ.get("STEP_DELAY", "0.7"))  # seconds per stage so the run is watchable

# ---- business rules (the only knobs) ----
AUTO_TOL = 0.01    # overage up to 1% of PO balance: auto-approve
REVIEW_TOL = 0.05  # 1-5%: human review; >5%: reject
MATH_TOL = 0.02    # rounding slack in $ for arithmetic checks

STAGES = [("intake", "Intake"), ("text", "Read PDF"), ("extract", "Extract fields"), ("vendor", "Vendor check"),
          ("po", "PO match"), ("dup", "Duplicate check"), ("validate", "Math check"), ("decide", "Decision")]


# ---------- data ----------
def db():
    c = sqlite3.connect(DB); c.row_factory = sqlite3.Row; return c


def init_db():
    if os.path.exists(DB): os.remove(DB)
    c = db()
    c.executescript("""create table pos(po text primary key, vendor text, amount real, billed real);
    create table runs(id integer primary key autoincrement, filename text, created real, status text, decision text,
      vendor text, inv_no text, total real, po text, summary text, data text, seed int default 0);""")
    for r in csv.DictReader(open(f"{DATA}/pos.csv")):
        c.execute("insert into pos values(?,?,?,?)", (r["po"], r["vendor"], float(r["amount"]), float(r["billed"])))
    for r in csv.DictReader(open(f"{DATA}/history.csv")):
        c.execute("insert into runs(filename,created,status,decision,vendor,inv_no,total,po,summary,data,seed) "
                  "values('(prior AP record)',?,?,?,?,?,?,?,?,?,1)",
                  (time.time() - 86400 * 30, "done", "approved", r["vendor"], r["invoice_no"], float(r["total"]),
                   r["po"], "Previously approved", json.dumps({"fields": {"date": r["date"]}})))
    c.commit(); c.close()


def vendors():
    return list(csv.DictReader(open(f"{DATA}/vendors.csv")))


# ---------- extraction (deterministic; swap for an LLM call if layouts get wilder) ----------
def money(s): return float(s.replace(",", ""))
def usd(x): return f"${x:,.2f}" if x is not None else "— missing"


def find(pats, text):
    for p in pats:
        m = re.search(p, text, re.I | re.M)
        if m: return m.group(1).strip()


MON = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def parse_date(s):
    """Common invoice date formats -> ISO. Numeric day-first (DD/MM/YYYY) is assumed and noted in the trace."""
    s = s.strip().rstrip(".,")
    try:
        if m := re.search(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s): y, mo, d = map(int, m.groups())
        elif m := re.search(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", s): d, mo, y = map(int, m.groups())
        elif m := re.search(r"(\d{1,2})(?:st|nd|rd|th)?[ \-]([A-Za-z]{3})[a-z]*\.?,?[ \-](\d{4})", s): d, y, mo = int(m[1]), int(m[3]), MON[m[2].lower()]
        elif m := re.search(r"([A-Za-z]{3})[a-z]*\.? (\d{1,2})(?:st|nd|rd|th)?,? (\d{4})", s): mo, d, y = MON[m[1].lower()], int(m[2]), int(m[3])
        else: return None
        return datetime.date(y, mo, d).isoformat()
    except (ValueError, KeyError): return None


def extract(text):
    cur = "EUR" if re.search(r"€|\bEUR\b", text) else "GBP" if re.search(r"£|\bGBP\b", text) else \
        "INR" if re.search(r"₹|\bINR\b|\bRs\.", text) else "USD"
    text = re.sub(r"[€£₹]|\b(?:USD|EUR|GBP|INR)\s*(?=\d)|\bRs\.?\s*(?=\d)", "$", text)  # amounts parse the same in any currency
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    tot = re.findall(r"(?:Total\s*Due|Amount\s*Due|Grand\s*Total|(?<!Sub)Total(?:\s*\([^)]*\))?)\s*[:\-]?\s*\$?\s*([\d,]+\.\d{2})", text, re.I)
    items = []
    for l in lines:
        m = re.match(r"^(.+?)\s+(\d+)\s+\$?([\d,]+\.\d{2})\s+\$?([\d,]+\.\d{2})$", l) or \
            re.match(r"^(.+?) - (\d+) x \$([\d,]+\.\d{2}) = \$([\d,]+\.\d{2})$", l)
        if m: items.append({"desc": m[1].strip(), "qty": int(m[2]), "unit": money(m[3]), "amount": money(m[4])})
    sub, tax = find([r"(?:Subtotal|Net)\s*[:\-]?\s*\$?([\d,]+\.\d{2})"], text), \
        find([r"^\s*(?:Tax|GST|VAT)\b[^:\n]*:\s*\$?([\d,]+\.\d{2})"], text)
    raw_date = find([r"^\s*(?:Invoice\s*Date|Date\s*of\s*Issue|Issued|Dated|Date)\s*[:\-]?\s*(.+)$"], text)
    nd = re.search(r"(\d{1,2})[-/.](\d{1,2})[-/.]\d{4}", raw_date or "")
    return {"vendor": lines[0] if lines else None,
            "invoice_no": find([r"Invoice\s*(?:No\.?|Number|#)\s*[:\-]?\s*(.+)$", r"^Ref\s*[:\-]\s*(.+)$"], text),
            "date": parse_date(raw_date) if raw_date else None, "date_raw": raw_date,
            "date_note": "numeric date read as DD/MM/YYYY" if nd and int(nd[1]) <= 12 and int(nd[2]) <= 12 else None,
            "currency": cur, "tax_id": find([r"\b(\d{2}[A-Z]{5}\d{4}[A-Z][A-Z\d]Z[A-Z\d])\b"], text),
            "po": find([r"\b(PO-\d{3,})\b"], text),
            "subtotal": money(sub) if sub else None, "tax": money(tax) if tax else None,
            "tax_embedded": bool(re.search(r"incl\.?\s*\d+%", text, re.I)),
            "total": money(tot[-1]) if tot else None, "items": items}


def norm_name(s): return re.sub(r"\b(pvt|ltd|llc|inc|co|limited)\b|[^a-z0-9 ]", "", (s or "").lower()).strip()


# ---------- pipeline ----------
class Run:
    def __init__(s, rid, fname):
        s.id, s.fname, s.created, s.status, s.decision = rid, fname, time.time(), "running", None
        s.stages = [{"key": k, "title": t, "status": "pending", "lines": [], "out": None} for k, t in STAGES]
        s.fields, s.flags, s.result = {}, [], None

    def set(s, key, status, lines=None):
        st = next(x for x in s.stages if x["key"] == key)
        st["status"] = status
        if lines is not None: st["lines"] = lines
        if status == "running": time.sleep(DELAY)

    def out(s, key, label): next(x for x in s.stages if x["key"] == key)["out"] = label  # real value shown on the canvas wire

    def flag(s, level, text, ask=None): s.flags.append({"level": level, "text": text, "ask": ask})

    def public(s): return {"id": s.id, "filename": s.fname, "status": s.status, "decision": s.decision,
                           "stages": s.stages, "fields": s.fields, "flags": s.flags, "result": s.result}


RUNS = {}


def process(run, path):
    c = db()
    F = run.fields
    n_flags = lambda: len(run.flags)

    def done(key, n0, lines):  # stage status derives from flags raised during it
        new = run.flags[n0:]
        run.set(key, "fail" if any(f["level"] == "reject" for f in new) else
                "warn" if any(f["level"] == "review" for f in new) else "ok", lines)

    # 1 intake: can we open it at all?
    run.set("intake", "running")
    raw = open(path, "rb").read()
    pdf, err, npages = None, None, 0
    try:
        pdf = PdfReader(io.BytesIO(raw))
        if pdf.is_encrypted and not pdf.decrypt(""): err = "locked"
        else: npages = len(pdf.pages)
    except Exception as e: err = f"unreadable ({type(e).__name__})"
    run.out("intake", f"{len(raw)/1024:.1f} KB")
    if err == "locked":
        run.flag("reject", "PDF is password-protected and cannot be opened", "an unprotected copy of the invoice")
        run.out("intake", "locked")
        run.set("intake", "fail", [run.fname, "Encrypted PDF — no password available"]); return finish(run, c, skip_rest=True)
    if err or npages == 0:
        run.flag("reject", "File is not a readable PDF" + (" (no pages)" if not err else ""), "the invoice as a readable PDF")
        run.out("intake", "unreadable")
        run.set("intake", "fail", [f"{run.fname}", err or "PDF has no pages"]); return finish(run, c, skip_rest=True)
    run.set("intake", "ok", [f"{run.fname}", f"{len(raw)/1024:.1f} KB · {npages} page(s)"])

    # 2 text layer
    run.set("text", "running")
    try: text = "\n".join((p.extract_text() or "") for p in pdf.pages)
    except Exception as e: text, err = "", f"page parse error: {e}"
    if len(text.strip()) < 20:
        run.flag("review", "No readable text in the PDF (scanned image or damaged pages)",
                 "Please send a digital (text) PDF, or AP can key it in manually.")
        run.out("text", "no text")
        run.set("text", "warn", [err or "No text layer found: image-only scan",
                                 "OCR not enabled → routed to a human instead of guessing"])
        return finish(run, c, skip_rest=True)
    run.out("text", f"{len(text):,} chars")
    run.set("text", "ok", [f"{len(text):,} characters of machine-readable text"])

    # 3 extraction + sanity of what was extracted
    run.set("extract", "running"); n0 = n_flags()
    F.update(extract(text))
    for k in ("invoice_no", "date", "total"):
        if F.get(k): continue
        if k == "date" and F.get("date_raw"):
            run.flag("review", f"Could not read the invoice date '{F['date_raw']}'", "the invoice date (e.g. 2026-12-18)")
        else:
            label = {"invoice_no": "invoice number", "date": "invoice date", "total": "total amount"}[k]
            run.flag("review", f"Missing {label}", f"the {label}")
    today = datetime.date.today()
    if F.get("date"):
        d = datetime.date.fromisoformat(F["date"])
        if d > today + datetime.timedelta(days=1):
            run.flag("review", f"Invoice is dated in the future ({F['date']})", "the correct invoice date")
        elif (today - d).days > 180:
            run.flag("review", f"Invoice dated {F['date']} is {(today - d).days} days old (limit 180) — stale",
                     "confirmation that this invoice is valid and still unpaid")
    if F.get("currency") != "USD":
        run.flag("review", f"Invoice is in {F['currency']} but POs are in USD — needs manual FX handling",
                 "the invoice in USD, or the agreed exchange rate")
    got = sum(bool(F.get(k)) or F.get(k) == 0 for k in ("vendor", "invoice_no", "date", "po", "subtotal", "tax", "total"))
    run.out("extract", f"{got} fields")
    lines = [f"Vendor: {F['vendor']}", f"Invoice #: {F['invoice_no'] or '— missing'}",
             f"Date: {F['date'] or '— missing'}" + (f" ({F['date_note']})" if F.get("date_note") else ""),
             f"PO ref: {F['po'] or 'none on invoice'}", f"Total: {usd(F['total'])}" + (f" ({F['currency']})" if F["currency"] != "USD" else ""),
             f"{len(F['items'])} itemised line(s)" if F["items"] else "No itemised lines (bundled invoice)"]
    done("extract", n0, lines)

    # 4 vendor
    run.set("vendor", "running"); n0 = n_flags()
    best, score = None, 0
    for v in vendors():
        r = difflib.SequenceMatcher(None, norm_name(F["vendor"]), norm_name(v["name"])).ratio()
        if r > score: best, score = v, r
    vendor = best["name"] if best and score >= 0.85 else None
    if not vendor:
        run.flag("reject", f"'{F['vendor']}' is not in the approved vendor master")
        lines = [f"No match in vendor master (best similarity {score:.0%})", "→ send to vendor onboarding first"]
    elif best["status"] != "approved":
        run.flag("reject", f"{vendor} is on the {best['status']} list — no payments allowed")
        lines = [f"Matched: {vendor}", f"Status: {best['status'].upper()}"]
    else:
        lines = [f"Matched: {vendor} ({score:.0%} name similarity)", "Status: approved"]
        if F.get("tax_id") and F["tax_id"].upper() != best["tax_id"].upper():
            run.flag("review", f"Tax ID on invoice ({F['tax_id']}) does not match the vendor master ({best['tax_id']}) — possible payment-fraud signal",
                     "confirmation of your registered tax ID")
            lines.append(f"Tax ID MISMATCH: invoice {F['tax_id']} vs master {best['tax_id']}")
        elif F.get("tax_id"): lines.append(f"Tax ID {F['tax_id']} matches the master ✓")
        else: lines.append(f"No tax ID on invoice (master has {best['tax_id']}) — not checked")
    run.out("vendor", (vendor or "no match")[:16])
    done("vendor", n0, lines)
    F["vendor_matched"] = vendor

    # 5 PO match
    run.set("po", "running"); n0 = n_flags()
    total, po = F.get("total"), None
    pos = [dict(r) for r in c.execute("select * from pos")]
    lines = []
    if F["po"]:
        po = next((p for p in pos if p["po"] == F["po"]), None)
        if not po:
            run.flag("review", f"{F['po']} is not on file", f"the correct PO number (we have no {F['po']})")
            lines.append(f"{F['po']} not found in PO register")
        elif vendor and po["vendor"] != vendor:
            run.flag("reject", f"{po['po']} belongs to {po['vendor']}, not {vendor}")
            lines.append(f"{po['po']} is registered to a different vendor"); po = None
        else:
            lines.append(f"Explicit reference {po['po']} → matched")
    elif vendor and total is not None:
        cands = [p for p in pos if p["vendor"] == vendor and p["amount"] - p["billed"] > 0.01]
        cands.sort(key=lambda p: abs(p["amount"] - p["billed"] - total))
        lines.append("No PO reference on invoice — trying to infer from vendor + amount")
        if cands and abs(cands[0]["amount"] - cands[0]["billed"] - total) / total <= AUTO_TOL and \
                (len(cands) == 1 or abs(cands[1]["amount"] - cands[1]["billed"] - total) / total > AUTO_TOL):
            c0 = cands[0]
            lines.append(f"Only open PO of {vendor} with a matching balance: {c0['po']} (${c0['amount']-c0['billed']:,.2f} open)")
            run.flag("review", f"No PO on invoice; inferred {c0['po']} by vendor+amount — confirm before paying",
                     "the PO number this invoice relates to")
            F["po_suggested"] = c0["po"]
        else:
            lines.append("No single PO fits → cannot infer")
            run.flag("review", "No PO reference and no unambiguous match", "the PO number this invoice relates to")
    else:
        run.flag("review", "No PO reference on invoice"); lines.append("No PO reference and vendor/total unknown")
    if po and total is not None:
        remaining = po["amount"] - po["billed"]
        lines += [f"PO total ${po['amount']:,.2f} · already billed ${po['billed']:,.2f} · open ${remaining:,.2f}"]
        over = total - remaining
        if over <= 0.005:
            after = remaining - total
            lines.append("Within open balance" + (f" → ${after:,.2f} will remain (partial billing)" if after > 0.005 else " → PO fully billed"))
        else:
            pct = over / remaining if remaining > 0.005 else float("inf")
            ps = "100%+ (PO already fully billed)" if pct == float("inf") else f"{pct:.1%}"
            lines.append(f"Exceeds open balance by ${over:,.2f} ({ps}); tolerance auto ≤{AUTO_TOL:.0%}, review ≤{REVIEW_TOL:.0%}")
            if pct <= AUTO_TOL: lines.append("→ inside auto-approve tolerance")
            elif pct <= REVIEW_TOL: run.flag("review", f"Amount is {ps} over the PO balance (${over:,.2f}) — needs approver sign-off",
                                             "a credit note or confirmation of the extra charge")
            else: run.flag("reject", f"Amount exceeds PO open balance by {ps} (${over:,.2f}) — over-billing")
    F["po_matched"] = po["po"] if po else None
    run.out("po", (po["po"] if po else None) or "no PO")
    done("po", n0, lines)

    # 6 duplicates
    run.set("dup", "running"); n0 = n_flags()
    core = lambda n: re.sub(r"\D", "", n or "").lstrip("0")
    prior = [dict(r) for r in c.execute("select * from runs where vendor=? and decision in ('approved','review') and id!=?",
                                        (vendor, run.id))] if vendor else []
    dup = next((p for p in prior if F["invoice_no"] and core(p["inv_no"]) and core(p["inv_no"]) == core(F["invoice_no"])), None)
    near = next((p for p in prior if total is not None and abs((p["total"] or 0) - total) < 0.005 and F.get("date") and
                 json.loads(p["data"] or "{}").get("fields", {}).get("date") == F["date"]), None)
    if dup:
        run.flag("reject", f"Duplicate of previously processed invoice {dup['inv_no']} (${dup['total']:,.2f}) — same vendor, same number after normalising")
        lines = [f"'{F['invoice_no']}' ≡ '{dup['inv_no']}' once prefixes/zeros/punctuation are stripped"]
    elif near:
        run.flag("review", f"Possible duplicate: same vendor, amount and date as {near['inv_no']} under a different number")
        lines = [f"Same amount (${total:,.2f}) and date as {near['inv_no']}"]
    else: lines = [f"Checked {len(prior)} prior invoice(s) for {vendor or 'vendor'}: no match"]
    run.out("dup", "duplicate" if dup else "possible dup" if near else "unique")
    done("dup", n0, lines)

    # 7 arithmetic
    run.set("validate", "running"); n0 = n_flags(); lines = []; label = "skipped"
    if F["items"] and F["subtotal"] is not None:
        sm = sum(i["amount"] for i in F["items"])
        ok = abs(sm - F["subtotal"]) <= MATH_TOL; label = "totals ✓" if ok else "mismatch"
        lines.append(f"Line items sum ${sm:,.2f} vs subtotal ${F['subtotal']:,.2f} {'✓' if ok else '✗'}")
        if not ok: run.flag("review", "Line items do not add up to the subtotal", "a corrected invoice")
    else: lines.append("Line-item check skipped (bundled / no subtotal)")
    if F["subtotal"] is not None and F["tax"] is not None and total is not None:
        ok = abs(F["subtotal"] + F["tax"] - total) <= MATH_TOL
        label = "totals ✓" if ok and label != "mismatch" else "mismatch"
        lines.append(f"Subtotal + tax = ${F['subtotal']+F['tax']:,.2f} vs total ${total:,.2f} {'✓' if ok else '✗'}")
        if not ok: run.flag("review", "Subtotal + tax does not equal the total", "a corrected invoice")
    elif F["tax_embedded"]: lines.append("Tax is embedded in the total — only the total can be checked")
    run.out("validate", label)
    done("validate", n0, lines)
    finish(run, c)


def finish(run, c, skip_rest=False):
    if skip_rest:
        for s in run.stages:
            if s["status"] == "pending": s["status"] = "skip"
    run.set("decide", "running")
    lv = {f["level"] for f in run.flags}
    d = "rejected" if "reject" in lv else "review" if "review" in lv else "approved"
    F = run.fields
    asks = [f["ask"] for f in run.flags if f["ask"]]
    po = F.get("po_matched")
    if d == "approved":
        if po and F.get("total") is not None:
            c.execute("update pos set billed=billed+? where po=?", (F["total"], po))
        summary = f"Approved for payment against {po}" if po else "Approved"
        nxt = "Release to payment run."
    elif d == "review":
        summary = run.flags[0]["text"] if len(run.flags) == 1 else f"{len(run.flags)} issues need a human"
        nxt = "Send to AP reviewer" + (" and request missing info from the vendor." if asks else ".")
    else:
        rej = [f for f in run.flags if f["level"] == "reject"]  # a duplicate explains a PO overrun, so lead with it
        summary = next((f for f in rej if f["text"].startswith("Duplicate")), rej[0])["text"]
        nxt = "Do not pay. Notify vendor / procurement."
    email = None
    if asks and d != "rejected" or (d == "rejected" and asks):
        email = ("Subject: Invoice " + (F.get("invoice_no") or "(no number)") + " — action needed\n\n"
                 f"Hello {F.get('vendor') or 'team'},\n\nWe could not process your invoice yet. Please send:\n" +
                 "\n".join(f"  • {a}" for a in dict.fromkeys(asks)) + "\n\nThanks,\nAccounts Payable")
    run.decision = d
    run.result = {"decision": d, "summary": summary, "next": nxt, "email": email}
    verdict = {"approved": "ok", "review": "warn", "rejected": "fail"}[d]
    run.set("decide", verdict, [f"{d.upper()}: {summary}"] + [("• " + f["text"]) for f in run.flags] + ["→ " + nxt])
    run.status = "done"
    c.execute("update runs set status='done',decision=?,vendor=?,inv_no=?,total=?,po=?,summary=?,data=? where id=?",
              (d, F.get("vendor_matched"), F.get("invoice_no"), F.get("total"), po, summary,
               json.dumps(run.public()), run.id))
    c.commit(); c.close()


def start_run(path, fname):
    c = db()
    rid = c.execute("insert into runs(filename,created,status) values(?,?,'running')", (fname, time.time())).lastrowid
    c.commit(); c.close()
    run = RUNS[rid] = Run(rid, fname)

    def go():
        try: process(run, path)
        except Exception as e:  # never leave a run hanging: mark the failing stage, send to a human
            traceback.print_exc()
            cur = next((x for x in run.stages if x["status"] == "running"), None)
            if cur: cur["status"], cur["lines"] = "fail", [f"Unexpected error: {e}"]
            run.flag("review", f"Unexpected error in '{cur['title'] if cur else 'pipeline'}': {e}")
            try: finish(run, db(), skip_rest=True)
            except Exception:
                traceback.print_exc()
                run.status, run.decision = "done", "review"
                run.result = {"decision": "review", "summary": f"Pipeline error: {e}", "next": "Send to AP reviewer.", "email": None}
                c2 = db(); c2.execute("update runs set status='done',decision='review',summary=?,data=? where id=?",
                                      (run.result["summary"], json.dumps(run.public()), rid)); c2.commit(); c2.close()
    threading.Thread(target=go, daemon=True).start()
    return rid


# ---------- http ----------
def api_runs():
    c = db()
    rows = [dict(r) for r in c.execute("select id,filename,created,status,decision,vendor,inv_no,total,po,summary from runs "
                                       "where seed=0 order by id desc limit 200")]
    c.close(); return rows


def api_state():
    c = db()
    pos = [dict(r) for r in c.execute("select * from pos order by po")]
    c.close(); return {"pos": pos, "vendors": vendors(),
                       "samples": sorted(f for f in os.listdir(SAMPLES) if f.endswith(".pdf"))}


class H(BaseHTTPRequestHandler):
    def send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        try: self._get()
        except Exception as e:
            traceback.print_exc(); self.send(500, {"error": f"server error: {e}"})

    def do_POST(self):
        try: self._post()
        except Exception as e:
            traceback.print_exc(); self.send(500, {"error": f"server error: {e}"})

    def _get(self):
        u = urlparse(self.path); p = u.path
        if p == "/": return self.send(200, open(f"{ROOT}/app/static/index.html", "rb").read(), "text/html; charset=utf-8")
        if p == "/api/state": return self.send(200, api_state())
        if p == "/api/runs": return self.send(200, api_runs())
        m = re.match(r"^/api/runs/(\d+)$", p)
        if m:
            rid = int(m[1])
            if rid in RUNS: return self.send(200, RUNS[rid].public())
            r = db().execute("select data from runs where id=?", (rid,)).fetchone()
            return self.send(200 if r and r[0] else 404, json.loads(r[0]) if r and r[0] else {"error": "not found"})
        m = re.match(r"^/files/(.+\.pdf)$", p)
        if m:
            n = os.path.basename(m[1])
            for d in (SAMPLES, UPLOADS):
                if os.path.exists(f"{d}/{n}"): return self.send(200, open(f"{d}/{n}", "rb").read(), "application/pdf")
        self.send(404, {"error": "not found"})

    def _post(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        if u.path == "/api/reset": init_db(); RUNS.clear(); return self.send(200, {"ok": True})
        if u.path == "/api/run":
            if "sample" in q:
                name = os.path.basename(q["sample"][0]); path = f"{SAMPLES}/{name}"
                if not os.path.exists(path): return self.send(404, {"error": "no such sample"})
            else:
                if not body: return self.send(400, {"error": "The file is empty."})
                if len(body) > 10_000_000: return self.send(413, {"error": "File is larger than 10 MB."})
                name = re.sub(r"[^\w.\-]", "_", self.headers.get("X-Filename", "upload.pdf"))
                if not name.lower().endswith(".pdf"): name += ".pdf"
                name = f"{int(time.time())}_{name}"; path = f"{UPLOADS}/{name}"
                open(path, "wb").write(body)
            return self.send(200, {"id": start_run(path, name)})
        if u.path == "/api/retry":
            r = db().execute("select filename from runs where id=? and seed=0", (int(q.get("id", ["0"])[0]),)).fetchone()
            if r:
                for d in (SAMPLES, UPLOADS):
                    if os.path.exists(f"{d}/{r[0]}"): return self.send(200, {"id": start_run(f"{d}/{r[0]}", r[0])})
            return self.send(404, {"error": "original file is no longer available"})
        self.send(404, {"error": "not found"})

    def log_message(self, *a): pass


if __name__ == "__main__":
    if not os.path.exists(DB): init_db()
    port = int(os.environ.get("PORT", "8765"))
    print(f"http://localhost:{port}")
    # on a host like Render, PORT is set and we must listen on all interfaces
    ThreadingHTTPServer(("0.0.0.0" if os.environ.get("PORT") else "127.0.0.1", port), H).serve_forever()
