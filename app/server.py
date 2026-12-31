"""Invoice -> decision pipeline (13 stages) + tiny HTTP server (stdlib + pypdf). Run: .venv/bin/python app/server.py"""
import csv, datetime, difflib, hashlib, io, json, os, re, sqlite3, sys, threading, time, traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from pypdf import PdfReader

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA, SAMPLES, UPLOADS = f"{ROOT}/data", f"{ROOT}/samples", f"{ROOT}/data/uploads"
DB = f"{DATA}/app.db"
SCHEMA = 3
os.makedirs(UPLOADS, exist_ok=True)
DELAY = float(os.environ.get("STEP_DELAY", "0.6"))  # seconds per stage so a live run is watchable (0 = instant)

# ---- business rules (the only knobs) ----
AUTO_TOL = 0.01      # overage up to 1% of PO open balance: auto-approve
REVIEW_TOL = 0.05    # 1-5%: human review; >5%: reject
MATH_TOL = 0.02      # rounding slack in $ for arithmetic checks
PRICE_TOL = 0.02     # unit price may exceed the PO price by 2% before a line is flagged
TAX_TOL = 0.10       # $ slack when recomputing tax
STALE_DAYS = 180
NEW_VENDOR_DAYS = 90
RISK_MED, RISK_HOLD = 25, 50   # fraud-risk score bands (0-100)
AUTH = [(10_000, "Auto-approve (AP)"), (50_000, "Finance Manager"), (None, "CFO")]  # approval authority matrix by invoice total (USD)
GL = {"PKG": ("5100", "Packaging & consumables"), "FRT": ("5400", "Freight & logistics"), "MKT": ("5600", "Marketing"),
      "CLD": ("5300", "IT & cloud"), "SW": ("5300", "IT & cloud"), "SUP": ("5300", "IT & cloud"), "VT": ("5200", "Tools & equipment"),
      "SVC": ("5500", "Professional services")}

STAGES = [("intake", "Intake"), ("text", "Read & classify"), ("extract", "Field extraction"), ("vendor", "Vendor & bank check"),
          ("po", "PO match"), ("lines", "Line match"), ("grn", "Goods receipt"), ("dup", "Duplicate check"), ("validate", "Math & tax check"),
          ("risk", "Risk scoring"), ("route", "Approval routing"), ("decide", "Decision"), ("post", "Posting & payment")]


# ---------- data ----------
def db():
    c = sqlite3.connect(DB, timeout=10); c.row_factory = sqlite3.Row; return c


def init_db():
    if os.path.exists(DB): os.remove(DB)
    c = db()
    c.executescript("""create table pos(po text primary key, vendor text, amount real, billed real, currency text, cost_center text, buyer text);
    create table po_lines(po text, line int, sku text, descr text, qty real, unit real, tax real, billed_qty real, received_qty real, grn text, primary key(po,line));
    create table runs(id integer primary key autoincrement, filename text, created real, status text, decision text, vendor text, inv_no text,
      total real, po text, summary text, data text, seed int default 0, sha text, risk int, approver text);
    create table audit(id integer primary key autoincrement, run_id int, ts real, actor text, event text, detail text);
    create table journal(id integer primary key autoincrement, run_id int, ts real, entry text, account text, name text, debit real, credit real, memo text);
    create table payments(id integer primary key autoincrement, run_id int, vendor text, inv_no text, amount real, due text, pay_by text, discount real, status text);""")
    for r in csv.DictReader(open(f"{DATA}/pos.csv")):
        c.execute("insert into pos values(?,?,?,?,?,?,?)", (r["po"], r["vendor"], float(r["amount"]), float(r["billed"]), r["currency"], r["cost_center"], r["buyer"]))
    for r in csv.DictReader(open(f"{DATA}/po_lines.csv")):
        c.execute("insert into po_lines values(?,?,?,?,?,?,?,?,?,?)", (r["po"], int(r["line"]), r["sku"], r["desc"], float(r["qty"]), float(r["unit"]),
                                                                       float(r["tax"]), float(r["billed_qty"]), float(r["received_qty"]), r["grn"]))
    for r in csv.DictReader(open(f"{DATA}/history.csv")):
        c.execute("insert into runs(filename,created,status,decision,vendor,inv_no,total,po,summary,data,seed) values('(prior AP record)',?,?,?,?,?,?,?,?,?,1)",
                  (time.time() - 86400 * 30, "done", "approved", r["vendor"], r["invoice_no"], float(r["total"]), r["po"], "Previously approved",
                   json.dumps({"fields": {"date": r["date"]}})))
    c.execute(f"pragma user_version={SCHEMA}"); c.commit(); c.close()


def vendors(): return list(csv.DictReader(open(f"{DATA}/vendors.csv")))
def audit(c, rid, actor, event, detail=""): c.execute("insert into audit(run_id,ts,actor,event,detail) values(?,?,?,?,?)", (rid, time.time(), actor, event, detail))


# ---------- extraction (deterministic; swap for an LLM call if layouts get wilder) ----------
def money(s): return float(s.replace(",", ""))
def usd(x): return f"${x:,.2f}" if x is not None else "— missing"
def digits(s): return re.sub(r"\D", "", s or "")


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


DOC_LABEL = {"invoice": "Tax invoice", "credit_note": "Credit note", "statement": "Statement of account", "unknown": "Unrecognised document"}


def classify(text):
    """What kind of document is this? Looks at the title block only, so boilerplate on later pages can't confuse it."""
    head = "\n".join([l.strip() for l in text.splitlines() if l.strip()][:14])
    if re.search(r"credit\s+(?:note|memo)", head, re.I): return "credit_note"
    if re.search(r"statement\s+of\s+account", head, re.I): return "statement"
    if re.search(r"invoice", head, re.I): return "invoice"
    return "unknown"


ROW_A = re.compile(r"^\d+\s+([A-Z][A-Z0-9\-]{2,})\s+(.+?)\s+(\d+(?:\.\d+)?)\s+([A-Za-z]{2,4})\s+\$?([\d,]+\.\d{2})\s+(\d+(?:\.\d+)?)%\s+\$?([\d,]+\.\d{2})$")
ROW_C = re.compile(r"^\[([A-Z][A-Z0-9\-]{2,})\]\s+(.+?) - (\d+(?:\.\d+)?) x \$([\d,]+\.\d{2}) = \$([\d,]+\.\d{2})$")
ROW_OLD = re.compile(r"^(.+?)\s+(\d+)\s+\$?([\d,]+\.\d{2})\s+\$?([\d,]+\.\d{2})$")


def extract(text):
    cur = "EUR" if re.search(r"€|\bEUR\b", text) else "GBP" if re.search(r"£|\bGBP\b", text) else "INR" if re.search(r"₹|\bINR\b|\bRs\.", text) else "USD"
    text = re.sub(r"[€£₹]|\b(?:USD|EUR|GBP|INR)\s*(?=\d)|\bRs\.?\s*(?=\d)", "$", text)  # amounts parse the same in any currency
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    tot = re.findall(r"(?:Total\s*Due|Amount\s*Due|Total\s*Credit|Grand\s*Total|(?<!Sub)Total(?:\s*\([^)]*\))?)\s*[:\-]?\s*\$?\s*([\d,]+\.\d{2})", text, re.I)
    items = []
    for l in lines:
        if m := ROW_A.match(l): items.append({"sku": m[1], "desc": m[2].strip(), "qty": float(m[3]), "unit": money(m[5]), "tax_pct": float(m[6]), "amount": money(m[7])})
        elif m := ROW_C.match(l): items.append({"sku": m[1], "desc": m[2].strip(), "qty": float(m[3]), "unit": money(m[4]), "tax_pct": None, "amount": money(m[5])})
        elif (m := ROW_OLD.match(l)) and not re.match(r"^(Subtotal|Total|Tax)", l, re.I):
            items.append({"sku": None, "desc": m[1].strip(), "qty": float(m[2]), "unit": money(m[3]), "tax_pct": None, "amount": money(m[4])})
    sub = find([r"^\s*(?:Subtotal|Net)\s*[:\-]?\s*\$?\s*([\d,]+\.\d{2})"], text)
    disc = find([r"^\s*Discount[^:\n]*:\s*-?\s*\$?\s*([\d,]+\.\d{2})"], text)
    ship = find([r"^\s*(?:Shipping|Handling)[^:\n]*:\s*\$?\s*([\d,]+\.\d{2})"], text)
    tax_lines = []
    for lab, amt in re.findall(r"^\s*((?:Tax|GST|VAT|IGST|CGST|SGST)\b[^:\n]*):\s*\$?\s*([\d,]+\.\d{2})", text, re.I | re.M):
        rm = re.search(r"(\d+(?:\.\d+)?)\s*%", lab)
        tax_lines.append((float(rm[1]) if rm else None, money(amt)))
    raw_date = find([r"^\s*(?:Invoice\s*Date|Date\s*of\s*Issue|Issued|Dated|Date)\s*[:\-]?\s*(.+)$"], text)
    due_raw = find([r"^\s*Due\s*Date\s*[:\-]?\s*(.+)$"], text)
    nd = re.search(r"(\d{1,2})[-/.](\d{1,2})[-/.]\d{4}", raw_date or "")
    terms = find([r"^\s*Payment\s*Terms\s*[:\-]\s*(.+)$"], text) or ""
    em = re.search(r"(\d+(?:\.\d+)?)\s*/\s*(\d+)\s*net\s*(\d+)", terms, re.I)
    nm = re.search(r"net\s*(\d+)|(\d+)\s*days", terms, re.I)
    acct = find([r"Account\s*(?:No\.?|Number)\s*[:\-]?\s*(\d[\d ]{7,22}\d)"], text)
    emb = re.search(r"incl\.?\s*(\d+(?:\.\d+)?)%", text, re.I)
    F = {"doc_type": classify("\n".join(lines)),
         "vendor": lines[0] if lines else None,
         "invoice_no": find([r"(?:Invoice|Credit\s*Note|Credit\s*Memo)\s*(?:No\.?|Number|#)\s*[:\-]?\s*(.+)$", r"^Ref\s*[:\-]\s*(.+)$"], text),
         "date": parse_date(raw_date) if raw_date else None, "date_raw": raw_date,
         "date_note": "numeric date read as DD/MM/YYYY" if nd and int(nd[1]) <= 12 and int(nd[2]) <= 12 else None,
         "due_date": parse_date(due_raw) if due_raw else None,
         "terms": terms or None, "net_days": (int(em[3]) if em else int(nm[1] or nm[2]) if nm else None),
         "early_pct": float(em[1]) if em else None, "early_days": int(em[2]) if em else None,
         "currency": cur, "tax_id": find([r"\b(\d{2}[A-Z]{5}\d{4}[A-Z][A-Z\d]Z[A-Z\d])\b"], text),
         "po": find([r"\b(PO-\d{3,})\b"], text), "grn": find([r"\b(GRN-\d{3,})\b"], text), "dn": find([r"\b(DN-\d{3,})\b"], text),
         "bank_acct": digits(acct) or None, "ifsc": find([r"\bIFSC\s*[:\-]?\s*([A-Z]{4}0[A-Z0-9]{6})"], text),
         "bank_name": find([r"^\s*Bank\s*:\s*(.+)$"], text), "beneficiary": find([r"^\s*Beneficiary\s*:\s*(.+)$"], text),
         "bank_change_note": bool(re.search(r"bank(?:ing)?\s+details\s+(?:have\s+)?changed|new\s+bank\s+account|updated\s+bank\s+(?:details|account)", text, re.I)),
         "subtotal": money(sub) if sub else None, "discount": money(disc) if disc else 0.0, "shipping": money(ship) if ship else 0.0,
         "tax": round(sum(a for _, a in tax_lines), 2) if tax_lines else None, "tax_lines": [{"rate": r, "amount": a} for r, a in tax_lines],
         "tax_embedded": bool(emb), "embedded_rate": float(emb[1]) if emb else None,
         "total": money(tot[-1]) if tot else None, "items": items}
    core = [F["vendor"], F["invoice_no"], F["date"], F["po"], F["subtotal"] if F["subtotal"] is not None else F["total"], F["total"], F["items"] or F["tax_embedded"]]
    F["confidence"] = round(100 * sum(bool(x) for x in core) / len(core))
    return F


def norm_name(s): return re.sub(r"\b(pvt|ltd|llc|inc|co|limited)\b|[^a-z0-9 ]", "", (s or "").lower()).strip()


# ---------- pipeline ----------
class Run:
    def __init__(s, rid, fname, delay=None):
        s.id, s.fname, s.created, s.status, s.decision = rid, fname, time.time(), "running", None
        s.delay = DELAY if delay is None else delay
        s.stages = [{"key": k, "title": t, "status": "pending", "lines": [], "out": None} for k, t in STAGES]
        s.fields, s.flags, s.result, s.risk = {}, [], None, []

    def set(s, key, status, lines=None):
        st = next(x for x in s.stages if x["key"] == key)
        st["status"] = status
        if lines is not None: st["lines"] = lines
        if status == "running": time.sleep(s.delay)

    def out(s, key, label): next(x for x in s.stages if x["key"] == key)["out"] = label  # real value shown on the canvas wire
    def flag(s, level, text, ask=None, kind=None): s.flags.append({"level": level, "text": text, "ask": ask, "kind": kind})
    def sig(s, pts, text): s.risk.append({"pts": pts, "text": text})

    def public(s): return {"id": s.id, "filename": s.fname, "status": s.status, "decision": s.decision, "stages": s.stages,
                           "fields": s.fields, "flags": s.flags, "result": s.result}


RUNS = {}


def process(run, path):
    c = db()
    F = run.fields
    n_flags = lambda: len(run.flags)

    def done(key, n0, lines):  # stage status derives from flags raised during it
        new = run.flags[n0:]
        run.set(key, "fail" if any(f["level"] == "reject" for f in new) else "warn" if any(f["level"] == "review" for f in new) else "ok", lines)

    # 1 intake: can we open it at all? fingerprint the file
    run.set("intake", "running")
    raw = open(path, "rb").read()
    F["sha"] = hashlib.sha256(raw).hexdigest()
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
        run.set("intake", "fail", [run.fname, err or "PDF has no pages"]); return finish(run, c, skip_rest=True)
    prod = getattr(pdf.metadata, "producer", None) if pdf.metadata else None
    F["pages"] = npages
    run.set("intake", "ok", [run.fname, f"{len(raw)/1024:.1f} KB · {npages} page(s)", f"SHA-256 {F['sha'][:16]}…" + (f" · producer: {prod}" if prod else "")])

    # 2 text layer + document classification
    run.set("text", "running")
    try: pages = [(p.extract_text() or "") for p in pdf.pages]
    except Exception as e: pages, err = [], f"page parse error: {e}"
    text = "\n".join(pages)
    if len(text.strip()) < 20:
        run.flag("review", "No readable text in the PDF (scanned image or damaged pages)", "Please send a digital (text) PDF, or AP can key it in manually.")
        run.out("text", "no text")
        run.set("text", "warn", [err or "No text layer found: image-only scan", "OCR not enabled → routed to a human instead of guessing"])
        return finish(run, c, skip_rest=True)
    doc = classify(text); F["doc_type"] = doc
    run.out("text", f"{npages}p · {doc.replace('_', ' ')}")
    tl = [f"{len(text):,} characters across {npages} page(s): " + ", ".join(f"p{i+1} {len(p):,}" for i, p in enumerate(pages)), f"Document type: {DOC_LABEL[doc]}"]
    if doc in ("statement", "unknown"):
        what = "a statement of account, not an invoice" if doc == "statement" else "not recognisable as an invoice or credit note"
        run.flag("reject", f"This document is {what} — nothing is payable from it", "the individual invoice PDF(s) you would like paid")
        run.set("text", "fail", tl + ["→ stopped: only invoices and credit notes are processed"]); return finish(run, c, skip_rest=True)
    run.set("text", "ok", tl)

    # 3 extraction + sanity of what was extracted
    run.set("extract", "running"); n0 = n_flags()
    F.update(extract(text)); credit = F["doc_type"] == "credit_note"
    for k in ("invoice_no", "date", "total"):
        if F.get(k): continue
        if k == "date" and F.get("date_raw"): run.flag("review", f"Could not read the invoice date '{F['date_raw']}'", "the invoice date (e.g. 2026-12-18)")
        else:
            label = {"invoice_no": "invoice number", "date": "invoice date", "total": "total amount"}[k]
            run.flag("review", f"Missing {label}", f"the {label}")
    today = datetime.date.today()
    if F.get("date"):
        d = datetime.date.fromisoformat(F["date"])
        if d > today + datetime.timedelta(days=1): run.flag("review", f"Invoice is dated in the future ({F['date']})", "the correct invoice date")
        elif (today - d).days > STALE_DAYS:
            run.flag("review", f"Invoice dated {F['date']} is {(today - d).days} days old (limit {STALE_DAYS}) — stale", "confirmation that this invoice is valid and still unpaid")
    if F.get("currency") != "USD":
        run.flag("review", f"Invoice is in {F['currency']} but POs are in USD — needs manual FX handling", "the invoice in USD, or the agreed exchange rate")
    run.out("extract", f"{len(F['items'])} lines · {F['confidence']}%" if F["items"] else f"{F['confidence']}% conf.")
    lines = [f"Vendor: {F['vendor']}", f"{'Credit note' if credit else 'Invoice'} #: {F['invoice_no'] or '— missing'}",
             f"Date: {F['date'] or '— missing'}" + (f" ({F['date_note']})" if F.get("date_note") else "") + (f" · due {F['due_date']}" if F.get("due_date") else ""),
             f"Terms: {F['terms'] or 'not stated'}" + (f" (early-pay {F['early_pct']:g}% within {F['early_days']} days)" if F.get("early_pct") else ""),
             f"PO ref: {F['po'] or 'none on invoice'}" + (f" · GRN {F['grn']}" if F.get("grn") else "") + (f" · DN {F['dn']}" if F.get("dn") else ""),
             f"Total: {usd(F['total'])}" + (f" ({F['currency']})" if F["currency"] != "USD" else ""),
             (f"{len(F['items'])} line item(s) with SKUs" if F["items"] else "No itemised lines (bundled invoice)") +
             (f" · discount {usd(F['discount'])}" if F["discount"] else "") + (f" · shipping {usd(F['shipping'])}" if F["shipping"] else ""),
             f"Bank on invoice: {F['bank_name'] or '—'} ····{(F['bank_acct'] or '')[-4:] or '—'}" if F.get("bank_acct") else "No bank details on invoice",
             f"Extraction confidence: {F['confidence']}% of core fields found"]
    done("extract", n0, lines)

    # 4 vendor master + bank account verification
    run.set("vendor", "running"); n0 = n_flags()
    best, score = None, 0
    for v in vendors():
        r = difflib.SequenceMatcher(None, norm_name(F["vendor"]), norm_name(v["name"])).ratio()
        if r > score: best, score = v, r
    vendor = best["name"] if best and score >= 0.85 else None
    vi = {}
    if not vendor:
        run.flag("reject", f"'{F['vendor']}' is not in the approved vendor master")
        lines = [f"No match in vendor master (best similarity {score:.0%})", "→ send to vendor onboarding first"]
    elif best["status"] != "approved":
        run.flag("reject", f"{vendor} is on the {best['status']} list — no payments allowed")
        lines = [f"Matched: {vendor}", f"Status: {best['status'].upper()}"]
    else:
        since = datetime.date.fromisoformat(best["since"]); age = (today - since).days
        vi = {"tier": best["tier"], "since": best["since"], "age_days": age, "terms_days": int(best["terms_days"]), "gl": best["gl"],
              "expected_tax": float(best["expected_tax"]), "bank_last4": best["bank_acct"][-4:], "bank": best["bank"]}
        lines = [f"Matched: {vendor} ({score:.0%} name similarity)", f"Status: approved · risk tier {best['tier']} · vendor since {best['since']} ({age} days)"]
        if age < NEW_VENDOR_DAYS: run.sig(15, f"New vendor — onboarded only {age} days ago"); lines.append(f"New vendor (<{NEW_VENDOR_DAYS} days) → extra scrutiny")
        run.sig({"low": 0, "medium": 5, "high": 15}[best["tier"]], f"Vendor risk tier: {best['tier']}")
        if F.get("tax_id") and F["tax_id"].upper() != best["tax_id"].upper():
            run.flag("review", f"Tax ID on invoice ({F['tax_id']}) does not match the vendor master ({best['tax_id']}) — possible payment-fraud signal", "confirmation of your registered tax ID")
            run.sig(40, "Tax ID differs from the vendor master"); lines.append(f"Tax ID MISMATCH: invoice {F['tax_id']} vs master {best['tax_id']}")
        elif F.get("tax_id"): lines.append(f"Tax ID {F['tax_id']} matches the master ✓")
        else: lines.append(f"No tax ID on invoice (master has {best['tax_id']}) — not checked")
        if F.get("bank_acct"):
            if F["bank_acct"] != best["bank_acct"]:
                run.flag("review", f"Bank account on the invoice (····{F['bank_acct'][-4:]}) differs from the account on file (····{best['bank_acct'][-4:]}) — hold payment and verify by phone",
                         "a call-back confirmation of the new bank details, using the phone number on file")
                run.sig(60, "Bank account differs from the account on file"); lines.append(f"BANK MISMATCH: invoice ····{F['bank_acct'][-4:]} vs master ····{best['bank_acct'][-4:]} ({best['bank']})")
            else: lines.append(f"Bank account ····{best['bank_acct'][-4:]} ({best['bank']}) matches the master ✓")
            if F.get("ifsc") and F["ifsc"] != best["ifsc"]: run.sig(15, "IFSC differs from the master"); lines.append(f"IFSC differs: {F['ifsc']} vs {best['ifsc']}")
        else: lines.append(f"No bank details on invoice — payment goes to the account on file (····{best['bank_acct'][-4:]})")
        if F.get("beneficiary") and difflib.SequenceMatcher(None, norm_name(F["beneficiary"]), norm_name(vendor)).ratio() < .7:
            run.flag("review", f"Beneficiary name '{F['beneficiary']}' does not match the vendor '{vendor}'", "an explanation of why the payee differs")
            run.sig(25, "Payee name differs from the vendor"); lines.append(f"Payee '{F['beneficiary']}' ≠ vendor name")
        if F.get("bank_change_note"):
            run.flag("review", "Invoice says the vendor's banking details have changed — classic payment-redirection pattern", "verbal confirmation of the change from a known contact")
            run.sig(20, "Invoice announces changed bank details"); lines.append("Invoice text announces new bank details ⚠")
        if F.get("net_days") is not None and F["net_days"] != vi["terms_days"]:
            run.flag("info", f"Invoice terms Net {F['net_days']} differ from the contract (Net {vi['terms_days']}) — contract terms apply"); lines.append(f"Terms on invoice Net {F['net_days']} vs contract Net {vi['terms_days']} (contract wins)")
    run.out("vendor", (vendor or "no match")[:16])
    done("vendor", n0, lines)
    F["vendor_matched"] = vendor; F["vendor_info"] = vi

    # 5 PO match
    run.set("po", "running"); n0 = n_flags()
    total, po = F.get("total"), None
    pos = [dict(r) for r in c.execute("select * from pos")]
    lines = []
    if F["po"]:
        po = next((p for p in pos if p["po"] == F["po"]), None)
        if not po:
            run.flag("review", f"{F['po']} is not on file", f"the correct PO number (we have no {F['po']})"); lines.append(f"{F['po']} not found in PO register")
        elif vendor and po["vendor"] != vendor:
            run.flag("reject", f"{po['po']} belongs to {po['vendor']}, not {vendor}"); lines.append(f"{po['po']} is registered to a different vendor"); po = None
        else: lines.append(f"Explicit reference {po['po']} → matched · buyer {po['buyer']} · cost centre {po['cost_center']}")
    elif vendor and total is not None:
        cands = [p for p in pos if p["vendor"] == vendor and p["amount"] - p["billed"] > 0.01]
        cands.sort(key=lambda p: abs(p["amount"] - p["billed"] - total))
        lines.append("No PO reference on invoice — trying to infer from vendor + amount")
        if cands and abs(cands[0]["amount"] - cands[0]["billed"] - total) / total <= AUTO_TOL and \
                (len(cands) == 1 or abs(cands[1]["amount"] - cands[1]["billed"] - total) / total > AUTO_TOL):
            c0 = cands[0]
            lines.append(f"Only open PO of {vendor} with a matching balance: {c0['po']} (${c0['amount']-c0['billed']:,.2f} open)")
            run.flag("review", f"No PO on invoice; inferred {c0['po']} by vendor+amount — confirm before paying", "the PO number this invoice relates to")
            run.sig(10, "PO was inferred, not stated on the invoice"); F["po_suggested"] = c0["po"]
        else:
            lines.append("No single PO fits → cannot infer"); run.flag("review", "No PO reference and no unambiguous match", "the PO number this invoice relates to")
    else: run.flag("review", "No PO reference on invoice"); lines.append("No PO reference and vendor/total unknown")
    if po and total is not None and credit:
        lines.append(f"Credit note against {po['po']}: ${po['billed']:,.2f} billed so far")
        if total > po["billed"] + 0.005: run.flag("review", f"Credit of {usd(total)} exceeds the {usd(po['billed'])} billed on {po['po']}", "the original invoice this credit relates to")
    elif po and total is not None:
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
            elif pct <= REVIEW_TOL: run.flag("review", f"Amount is {ps} over the PO balance (${over:,.2f}) — needs approver sign-off", "a credit note or confirmation of the extra charge")
            else: run.flag("reject", f"Amount exceeds PO open balance by {ps} (${over:,.2f}) — over-billing")
    F["po_matched"] = po["po"] if po else None; F["po_rec"] = po
    run.out("po", (po["po"] if po else None) or "no PO")
    done("po", n0, lines)

    # 6 line-level match against the PO's lines (SKU first, description as fallback)
    run.set("lines", "running"); n0 = n_flags(); lines = []; F["line_results"] = []
    pol = [dict(r) for r in c.execute("select * from po_lines where po=? order by line", (po["po"],))] if po else []
    if not po: lines.append("Skipped — no PO to compare against"); lab = "skipped"
    elif not F["items"]: lines.append("Bundled invoice — no line detail to compare with the PO's lines"); lab = "no lines"
    else:
        ok = 0
        for n, it in enumerate(F["items"], 1):
            m = next((p for p in pol if it["sku"] and p["sku"].lower() == it["sku"].lower()), None); how = "SKU"
            if not m:
                sc = [(difflib.SequenceMatcher(None, it["desc"].lower(), p["descr"].lower()).ratio(), p) for p in pol]
                sc = max(sc, key=lambda x: x[0], default=(0, None))
                if sc[0] >= .75: m, how = sc[1], f"description {sc[0]:.0%}"
            res = {"n": n, "sku": it["sku"], "desc": it["desc"], "qty": it["qty"], "unit": it["unit"], "amount": it["amount"], "po_line": m["line"] if m else None, "status": "ok", "note": ""}
            if not m:
                res.update(status="unlisted", note="not on the PO")
                run.flag("review", f"Line {n} '{it['desc']}' ({usd(it['amount'])}) is not on {po['po']}", f"a PO amendment or approval for '{it['desc']}'")
                lines.append(f"Line {n} {it['sku'] or ''} '{it['desc']}': not on {po['po']} ✗")
            else:
                var = (it["unit"] - m["unit"]) / m["unit"] if m["unit"] else 0; remaining = m["qty"] - m["billed_qty"]; bits = [f"matched PO line {m['line']} by {how}"]
                if var > PRICE_TOL:
                    res.update(status="price", note=f"+{var:.1%} vs PO price {usd(m['unit'])}")
                    run.flag("review", f"Line {n} '{it['desc']}': unit price {usd(it['unit'])} is {var:+.1%} above the PO price {usd(m['unit'])}", "a corrected invoice at the PO price, or a signed price amendment"); bits.append(f"price {usd(it['unit'])} vs PO {usd(m['unit'])} ({var:+.1%}) ✗")
                else: bits.append(f"price {usd(it['unit'])} vs PO {usd(m['unit'])} ✓" if abs(var) <= PRICE_TOL else f"price {var:+.1%} below PO (favourable)")
                if not credit and it["qty"] > remaining + 1e-9:
                    res.update(status="qty", note=f"bills {it['qty']:g}, only {remaining:g} open")
                    run.flag("review", f"Line {n} '{it['desc']}': billing {it['qty']:g} units but only {remaining:g} remain open on the PO line", "confirmation of the quantity actually ordered"); bits.append(f"qty {it['qty']:g} > {remaining:g} open ✗")
                else: bits.append(f"qty {it['qty']:g} ≤ {remaining:g} open ✓")
                lines.append(f"Line {n} {it['sku'] or ''}: " + " · ".join(bits))
            ok += res["status"] == "ok"; F["line_results"].append(res)
        lab = f"{ok}/{len(F['items'])} ✓"
    run.out("lines", lab)
    done("lines", n0, lines)

    # 7 goods receipt: three-way match (invoice vs PO vs what was actually received and not yet billed)
    run.set("grn", "running"); n0 = n_flags(); lines = []
    if credit: lines.append("Credit note — no receipt needed"); lab = "n/a"
    elif not po or not F["line_results"]: lines.append("Skipped — needs a PO and itemised lines"); lab = "skipped"
    else:
        short = 0; pmap = {p["line"]: p for p in pol}
        for r in F["line_results"]:
            if r["po_line"] is None: continue
            p = pmap[r["po_line"]]; avail = p["received_qty"] - p["billed_qty"]
            if r["qty"] > avail + 1e-9:
                short += 1; r["grn_short"] = round(r["qty"] - avail, 4)
                run.flag("review", f"Three-way mismatch on line {r['n']} '{r['desc']}': invoiced {r['qty']:g}, only {avail:g} received and not yet billed ({p['grn']})", "proof of delivery for the remaining units, or a corrected invoice")
                lines.append(f"Line {r['n']}: invoiced {r['qty']:g} vs received {p['received_qty']:g} − already billed {p['billed_qty']:g} = {avail:g} available ✗ ({r['qty']-avail:g} short)")
            else: lines.append(f"Line {r['n']}: invoiced {r['qty']:g} ≤ {avail:g} received & unbilled ({p['grn']}) ✓")
        if F.get("grn") and not any(p["grn"] == F["grn"] for p in pol): lines.append(f"Invoice cites {F['grn']}, which is not a receipt on this PO")
        lab = "3-way ✓" if not short else f"{short} line(s) short"
    run.out("grn", lab)
    done("grn", n0, lines)

    # 8 duplicates: file fingerprint, normalised number, and amount+date
    run.set("dup", "running"); n0 = n_flags()
    core = lambda n: re.sub(r"\D", "", n or "").lstrip("0")
    prior = [dict(r) for r in c.execute("select * from runs where vendor=? and decision in ('approved','review') and id!=?", (vendor, run.id))] if vendor else []
    same_file = c.execute("select id,inv_no from runs where sha=? and id!=? and decision in ('approved','review')", (F["sha"], run.id)).fetchone()
    dup = next((p for p in prior if F["invoice_no"] and core(p["inv_no"]) and core(p["inv_no"]) == core(F["invoice_no"])), None)
    near = next((p for p in prior if total is not None and abs((p["total"] or 0) - total) < 0.005 and F.get("date") and
                 json.loads(p["data"] or "{}").get("fields", {}).get("date") == F["date"]), None)
    lines = [f"Fingerprint SHA-256 {F['sha'][:12]}… — " + (f"identical file already processed as run #{same_file['id']}" if same_file else "file not seen before")]
    if same_file: run.flag("reject", f"This exact file was already processed (run #{same_file['id']}) — duplicate submission")
    if dup:
        run.flag("reject", f"Duplicate of previously processed invoice {dup['inv_no']} (${dup['total']:,.2f}) — same vendor, same number after normalising")
        lines.append(f"'{F['invoice_no']}' ≡ '{dup['inv_no']}' once prefixes/zeros/punctuation are stripped")
    elif near:
        run.flag("review", f"Possible duplicate: same vendor, amount and date as {near['inv_no']} under a different number"); lines.append(f"Same amount (${total:,.2f}) and date as {near['inv_no']}")
    else: lines.append(f"Checked {len(prior)} prior invoice(s) for {vendor or 'vendor'} by number and by amount+date: no match")
    run.out("dup", "same file" if same_file else "duplicate" if dup else "possible dup" if near else "unique")
    done("dup", n0, lines)

    # 9 arithmetic and tax: line extensions, sums, tax recompute, tax rate vs vendor registration, due date vs terms
    run.set("validate", "running"); n0 = n_flags(); lines = []; label = "skipped"; bad_math = False
    items, sub, tax, disc, ship = F["items"], F["subtotal"], F["tax"], F["discount"], F["shipping"]
    if items:
        wrong = [(n, it) for n, it in enumerate(items, 1) if abs(it["qty"] * it["unit"] - it["amount"]) > MATH_TOL]
        for n, it in wrong:
            run.flag("review", f"Line {n} '{it['desc']}': {it['qty']:g} × {usd(it['unit'])} = {usd(it['qty']*it['unit'])}, but the invoice charges {usd(it['amount'])} ({usd(it['amount']-it['qty']*it['unit'])} over)", "a corrected invoice")
            lines.append(f"Line {n}: {it['qty']:g} × {usd(it['unit'])} = {usd(it['qty']*it['unit'])} ≠ {usd(it['amount'])} ✗")
        if not wrong: lines.append(f"All {len(items)} line extensions (qty × unit price) check ✓")
        bad_math |= bool(wrong); label = "mismatch" if wrong else "totals ✓"
    if items and sub is not None:
        sm = sum(i["amount"] for i in items); ok = abs(sm - sub) <= MATH_TOL
        lines.append(f"Line items sum {usd(sm)} vs subtotal {usd(sub)} {'✓' if ok else '✗'}")
        if not ok: run.flag("review", "Line items do not add up to the subtotal", "a corrected invoice"); bad_math = True
        if items and tax is not None and all(i["tax_pct"] is not None for i in items):
            ratio = 1 - (disc / sub if sub else 0); exp = round(sum(i["amount"] * ratio * i["tax_pct"] / 100 for i in items), 2)
            okt = abs(exp - tax) <= TAX_TOL; lines.append(f"Tax recomputed from line rates {usd(exp)} vs printed {usd(tax)} {'✓' if okt else '✗'}")
            if not okt: run.flag("review", f"Printed tax {usd(tax)} does not match the tax recomputed from line rates ({usd(exp)})", "a corrected invoice"); bad_math = True
    if sub is not None and tax is not None and total is not None:
        exp = sub - disc + ship + tax; ok = abs(exp - total) <= MATH_TOL
        lines.append(f"Subtotal {usd(sub)}" + (f" − discount {usd(disc)}" if disc else "") + (f" + shipping {usd(ship)}" if ship else "") + f" + tax {usd(tax)} = {usd(exp)} vs total {usd(total)} {'✓' if ok else '✗'}")
        if not ok: run.flag("review", "Subtotal + tax does not equal the total", "a corrected invoice"); bad_math = True
        label = "mismatch" if bad_math else "totals ✓"
    elif F["tax_embedded"]: lines.append(f"Tax ({F['embedded_rate']:g}%) is embedded in the total — only the total can be checked"); label = label if label != "skipped" else "embedded tax"
    if not lines: lines.append("Nothing to check arithmetically")
    rates = {i["tax_pct"] for i in items if i["tax_pct"] is not None} | {t["rate"] for t in F["tax_lines"] if t["rate"] is not None} | ({F["embedded_rate"]} if F["embedded_rate"] else set())
    if vi and rates:
        exp_rate = vi["expected_tax"]; off = [r for r in rates if abs(r - exp_rate) > 0.01 and not (exp_rate == 0 and r == 0)]
        if off: run.flag("review", f"Tax rate {off[0]:g}% differs from the {exp_rate:g}% this vendor is registered at", "confirmation of the correct tax treatment"); lines.append(f"Tax rate {off[0]:g}% ≠ registered {exp_rate:g}% ✗")
        else: lines.append(f"Tax rate {', '.join(f'{r:g}%' for r in sorted(rates))} matches the vendor's registration ✓")
    if F.get("date") and F.get("due_date") and vi:
        dd = (datetime.date.fromisoformat(F["due_date"]) - datetime.date.fromisoformat(F["date"])).days
        lines.append(f"Due date is {dd} days after invoice date" + (" ✓" if dd == vi["terms_days"] else f" (contract Net {vi['terms_days']})"))
    run.out("validate", label)
    done("validate", n0, lines)

    # 10 fraud-risk score from every signal collected so far
    run.set("risk", "running"); n0 = n_flags()
    if total is not None:
        lim = AUTH[0][0]
        if lim * 0.95 <= total < lim: run.sig(20, f"Amount {usd(total)} sits just under the {usd(lim)} auto-approval limit")
        if total >= 1000 and abs(total - round(total)) < .005 and round(total) % 50 == 0: run.sig(5, "Round-number amount")
    if F.get("date") and datetime.date.fromisoformat(F["date"]).weekday() >= 5: run.sig(5, "Invoice dated on a weekend")
    if vendor and not c.execute("select 1 from runs where vendor=? and decision='approved' and id!=?", (vendor, run.id)).fetchone(): run.sig(5, "First invoice from this vendor")
    nrev = sum(f["level"] == "review" for f in run.flags)
    if nrev: run.sig(min(20, 5 * nrev), f"{nrev} open exception(s) on this invoice")
    score = min(100, sum(s["pts"] for s in run.risk)); band = "high" if score >= RISK_HOLD else "medium" if score >= RISK_MED else "low"
    F["risk"] = {"score": score, "band": band, "signals": [s for s in run.risk if s["pts"]]}
    lines = [f"Risk score {score}/100 → {band.upper()}"] + [f"+{s['pts']}  {s['text']}" for s in F["risk"]["signals"]] + ([] if F["risk"]["signals"] else ["No risk signals"])
    if band == "high":
        run.flag("review", f"High fraud-risk score ({score}/100) — hold payment until the signals above are cleared", "a call-back verification on a known phone number")
        lines.append("→ payment held for a person to verify")
    run.out("risk", f"{score}/100 {band}")
    done("risk", n0, lines)

    # 11 approval routing (authority matrix), GL coding and payment scheduling
    run.set("route", "running"); n0 = n_flags(); lines = []
    amt = abs(total or 0); level = next(i for i, (lim, _) in enumerate(AUTH) if lim is None or amt <= lim); why = f"{usd(amt)} ≤ {usd(AUTH[0][0])} AP limit" if level == 0 else f"{usd(amt)} exceeds the {usd(AUTH[level-1][0])} limit"
    if band == "medium" and level < 1: level, why = 1, f"medium risk score ({score}) escalates approval one level"
    role = AUTH[level][1]; F["route"] = {"role": role, "level": level, "reason": why}
    lines.append(f"Authority matrix: ≤{usd(AUTH[0][0])} auto · ≤{usd(AUTH[1][0])} Finance Manager · above → CFO")
    lines.append(f"Approver: {role} ({why})")
    if level > 0: run.flag("review", f"Needs {role} approval — {why}", kind="approval")
    coding, byg = [], {}
    for it in (F["items"] or []):
        pre = (it["sku"] or "").split("-")[0]; g = GL.get(pre) or (vi.get("gl"), "Vendor default")
        byg.setdefault((g[0], g[1]), 0); byg[(g[0], g[1])] += it["amount"]
    if not byg and total is not None:
        base = sub if sub is not None else round(total / (1 + (F["embedded_rate"] or 0) / 100), 2)
        byg[(vi.get("gl", "5500"), "Vendor default")] = base
    cc = (F["po_rec"] or {}).get("cost_center", "UNASSIGNED")
    for (g, nm), a in byg.items(): coding.append({"gl": g, "name": nm, "cost_center": cc, "amount": round(a, 2)})
    F["coding"] = coding; lines += [f"GL {x['gl']} {x['name']} · {x['cost_center']} · {usd(x['amount'])}" for x in coding]
    pay = {}
    if F.get("date") and vi:
        d0 = datetime.date.fromisoformat(F["date"]); due = d0 + datetime.timedelta(days=vi["terms_days"]); pay = {"due": due.isoformat(), "pay_by": due.isoformat(), "discount": 0.0}
        if F.get("early_pct") and total and not credit:
            eb = d0 + datetime.timedelta(days=F["early_days"]); pay.update(pay_by=eb.isoformat(), discount=round(total * F["early_pct"] / 100, 2), early_by=eb.isoformat())
            lines.append(f"Early-pay terms {F['early_pct']:g}/{F['early_days']}: pay by {eb.isoformat()} to save {usd(pay['discount'])}")
        lines.append(f"Payment due {pay['due']} (contract Net {vi['terms_days']})")
    F["payment"] = pay
    run.out("route", {0: "auto", 1: "Fin. Manager", 2: "CFO"}[level]); done("route", n0, lines)
    F["amount_label"] = usd(total)
    finish(run, c)


def apply_posting(c, rid, F, label, actor="agent"):
    """Post an approved document: journal entry, PO + PO-line balances, payment schedule. Shared by auto-approval and human approval."""
    sign = -1 if F.get("doc_type") == "credit_note" else 1
    total = F.get("total") or 0
    c.execute("update pos set billed=billed+? where po=?", (sign * total, F.get("po_matched")))
    for r in F.get("line_results") or []:
        if r.get("po_line") is not None: c.execute("update po_lines set billed_qty=billed_qty+? where po=? and line=?", (sign * r["qty"], F["po_matched"], r["po_line"]))
    je = f"JE-{rid:04d}"; rows = []
    memo = f"{label} · {F.get('vendor_matched')} · {F.get('po_matched') or 'no PO'}"
    net = sum(x["amount"] for x in F.get("coding") or [])
    for x in F.get("coding") or []: rows.append((x["gl"], f"{x['name']} ({x['cost_center']})", x["amount"], 0))
    if F.get("shipping"): rows.append(("5410", "Freight-in", F["shipping"], 0))
    tax = F.get("tax") if F.get("tax") is not None else round(total - (net - (F.get("discount") or 0) + (F.get("shipping") or 0)), 2)
    if tax: rows.append(("1400", "Input tax credit", tax, 0))
    if F.get("discount"): rows.append(("5900", "Purchase discounts", 0, F["discount"]))
    rows.append(("2000", "Accounts payable — " + (F.get("vendor_matched") or "vendor"), 0, total))
    diff = round(sum(r[2] for r in rows) - sum(r[3] for r in rows), 2)
    if abs(diff) >= 0.005: rows.append(("9999", "Rounding", 0, diff) if diff > 0 else ("9999", "Rounding", -diff, 0))
    out = []
    for acct, nm, dr, cr in rows:
        if sign < 0: dr, cr = cr, dr
        c.execute("insert into journal(run_id,ts,entry,account,name,debit,credit,memo) values(?,?,?,?,?,?,?,?)", (rid, time.time(), je, acct, nm, round(dr, 2), round(cr, 2), memo))
        out.append({"account": acct, "name": nm, "debit": round(dr, 2), "credit": round(cr, 2)})
    p = F.get("payment") or {}
    if sign > 0 and p: c.execute("insert into payments(run_id,vendor,inv_no,amount,due,pay_by,discount,status) values(?,?,?,?,?,?,?,'scheduled')",
                                 (rid, F.get("vendor_matched"), F.get("invoice_no"), total, p.get("due"), p.get("pay_by"), p.get("discount") or 0))
    audit(c, rid, actor, f"Posted {je}", f"{len(out)} journal lines · {usd(total)}" + (" · scheduled for payment" if sign > 0 and p else " · credit applied"))
    return je, out


def post_lines(je, jl, F):
    lines = [f"{je}: " + " · ".join(f"{'Dr' if r['debit'] else 'Cr'} {r['account']} {usd(r['debit'] or r['credit'])}" for r in jl)]
    p = F.get("payment") or {}
    if p: lines.append(f"Payment scheduled for {p['pay_by']}" + (f" (captures {usd(p['discount'])} early-pay discount)" if p.get("discount") else ""))
    if F.get("doc_type") == "credit_note": lines = [f"{je}: credit posted — PO and vendor balance reduced", "Applied against the next payment run"]
    return lines


def finish(run, c, skip_rest=False):
    if skip_rest:
        for s in run.stages:
            if s["status"] == "pending" and s["key"] not in ("decide", "post"): s["status"] = "skip"
    run.set("decide", "running")
    F = run.fields
    lv = {f["level"] for f in run.flags}
    d = "rejected" if "reject" in lv else "review" if "review" in lv else "approved"
    asks = [f["ask"] for f in run.flags if f["ask"]]
    po = F.get("po_matched"); rev = [f for f in run.flags if f["level"] == "review"]; role = (F.get("route") or {}).get("role")
    if d == "approved":
        summary = f"Approved for payment against {po}" if po else "Approved"; nxt = "Posted to the ledger and scheduled for payment."
    elif d == "review":
        if rev and all(f.get("kind") == "approval" for f in rev): summary, nxt = f"Awaiting {role} sign-off — {F['amount_label']} is above the auto-approval limit", f"Route to {role} for approval."
        else:
            summary = rev[0]["text"] if len(rev) == 1 else f"{len(rev)} issues need a human"
            nxt = "Send to AP reviewer" + (" and request missing info from the vendor." if asks else ".") + (f" Then {role} sign-off." if role and role != AUTH[0][1] else "")
    else:
        rej = [f for f in run.flags if f["level"] == "reject"]  # a duplicate explains a PO overrun, so lead with it
        summary = next((f for f in rej if f["text"].startswith(("Duplicate", "This exact file"))), rej[0])["text"]; nxt = "Do not pay. Notify vendor / procurement."
    email = None
    if asks:
        email = ("Subject: " + ("Credit note " if F.get("doc_type") == "credit_note" else "Invoice ") + (F.get("invoice_no") or "(no number)") + " — action needed\n\n"
                 f"Hello {F.get('vendor') or 'team'},\n\nWe could not process your document yet. Please send:\n" +
                 "\n".join(f"  • {a}" for a in dict.fromkeys(asks)) + "\n\nThanks,\nAccounts Payable")
    run.decision = d
    run.result = {"decision": d, "summary": summary, "next": nxt, "email": email, "approver": role if d == "review" else None}
    run.set("decide", {"approved": "ok", "review": "warn", "rejected": "fail"}[d],
            [f"{d.upper()}: {summary}"] + [("• " + f["text"]) for f in run.flags if f["level"] != "info"] + ["→ " + nxt])
    # posting / parking
    run.set("post", "running")
    if d == "approved":
        je, jl = apply_posting(c, run.id, F, F.get("invoice_no") or run.fname); F["journal"] = jl; F["je"] = je
        run.out("post", je); run.set("post", "ok", post_lines(je, jl, F))
    elif d == "review":
        run.out("post", "queued"); audit(c, run.id, "agent", "Parked in exception queue", summary)
        run.set("post", "warn", [f"Parked in the exception queue → assigned to {role if role and role != AUTH[0][1] else 'AP reviewer'}", "No ledger posting until a person approves", "Approve or reject from the Result tab"])
    else:
        run.out("post", "blocked"); run.set("post", "fail", ["Blocked — nothing posted to the ledger", "Vendor to be notified"])
    audit(c, run.id, "agent", f"Decision: {d.upper()}", summary)
    run.status = "done"
    c.execute("update runs set status='done',decision=?,vendor=?,inv_no=?,total=?,po=?,summary=?,data=?,sha=?,risk=?,approver=? where id=?",
              (d, F.get("vendor_matched"), F.get("invoice_no"), F.get("total"), po, summary, json.dumps(run.public()), F.get("sha"),
               (F.get("risk") or {}).get("score"), run.result["approver"], run.id))
    c.commit(); c.close()


def human_decide(rid, action, note):
    """A person resolves a parked run. Approve posts it to the ledger; reject closes it. Everything is audited."""
    c = db(); r = c.execute("select * from runs where id=? and seed=0", (rid,)).fetchone()
    if not r or r["decision"] != "review":
        c.close(); return 409, {"error": "Only runs that are waiting for review can be approved or rejected."}
    data = json.loads(r["data"]); F = data["fields"]; actor = "AP reviewer (you)"; note = (note or "").strip()[:300]
    st = {s["key"]: s for s in data["stages"]}
    if action == "approve":
        je, jl = apply_posting(c, rid, F, F.get("invoice_no") or r["filename"], actor); F["journal"] = jl; F["je"] = je
        summary = f"Approved by a person{': ' + note if note else ''} — released to payment"
        st["decide"].update(status="ok", lines=[f"APPROVED (human override of the agent's review): {note or 'no comment'}"] + st["decide"]["lines"][1:])
        st["post"].update(status="ok", out=je, lines=post_lines(je, jl, F)); dec = "approved"
    else:
        summary = f"Rejected by a person{': ' + note if note else ''}"
        st["decide"].update(status="fail", lines=[f"REJECTED by a person: {note or 'no comment'}"] + st["decide"]["lines"][1:])
        st["post"].update(status="fail", out="blocked", lines=["Closed — nothing posted to the ledger"]); dec = "rejected"
    data["decision"] = dec; data["result"].update(decision=dec, summary=summary, next="Released to payment run." if dec == "approved" else "Do not pay. Notify vendor.", approver=None)
    audit(c, rid, actor, f"{dec.capitalize()} (manual)", note or "no comment")
    c.execute("update runs set decision=?,summary=?,data=?,approver=null where id=?", (dec, summary, json.dumps(data), rid)); c.commit(); c.close()
    RUNS.pop(rid, None)
    return 200, {"ok": True, "decision": dec}


def start_run(path, fname, fast=False):
    c = db()
    rid = c.execute("insert into runs(filename,created,status) values(?,?,'running')", (fname, time.time())).lastrowid
    audit(c, rid, "system", "Received", fname); c.commit(); c.close()
    run = RUNS[rid] = Run(rid, fname, 0.1 if fast else None)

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
                run.result = {"decision": "review", "summary": f"Pipeline error: {e}", "next": "Send to AP reviewer.", "email": None, "approver": None}
                c2 = db(); c2.execute("update runs set status='done',decision='review',summary=?,data=? where id=?", (run.result["summary"], json.dumps(run.public()), rid)); c2.commit(); c2.close()
    threading.Thread(target=go, daemon=True).start()
    return rid


# ---------- http ----------
def api_runs():
    c = db()
    rows = [dict(r) for r in c.execute("select id,filename,created,status,decision,vendor,inv_no,total,po,summary,risk,approver,"
                                       "(select count(*) from audit a where a.run_id=runs.id and a.event like '%(manual)') as manual "
                                       "from runs where seed=0 order by id desc limit 200")]
    c.close(); return rows


def api_state():
    c = db()
    pos = [dict(r) for r in c.execute("select * from pos order by po")]
    for p in pos: p["lines"] = [dict(r) for r in c.execute("select * from po_lines where po=? order by line", (p["po"],))]
    pay = [dict(r) for r in c.execute("select * from payments order by pay_by limit 50")]
    c.close(); return {"pos": pos, "vendors": vendors(), "payments": pay, "samples": sorted(f for f in os.listdir(SAMPLES) if f.endswith(".pdf"))}


def run_payload(rid):
    if rid in RUNS: j = RUNS[rid].public()
    else:
        r = db().execute("select data from runs where id=?", (rid,)).fetchone()
        if not (r and r[0]): return None
        j = json.loads(r[0])
    c = db()
    j["audit"] = [dict(r) for r in c.execute("select ts,actor,event,detail from audit where run_id=? order by id", (rid,))]
    c.close(); return j


class H(BaseHTTPRequestHandler):
    def send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        try: self._get()
        except Exception as e: traceback.print_exc(); self.send(500, {"error": f"server error: {e}"})

    def do_POST(self):
        try: self._post()
        except Exception as e: traceback.print_exc(); self.send(500, {"error": f"server error: {e}"})

    def _get(self):
        u = urlparse(self.path); p = u.path
        if p == "/": return self.send(200, open(f"{ROOT}/app/static/index.html", "rb").read(), "text/html; charset=utf-8")
        if p == "/api/state": return self.send(200, api_state())
        if p == "/api/runs": return self.send(200, api_runs())
        m = re.match(r"^/api/runs/(\d+)$", p)
        if m:
            j = run_payload(int(m[1])); return self.send(200 if j else 404, j or {"error": "not found"})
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
        if u.path == "/api/decide":
            try: j = json.loads(body or b"{}")
            except ValueError: return self.send(400, {"error": "Bad request."})
            if j.get("action") not in ("approve", "reject"): return self.send(400, {"error": "action must be approve or reject"})
            code, out = human_decide(int(j.get("id", 0)), j["action"], j.get("note")); return self.send(code, out)
        if u.path == "/api/run":
            fast = q.get("fast", ["0"])[0] == "1"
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
            return self.send(200, {"id": start_run(path, name, fast)})
        if u.path == "/api/retry":
            r = db().execute("select filename from runs where id=? and seed=0", (int(q.get("id", ["0"])[0]),)).fetchone()
            if r:
                for d in (SAMPLES, UPLOADS):
                    if os.path.exists(f"{d}/{r[0]}"): return self.send(200, {"id": start_run(f"{d}/{r[0]}", r[0])})
            return self.send(404, {"error": "original file is no longer available"})
        self.send(404, {"error": "not found"})

    def log_message(self, *a): pass


if __name__ == "__main__":
    try:  # regenerate the sample invoices so their dates are always "recent"
        sys.path.insert(0, os.path.dirname(__file__)); import gen_samples  # noqa: F401
    except Exception as e: print("sample generation skipped:", e)
    c0 = sqlite3.connect(DB) if os.path.exists(DB) else None
    if not c0 or c0.execute("pragma user_version").fetchone()[0] != SCHEMA:
        if c0: c0.close()
        init_db()
    port = int(os.environ.get("PORT", "8765"))
    print(f"http://localhost:{port}")
    # on a host like Render, PORT is set and we must listen on all interfaces
    ThreadingHTTPServer(("0.0.0.0" if os.environ.get("PORT") else "127.0.0.1", port), H).serve_forever()
