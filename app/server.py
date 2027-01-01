"""Invoice -> decision pipeline (13 stages) + tiny HTTP server (stdlib + pypdf). Run: .venv/bin/python app/server.py"""
import csv, datetime, difflib, hashlib, html as _html, io, json, os, re, sqlite3, sys, threading, time, traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from pypdf import PdfReader

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA, SAMPLES, UPLOADS = f"{ROOT}/data", f"{ROOT}/samples", f"{ROOT}/data/uploads"
DB = f"{DATA}/app.db"
SCHEMA = 5
os.makedirs(UPLOADS, exist_ok=True)
DELAY = float(os.environ.get("STEP_DELAY", "1.6"))  # seconds each stage stays "running" so a live run is watchable (0 = instant)

# ---- business rules (the only knobs) ----
MATH_TOL = 0.02      # rounding slack in $ for arithmetic checks (arithmetic noise, not policy)
TAX_TOL = 0.10       # $ slack when recomputing tax
# Everything an administrator may change lives in the policy. Each change is saved as a new immutable version and every decision records the version it ran under.
DEFAULT_POLICY = {"auto_tol": 0.01,      # overage up to 1% of the PO open balance: auto-approve
                  "review_tol": 0.05,    # 1-5%: human review; above: reject
                  "price_tol": 0.02,     # unit price may exceed the PO price by 2% before a line is flagged
                  "min_conf": 80,        # minimum mean extraction confidence (%)
                  "dup_mode": "normal",  # strict: same vendor+amount | normal: +same date | relaxed: invoice number / file only
                  "allowed_tiers": ["low", "medium", "high"],  # vendor risk tiers that may be processed straight through
                  "require_grn": True,   # three-way match: short goods receipts send the invoice to review
                  "auto_limit": 10000.0, "mgr_limit": 50000.0,  # approval authority matrix (USD): AP auto / Finance Manager / CFO above
                  "stale_days": 180, "new_vendor_days": 90, "risk_med": 25, "risk_hold": 50}
POLICY_LABELS = {"auto_tol": "Auto-approve tolerance", "review_tol": "Review tolerance", "price_tol": "Unit-price tolerance", "min_conf": "Min. extraction confidence",
                 "dup_mode": "Duplicate strictness", "allowed_tiers": "Eligible vendor tiers", "require_grn": "Goods receipt required", "auto_limit": "Auto-approval limit",
                 "mgr_limit": "Finance Manager limit", "stale_days": "Stale after (days)", "new_vendor_days": "New-vendor window (days)", "risk_med": "Risk: escalate at", "risk_hold": "Risk: hold at"}
GL = {"PKG": ("5100", "Packaging & consumables"), "FRT": ("5400", "Freight & logistics"), "MKT": ("5600", "Marketing"),
      "CLD": ("5300", "IT & cloud"), "SW": ("5300", "IT & cloud"), "SUP": ("5300", "IT & cloud"), "VT": ("5200", "Tools & equipment"),
      "SVC": ("5500", "Professional services")}

STAGES = [("intake", "Document received"), ("text", "PDF processing"), ("extract", "Information extraction"), ("validate", "Validation"), ("vendor", "Vendor verification"),
          ("po", "PO matching"), ("lines", "Financial reconciliation"), ("grn", "Goods receipt"), ("dup", "Duplicate detection"), ("risk", "Risk analysis"),
          ("route", "Approval routing"), ("decide", "Decision engine"), ("post", "Decision & posting")]


# ---------- data ----------
def db():
    c = sqlite3.connect(DB, timeout=10); c.row_factory = sqlite3.Row; return c


def init_db():
    if os.path.exists(DB): os.remove(DB)
    c = db()
    c.executescript("""create table pos(po text primary key, vendor text, amount real, billed real, currency text, cost_center text, buyer text);
    create table po_lines(po text, line int, sku text, descr text, qty real, unit real, tax real, billed_qty real, received_qty real, grn text, primary key(po,line));
    create table runs(id integer primary key autoincrement, filename text, created real, status text, decision text, vendor text, inv_no text,
      total real, po text, summary text, data text, seed int default 0, sha text, risk int, approver text, policy_version int, dur real, replay_of int, assignee text);
    create table audit(id integer primary key autoincrement, run_id int, ts real, actor text, event text, detail text);
    create table journal(id integer primary key autoincrement, run_id int, ts real, entry text, account text, name text, debit real, credit real, memo text);
    create table payments(id integer primary key autoincrement, run_id int, vendor text, inv_no text, amount real, due text, pay_by text, discount real, status text);
    create table policies(version integer primary key, created real, author text, note text, data text);""")
    c.execute("insert into policies values(1,?,?,?,?)", (time.time(), "system", "Initial policy", json.dumps(DEFAULT_POLICY)))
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


# ---------- policy ----------
def get_policy(c, version=None):
    r = c.execute("select * from policies where version=?", (version,)).fetchone() if version else c.execute("select * from policies order by version desc limit 1").fetchone()
    return {"version": r["version"], "values": json.loads(r["data"]), "created": r["created"], "author": r["author"], "note": r["note"]} if r else None


def clean_policy(j):
    """Validate a submitted policy -> (values, error)."""
    v = {}
    try:
        for k in ("auto_tol", "review_tol", "price_tol"): v[k] = float(j[k])
        for k in ("min_conf", "stale_days", "new_vendor_days", "risk_med", "risk_hold"): v[k] = int(j[k])
        for k in ("auto_limit", "mgr_limit"): v[k] = float(j[k])
        v["dup_mode"], v["require_grn"] = j["dup_mode"], bool(j["require_grn"])
        v["allowed_tiers"] = [t for t in ("low", "medium", "high") if t in (j["allowed_tiers"] or [])]
    except (KeyError, TypeError, ValueError): return None, "Some policy fields are missing or not numbers."
    if v["dup_mode"] not in ("strict", "normal", "relaxed"): return None, "Duplicate strictness must be strict, normal or relaxed."
    if not v["allowed_tiers"]: return None, "At least one vendor tier must be eligible."
    if not (0 <= v["auto_tol"] <= v["review_tol"] <= 0.5): return None, "Tolerances must satisfy 0 ≤ auto ≤ review ≤ 50%."
    if not 0 <= v["price_tol"] <= 0.25: return None, "Unit-price tolerance must be between 0% and 25%."
    if not 0 <= v["min_conf"] <= 100: return None, "Minimum extraction confidence must be 0–100."
    if not (0 <= v["auto_limit"] <= v["mgr_limit"] <= 1e9): return None, "Limits must satisfy 0 ≤ auto-approval ≤ Finance Manager limit."
    if not (1 <= v["stale_days"] <= 1000 and 0 <= v["new_vendor_days"] <= 1000): return None, "Day counts are out of range."
    if not 0 <= v["risk_med"] <= v["risk_hold"] <= 100: return None, "Risk thresholds must satisfy 0 ≤ escalate ≤ hold ≤ 100."
    return v, None


def api_policy():
    c = db(); used = dict(c.execute("select policy_version, count(*) from runs where seed=0 group by 1").fetchall())
    vs = [{"version": r["version"], "created": r["created"], "author": r["author"], "note": r["note"], "values": json.loads(r["data"]), "runs": used.get(r["version"], 0)}
          for r in c.execute("select * from policies order by version desc")]
    c.close(); return {"active": vs[0], "versions": vs, "labels": POLICY_LABELS, "defaults": DEFAULT_POLICY}


def save_policy(j):
    v, err = clean_policy(j or {})
    if err: return 400, {"error": err}
    c = db(); cur = get_policy(c)
    if cur["values"] == v: c.close(); return 409, {"error": "Nothing changed — the active policy already has these values."}
    note = str((j or {}).get("note") or "").strip()[:200] or "Policy updated"
    n = c.execute("insert into policies(created,author,note,data) values(?,?,?,?)", (time.time(), "AP admin (you)", note, json.dumps(v))).lastrowid
    c.commit(); c.close(); return 200, {"ok": True, "version": n}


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
ROW_SAP = re.compile(r"^\d{1,3}\s+([A-Z][A-Z0-9\-]{2,})\s+(.+?)\s+(\d[\d,]*(?:\.\d+)?)\s+([A-Za-z]{2,4})\s+\$?([\d,]+\.\d{2})\s+\$?([\d,]+\.\d{2})$")
ROW_OLD = re.compile(r"^(.+?)\s+(\d+)\s+\$?([\d,]+\.\d{2})\s+\$?([\d,]+\.\d{2})$")


def clean_vendor(line):
    """PDF text extraction often glues the company name to the next line ('Acme Supplies Pvt Ltd12 Industrial Area'). Prefer an exact vendor-master name that the line starts with; otherwise cut at the first glued boundary."""
    v = (line or "").strip()
    try:
        for n in sorted((x["name"] for x in vendors()), key=len, reverse=True):
            if v.lower().startswith(n.lower()): return n
    except Exception: pass
    v = re.split(r"(?<=[A-Za-z\)])(?=\d{2,})|(?<=[a-z])(?=[A-Z][a-z])|\s{2,}|\s[·|]\s", v)[0]
    return v.strip(" ,.-") or (line or "").strip()


TITLE_RX = re.compile(r"^\s*(?:tax\s+)?(?:invoice|bill|statement|receipt|credit\s*note|proforma)\b", re.I)


def vendor_from_text(text, first_line):
    """When line 1 is a document title ('INVOICE'), look for a labelled supplier ('From: …') or a known vendor name near the top."""
    head = text[:2500]
    m = re.search(r"(?:^|\n)\s*(?:From|Supplier|Vendor|Seller|Issued by|Remit to|Payable to)\s*[:\-]\s*([^\n]+)", head, re.I)
    if m: return clean_vendor(m[1])
    try:
        for n in sorted((x["name"] for x in vendors()), key=len, reverse=True):
            if n.lower() in head.lower(): return n
    except Exception: pass
    return None


def extract(text):
    cur = "EUR" if re.search(r"€|\bEUR\b", text) else "GBP" if re.search(r"£|\bGBP\b", text) else "INR" if re.search(r"₹|\bINR\b|\bRs\.", text) else "USD"
    text = re.sub(r"[€£₹]|\b(?:USD|EUR|GBP|INR)\s*(?=\d)|\bRs\.?\s*(?=\d)", "$", text)  # amounts parse the same in any currency
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    tot = re.findall(r"(?:Total\s*Due|Amount\s*Due|Balance\s*Due|Total\s*Credit|Grand\s*Total|Total\s*Amount\s*(?:Payable|Due)|Amount\s*Payable|Total\s*Payable|Please\s*pay|(?<!Sub)Total(?:\s*\([^)]*\))?)\s*[:\-]?\s*\$?\s*([\d,]+\.\d{2})", text, re.I)
    items = []
    for l in lines:
        if m := ROW_A.match(l): items.append({"sku": m[1], "desc": m[2].strip(), "qty": float(m[3]), "unit": money(m[5]), "tax_pct": float(m[6]), "amount": money(m[7])})
        elif m := ROW_SAP.match(l): items.append({"sku": m[1], "desc": m[2].strip(), "qty": float(m[3].replace(",", "")), "unit": money(m[5]), "tax_pct": None, "amount": money(m[6])})
        elif m := ROW_C.match(l): items.append({"sku": m[1], "desc": m[2].strip(), "qty": float(m[3]), "unit": money(m[4]), "tax_pct": None, "amount": money(m[5])})
        elif (m := ROW_OLD.match(l)) and not re.match(r"^(Subtotal|Total|Tax)", l, re.I):
            items.append({"sku": None, "desc": m[1].strip(), "qty": float(m[2]), "unit": money(m[3]), "tax_pct": None, "amount": money(m[4])})
    sub = find([r"^\s*(?:Subtotal|Sub-total|Net|Total\s*net(?:\s*value)?)\s*[:\-]?\s*\$?\s*([\d,]+\.\d{2})"], text)
    disc = find([r"^\s*Discount[^:\n]*:\s*-?\s*\$?\s*([\d,]+\.\d{2})"], text)
    ship = find([r"^\s*(?:Shipping|Handling)[^:\n]*:\s*\$?\s*([\d,]+\.\d{2})"], text)
    tax_lines = []
    for lab, amt in re.findall(r"^\s*((?:(?:Sales\s+)?Tax|GST|VAT|IGST|CGST|SGST)\b[^:\n\d$]*(?:\(?\d+(?:\.\d+)?\s*%\)?)?)\s*[:\-]?\s*\$?\s*([\d,]+\.\d{2})\s*$", text, re.I | re.M):
        rm = re.search(r"(\d+(?:\.\d+)?)\s*%", lab)
        tax_lines.append((float(rm[1]) if rm else None, money(amt)))
    raw_date = find([r"^\s*(?:Invoice\s*Date|Issue\s*Date|Posting\s*Date|Document\s*Date|Date\s*of\s*Issue|Issued|Dated|Date)\s*[:\-]?\s*(.+)$"], text)
    due_raw = find([r"^\s*Due\s*Date\s*[:\-]?\s*(.+)$", r"^\s*Payment\s*due\s*[:\-]?\s*(.+)$"], text)
    nd = re.search(r"(\d{1,2})[-/.](\d{1,2})[-/.]\d{4}", raw_date or "")
    terms = find([r"^\s*Payment\s*Terms\s*[:\-]\s*(.+)$"], text) or ""
    em = re.search(r"(\d+(?:\.\d+)?)\s*/\s*(\d+)\s*net\s*(\d+)", terms, re.I)
    nm = re.search(r"net\s*(\d+)|(\d+)\s*days", terms, re.I)
    acct = find([r"Account\s*(?:No\.?|Number)\s*[:\-]?\s*(\d[\d ]{7,22}\d)"], text)
    emb = re.search(r"incl\.?\s*(\d+(?:\.\d+)?)%", text, re.I)
    F = {"doc_type": classify("\n".join(lines)),
         "vendor": (vendor_from_text(text, lines[0]) if lines and TITLE_RX.match(lines[0]) else None) or (clean_vendor(lines[0]) if lines else None),
         "vendor_address": next((l for l in lines[1:3] if not re.search(r"invoice|tax|date|gstin|pan\b|bill|ship|credit|statement|\d{2}[A-Z]{5}", l, re.I)), None),
         "invoice_no": find([r"(?:Invoice|Credit\s*Note|Credit\s*Memo)\s*(?:No\.?|Number|Nr\.?|#)\s*[:\-]?\s*(.+)$", r"^\s*Document\s*(?:No\.?|Number)\s*[:\-]?\s*(.+)$", r"^Ref\s*[:\-]\s*(.+)$"], text),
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


GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODELS = [m for m in (os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite"), "gemini-3.5-flash", "gemini-3.6-flash") if m]
LLM_PROMPT = ("You read vendor invoices. Extract the fields below from the invoice text and reply with JSON only, no prose:\n"
              '{"vendor":str|null,"invoice_no":str|null,"date":"YYYY-MM-DD"|null,"due_date":"YYYY-MM-DD"|null,"po":str|null,"currency":"USD"|"EUR"|"GBP"|"INR"|null,'
              '"subtotal":num|null,"tax":num|null,"total":num|null,"tax_id":str|null,"bank_acct":str|null,'
              '"items":[{"sku":str|null,"desc":str,"qty":num,"unit":num,"tax_pct":num|null,"amount":num}]}\n'
              "Rules: the vendor is the company ISSUING the invoice (not the customer it is billed to). Use null for anything not printed; never guess, infer or calculate values. "
              "Dates must be ISO. total is the final amount payable. Include every line item across all pages, in order.\n\nINVOICE TEXT:\n")


def needs_llm(F):
    """True when the rules did not recognise the layout: no total, no itemised lines (and no embedded tax), or a document title read as the vendor name."""
    one_missing = (F.get("invoice_no") is None) != (F.get("date") is None)   # one of number/date missing = probably a label the rules do not know; both missing = a genuinely incomplete document
    return bool(GEMINI_KEY) and (F["total"] is None or (not F["items"] and not F["tax_embedded"]) or bool(TITLE_RX.match(F.get("vendor") or "")) or one_missing)


def llm_call(prompt):
    """Gemini Interactions API with retries (503 'high demand' is common) and a model fallback list. Returns parsed JSON or raises."""
    import urllib.request, urllib.error
    err, deadline = None, time.time() + 45
    for model in GEMINI_MODELS:
        for attempt in range(3):
            if time.time() > deadline: raise RuntimeError(err or "timeout")
            req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/interactions", json.dumps({"model": model, "input": prompt}).encode(),
                                         {"Content-Type": "application/json", "x-goog-api-key": GEMINI_KEY})
            try:
                d = json.loads(urllib.request.urlopen(req, timeout=30).read())
                txt = "".join(c.get("text", "") for st in d.get("steps", []) if st.get("type") == "model_output" for c in st.get("content", []) if c.get("type") == "text")
                m = re.search(r"\{.*\}", txt, re.S)
                if m: return json.loads(m[0])
                err = "no JSON in reply"
            except urllib.error.HTTPError as e:
                err = f"HTTP {e.code}"
                if e.code not in (429, 500, 503): break          # 404 etc: try the next model
                time.sleep(2 + 2 * attempt)
            except Exception as e: err = type(e).__name__; time.sleep(1)
    raise RuntimeError(err or "unavailable")


def llm_fill(text, F):
    """Fallback for layouts the rules cannot read: Gemini reads the text; its answer fills ONLY what the rules left empty (and the vendor, when the rules read a title as the vendor)."""
    try: j = llm_call(LLM_PROMPT + text[:14000])
    except Exception as e: return [], f"LLM fallback unavailable ({e}) — continuing with the rule-based result"
    filled = []
    def num(x):
        try: return round(float(str(x).replace(",", "")), 2) if x is not None and not isinstance(x, bool) else None
        except (TypeError, ValueError): return None
    for k in ("subtotal", "tax", "total"):
        if F.get(k) is None and num(j.get(k)) is not None: F[k] = num(j[k]); filled.append(k)
    sv = lambda k: j[k].strip() if isinstance(j.get(k), str) and j[k].strip() else None
    if sv("vendor") and (not F.get("vendor") or TITLE_RX.match(F["vendor"])): F["vendor"] = sv("vendor"); filled.append("vendor")
    if not F.get("invoice_no") and sv("invoice_no"): F["invoice_no"] = sv("invoice_no"); filled.append("invoice_no")
    if not F.get("po") and sv("po") and re.fullmatch(r"PO-\d{3,}", sv("po")): F["po"] = sv("po"); filled.append("po")
    for k in ("date", "due_date"):
        if not F.get(k) and sv(k) and (d := parse_date(sv(k))): F[k] = d; filled.append(k)
    if not F.get("tax_id") and sv("tax_id") and re.fullmatch(r"\d{2}[A-Z]{5}\d{4}[A-Z][A-Z\d]Z[A-Z\d]", sv("tax_id")): F["tax_id"] = sv("tax_id"); filled.append("tax_id")
    if not F.get("bank_acct") and sv("bank_acct") and (ac := digits(sv("bank_acct"))) and 8 <= len(ac) <= 24: F["bank_acct"] = ac; filled.append("bank")
    if j.get("currency") in ("EUR", "GBP", "INR") and F.get("currency") == "USD": F["currency"] = j["currency"]; filled.append("currency")
    if not F["items"] and isinstance(j.get("items"), list):
        its = [{"sku": i.get("sku"), "desc": str(i.get("desc", ""))[:60], "qty": num(i.get("qty")), "unit": num(i.get("unit")), "tax_pct": num(i.get("tax_pct")), "amount": num(i.get("amount"))} for i in j["items"] if isinstance(i, dict)]
        if its and all(i["qty"] is not None and i["unit"] is not None and i["amount"] is not None for i in its): F["items"] = its; filled.append("items")
    return filled, f"Rules could not read this layout — Gemini filled: {', '.join(filled) or 'nothing'}"


def norm_name(s): return re.sub(r"\b(pvt|ltd|llc|inc|co|limited)\b|[^a-z0-9 ]", "", (s or "").lower()).strip()


# ---------- pipeline ----------
class Run:
    def __init__(s, rid, fname, delay=None, policy=None, replay_of=None, overrides=None):
        s.replay_of, s.overrides = replay_of, overrides
        s.id, s.fname, s.created, s.status, s.decision = rid, fname, time.time(), "running", None
        s.delay = DELAY if delay is None else delay
        s.stages = [{"key": k, "title": t, "status": "pending", "lines": [], "out": None, "started": None, "ended": None, "dur": None, "inp": None, "outd": None, "error": None} for k, t in STAGES]
        s.fields, s.flags, s.result, s.risk, s.rules, s.events = {}, [], None, [], [], []
        s.policy, s.started, s.ended = policy, time.time(), None
        s.log(f"Invoice received: {fname}", "info", "intake")

    def log(s, msg, lvl="info", stage=None): s.events.append({"ts": time.time(), "lvl": lvl, "stage": stage, "msg": msg})  # real backend events, polled by the UI

    def set(s, key, status, lines=None, error=None):
        st = next(x for x in s.stages if x["key"] == key)
        if status == "running":
            st["status"], st["started"] = "running", time.time(); s.log(f"▶ {st['title']}", "info", key); time.sleep(s.delay); return
        for ln in lines or []:  # stream the stage's findings into the log one by one while the node is still "running"
            s.log(ln, "warn" if any(m in ln for m in "✗⚠") else "ok" if "✓" in ln else "info", key); time.sleep(min(s.delay * .09, .25))
        if lines is not None: st["lines"] = lines
        st["error"], st["status"], st["ended"] = error, status, time.time()
        st["dur"] = int((st["ended"] - (st["started"] or st["ended"])) * 1000)
        s.fill_na(key)

    def out(s, key, label): next(x for x in s.stages if x["key"] == key)["out"] = label  # real value shown on the canvas wire
    def io(s, key, inp, outp): st = next(x for x in s.stages if x["key"] == key); st["inp"], st["outd"] = inp, outp
    def flag(s, level, text, ask=None, kind=None): s.flags.append({"level": level, "text": text, "ask": ask, "kind": kind})
    def sig(s, pts, text): s.risk.append({"pts": pts, "text": text})

    def rule(s, rid, status, evidence, threshold=""):
        stage, name = RULES[rid]; s.rules = [r for r in s.rules if r["id"] != rid]
        s.rules.append({"id": rid, "stage": stage, "name": name, "status": status, "evidence": evidence, "threshold": threshold})

    def fill_na(s, key, why="does not apply to this invoice"):
        for rid, (stage, _) in RULES.items():
            if stage == key and not any(r["id"] == rid for r in s.rules): s.rule(rid, "na", why)

    def public(s): return {"id": s.id, "filename": s.fname, "status": s.status, "decision": s.decision, "stages": s.stages, "fields": s.fields, "flags": s.flags,
                           "result": s.result, "rules": sorted(s.rules, key=lambda r: r["id"]), "events": s.events, "policy": s.policy, "started": s.started, "ended": s.ended}


RUNS = {}


ROLES = ["Auto-approve (AP)", "Finance Manager", "CFO"]
PHASES = [("received", "Invoice received", "Accept the PDF and store it", ["intake"]),
          ("doc", "Document processing", "Read PDF, OCR if necessary", ["text"]),
          ("extract", "Information extraction", "Vendor, invoice number, dates, totals, line items", ["extract"]),
          ("validate", "Data validation", "Completeness and financial consistency", ["validate"]),
          ("match", "Procurement matching", "Vendor, purchase order, lines and goods receipt", ["vendor", "po", "lines", "grn"]),
          ("risk", "Risk & anomaly detection", "Duplicates, amount mismatches, suspicious changes", ["dup", "risk"]),
          ("engine", "Decision engine", "Deterministic business rules under the active policy", ["route", "decide"]),
          ("out", "Decision generated", "Approve, reject, or send to manual review", ["post"])]
RULES = {  # id -> (stage, name): every rule the engine evaluates; a rule that cannot apply to an invoice is recorded as n/a
    "R01": ("intake", "File opens as a readable PDF"), "R02": ("text", "Document has a readable text layer"),
    "R03": ("text", "Document is an invoice or credit note"), "R04": ("extract", "Required fields present (number, date, total)"),
    "R05": ("extract", "Extraction confidence meets the policy minimum"), "R06": ("extract", "Invoice date is plausible and not stale"),
    "R07": ("extract", "Invoice currency matches the PO currency"), "R08": ("validate", "Line extensions: qty × unit price = amount"),
    "R09": ("validate", "Line items add up to the subtotal"), "R10": ("validate", "Printed tax matches tax recomputed from line rates"),
    "R11": ("validate", "Subtotal + tax − discount + shipping = total"), "R12": ("vendor", "Vendor is in the approved vendor master"),
    "R13": ("vendor", "Vendor risk tier is eligible under policy"), "R14": ("vendor", "Tax ID matches the vendor master"),
    "R15": ("vendor", "Bank details match the vendor master"), "R16": ("vendor", "Tax rate matches the vendor's registration"),
    "R17": ("vendor", "Vendor is not newly onboarded"), "R18": ("po", "Purchase order found and belongs to this vendor"),
    "R19": ("po", "Invoice total is within the PO open balance"), "R20": ("lines", "Every line is on the PO at the PO price"),
    "R21": ("lines", "Billed quantity is within the open PO quantity"), "R22": ("grn", "Three-way match: invoiced ≤ received and unbilled"),
    "R23": ("dup", "This exact file was not processed before"), "R24": ("dup", "Invoice number not seen before (normalised)"),
    "R25": ("dup", "No look-alike invoice with the same amount"), "R26": ("risk", "Fraud-risk score is below the hold threshold"),
    "R27": ("route", "Total is within the auto-approval limit")}


FAILS = {  # what it means when each rule fails, for the "why invoices need a person" chart
    "R01": "File cannot be opened as a PDF", "R02": "Scanned image — no readable text", "R03": "Not an invoice (statement / unknown document)", "R04": "Missing invoice number, date or total",
    "R05": "Extraction confidence below the policy minimum", "R06": "Invoice date in the future or stale", "R07": "Invoice currency differs from the PO", "R08": "Line quantity × price does not match the amount",
    "R09": "Lines do not add up to the subtotal", "R10": "Printed tax differs from recomputed tax", "R11": "Subtotal + tax does not equal the total", "R12": "Vendor unknown or blocked",
    "R13": "Vendor risk tier not eligible for straight-through", "R14": "Tax ID differs from the vendor master", "R15": "Bank details differ from the vendor master", "R16": "Tax rate differs from the vendor's registration",
    "R17": "New vendor", "R18": "PO missing, unknown or belongs to another vendor", "R19": "Invoice exceeds the PO open balance", "R20": "Line off-PO or priced above the PO",
    "R21": "Billed quantity exceeds the open PO quantity", "R22": "Three-way mismatch: billed more than received", "R23": "Exact file already processed", "R24": "Duplicate invoice number",
    "R25": "Look-alike invoice (same amount)", "R26": "High fraud-risk score", "R27": "Above the auto-approval limit — approval required"}


def limits(P): return [(P["auto_limit"], ROLES[0]), (P["mgr_limit"], ROLES[1]), (None, ROLES[2])]


def locate(pages, needle):
    """Where in the document did a value come from? -> {page, line}"""
    if needle in (None, ""): return None
    n = str(needle).lower()
    for i, p in enumerate(pages):
        for ln in p.splitlines():
            if n in ln.lower(): return {"page": i + 1, "line": re.sub(r"\s+", " ", ln.strip())[:96]}
    return None


def apply_overrides(F, ov):
    """Values a reviewer typed in to correct the extraction; the pipeline then re-runs on the corrected data."""
    done = []
    for k, v in (ov or {}).items():
        v = str(v if v is not None else "").strip()
        if not v: continue
        if k in ("total", "subtotal", "tax"):
            try: F[k] = money(v.replace("$", ""))
            except ValueError: continue
        elif k == "date":
            d = parse_date(v)
            if not d: continue
            F["date"], F["date_raw"], F["date_note"] = d, v, None
        elif k == "invoice_no": F[k] = v
        elif k == "po": F["po"] = v.upper()
        elif k == "vendor": F["vendor"] = v
        elif k == "currency": F["currency"] = v.upper()[:3]
        else: continue
        done.append(k)
    return done


def field_report(F, pages, corrected=(), llm=()):
    """Per-field confidence from the extraction method (labelled pattern vs positional guess) and cross-checks (do the numbers reconcile?).
    Rule-based scores, not model probabilities. Overall = mean of the core fields that were found."""
    sub, tax, tot, disc, ship, items = F["subtotal"], F["tax"], F["total"], F["discount"], F["shipping"], F["items"]
    recon = sub is not None and tax is not None and tot is not None and abs(sub - disc + ship + tax - tot) <= MATH_TOL
    items_ok = bool(items) and all(abs(i["qty"] * i["unit"] - i["amount"]) <= MATH_TOL for i in items)
    rows = []

    def add(key, label, val, shown, conf, needle=None):
        has = val not in (None, "")
        fix = has and key in corrected; ai = has and not fix and key in llm; cap = 88 if (recon and items_ok) else 72
        rows.append({"key": key, "label": label, "value": shown if has else None, "conf": 100 if fix else min(conf, cap) if ai else conf if has else 0,
                     "src": {"page": 0, "line": "Corrected by a reviewer"} if fix else {"page": 0, "line": "Read by Gemini (LLM fallback) — verify"} if ai else locate(pages, needle or shown) if has else None})
    v = F["vendor"] or ""
    add("vendor", "Vendor name", v, v, 96 if re.search(r"\b(pvt|ltd|llc|inc|limited|corp|co)\b", v, re.I) else 88)
    add("invoice_no", "Credit note number" if F["doc_type"] == "credit_note" else "Invoice number", F["invoice_no"], F["invoice_no"], 98 if F["invoice_no"] and len(F["invoice_no"]) >= 4 else 72)
    if F["date"]: add("date", "Invoice date", F["date"], F["date"], 78 if F.get("date_note") else 97, F["date_raw"])
    elif F.get("date_raw"): add("date", "Invoice date", F["date_raw"], F["date_raw"] + " (unreadable)", 30)
    else: add("date", "Invoice date", None, None, 0)
    if F.get("due_date"): add("due_date", "Due date", F["due_date"], F["due_date"], 96)
    add("po", "PO reference", F["po"], F["po"], 99)
    add("currency", "Currency", F["currency"], F["currency"], 99, F["currency"])
    add("subtotal", "Subtotal", sub, usd(sub) if sub is not None else None, 98 if recon else 82, f"{sub:,.2f}" if sub is not None else None)
    add("tax", "Tax amount", tax, usd(tax) if tax is not None else None, 97 if recon else 78, f"{tax:,.2f}" if tax is not None else None)
    add("total", "Total amount", tot, usd(tot) if tot is not None else None, 99 if recon else 90, f"{tot:,.2f}" if tot is not None else None)
    if items: add("items", "Line items", len(items), f"{len(items)} item(s)", 96 if items_ok else 76, items[0]["desc"])
    if F.get("tax_id"): add("tax_id", "Tax ID", F["tax_id"], F["tax_id"], 97)
    if F.get("bank_acct"): add("bank", "Bank account", F["bank_acct"], "····" + F["bank_acct"][-4:], 96, F["bank_acct"][-6:])
    core = [r["conf"] for r in rows if r["key"] in ("vendor", "invoice_no", "date", "total", "po", "subtotal", "tax") and r["conf"] > 0]
    return rows, round(sum(core) / len(core)) if core else 0


def process(run, path):
    c = db()
    F, P = run.fields, run.policy["values"]
    AUTH = limits(P)
    AUTO_TOL, REVIEW_TOL, PRICE_TOL = P["auto_tol"], P["review_tol"], P["price_tol"]
    STALE_DAYS, NEW_VENDOR_DAYS, RISK_MED, RISK_HOLD = P["stale_days"], P["new_vendor_days"], P["risk_med"], P["risk_hold"]
    n_flags = lambda: len(run.flags)
    R = run.rule

    def done(key, n0, lines):  # stage status derives from flags raised during it
        new = run.flags[n0:]; rej = [f for f in new if f["level"] == "reject"]
        run.set(key, "fail" if rej else "warn" if any(f["level"] == "review" for f in new) else "ok", lines, error=rej[0]["text"] if rej else None)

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
    run.io("intake", {"filename": run.fname, "bytes": len(raw)}, {"sha256": F["sha"], "pages": npages})
    if err == "locked":
        run.flag("reject", "PDF is password-protected and cannot be opened", "an unprotected copy of the invoice")
        R("R01", "reject", "Password-protected PDF — no password available", "must open without a password")
        run.out("intake", "locked")
        run.set("intake", "fail", [run.fname, "Encrypted PDF — no password available"], error="Encrypted PDF"); return finish(run, c, skip_rest=True)
    if err or npages == 0:
        run.flag("reject", "File is not a readable PDF" + (" (no pages)" if not err else ""), "the invoice as a readable PDF")
        R("R01", "reject", err or "PDF has no pages", "must parse as a PDF with ≥ 1 page")
        run.out("intake", "unreadable")
        run.set("intake", "fail", [run.fname, err or "PDF has no pages"], error=err or "PDF has no pages"); return finish(run, c, skip_rest=True)
    prod = getattr(pdf.metadata, "producer", None) if pdf.metadata else None
    F["pages"] = npages
    R("R01", "pass", f"{npages} page(s), {len(raw)/1024:.1f} KB" + (f", produced by {prod}" if prod else ""), "must parse as a PDF with ≥ 1 page")
    run.set("intake", "ok", [run.fname, f"File accepted and stored · {len(raw)/1024:.1f} KB · {npages} page(s)", f"SHA-256 {F['sha'][:16]}…" + (f" · producer: {prod}" if prod else "")])

    # 2 text layer + document classification (OCR is the fallback; it is not enabled in this build)
    run.set("text", "running")
    try: pages = [(p.extract_text() or "") for p in pdf.pages]
    except Exception as e: pages, err = [], f"page parse error: {e}"
    text = "\n".join(pages)
    run.io("text", {"pages": npages}, {"characters": len(text.strip())})
    if len(text.strip()) < 20:
        run.flag("review", "No readable text in the PDF (scanned image or damaged pages)", "Please send a digital (text) PDF, or AP can key it in manually.")
        R("R02", "review", err or "No text layer: image-only scan (OCR not enabled)", "≥ 20 characters of native text")
        run.out("text", "no text")
        run.set("text", "warn", [err or "No text layer found: image-only scan", "OCR would run here — not enabled in this build → routed to a human instead of guessing"])
        return finish(run, c, skip_rest=True)
    R("R02", "pass", f"native text layer, {len(text):,} characters — OCR not needed", "≥ 20 characters of native text")
    doc = classify(text); F["doc_type"] = doc
    run.out("text", f"{npages}p · {doc.replace('_', ' ')}")
    tl = ["Native text layer detected → OCR not required", f"{len(text):,} characters across {npages} page(s): " + ", ".join(f"p{i+1} {len(p):,}" for i, p in enumerate(pages)), f"Document type: {DOC_LABEL[doc]}"]
    if doc in ("statement", "unknown"):
        what = "a statement of account, not an invoice" if doc == "statement" else "not recognisable as an invoice or credit note"
        run.flag("reject", f"This document is {what} — nothing is payable from it", "the individual invoice PDF(s) you would like paid")
        R("R03", "reject", DOC_LABEL[doc], "must be an invoice or credit note")
        run.set("text", "fail", tl + ["→ stopped: only invoices and credit notes are processed"], error=f"Document is {what}"); return finish(run, c, skip_rest=True)
    R("R03", "pass", DOC_LABEL[doc], "must be an invoice or credit note")
    run.set("text", "ok", tl)

    # 3 extraction + sanity of what was extracted
    run.set("extract", "running"); n0 = n_flags()
    F.update(extract(text)); credit = F["doc_type"] == "credit_note"
    llm = []
    if needs_llm(F):
        run.log("Unrecognised layout — asking the LLM fallback to fill the gaps", "info", "extract"); llm, note = llm_fill(text, F); run.log(note, "ok" if llm else "warn", "extract")
    F["llm_filled"] = llm
    corrected = apply_overrides(F, run.overrides or {})
    if corrected: run.log("Reviewer corrections applied: " + ", ".join(corrected), "info", "extract")
    credit = F["doc_type"] == "credit_note"; total = F.get("total"); F["corrected"] = corrected
    rows, F["confidence"] = field_report(F, pages, set(corrected), set(llm)); F["field_report"] = rows
    F["extracted"] = {"vendor_name": F["vendor"], "invoice_number": F["invoice_no"], "invoice_date": F["date"], "due_date": F.get("due_date"), "po_number": F["po"],
                      "currency": F["currency"], "subtotal": F["subtotal"], "tax": F["tax"], "total": F["total"], "line_items": len(F["items"])}
    missing = []
    for k in ("invoice_no", "date", "total"):
        if F.get(k): continue
        if k == "date" and F.get("date_raw"): run.flag("review", f"Could not read the invoice date '{F['date_raw']}'", "the invoice date (e.g. 2026-12-18)"); missing.append("invoice date (unreadable)")
        else:
            label = {"invoice_no": "invoice number", "date": "invoice date", "total": "total amount"}[k]
            run.flag("review", f"Missing {label}", f"the {label}"); missing.append(label)
    R("R04", "review" if missing else "pass", ("missing: " + ", ".join(missing)) if missing else f"number {F['invoice_no']}, date {F['date']}, total {usd(total)}", "all three required")
    if F["confidence"] < P["min_conf"]:
        run.flag("review", f"Extraction confidence {F['confidence']}% is below the policy minimum of {P['min_conf']}%", "a clearer or native copy of the invoice")
    R("R05", "review" if F["confidence"] < P["min_conf"] else "pass", f"mean confidence of the core fields is {F['confidence']}%", f"≥ {P['min_conf']}%")
    today = datetime.date.today(); dstat, dev = "pass", "no date to check"
    if F.get("date"):
        d = datetime.date.fromisoformat(F["date"]); age = (today - d).days; dev = f"dated {F['date']} ({age} days ago)"
        if d > today + datetime.timedelta(days=1):
            run.flag("review", f"Invoice is dated in the future ({F['date']})", "the correct invoice date"); dstat, dev = "review", f"dated {F['date']}, in the future"
        elif age > STALE_DAYS:
            run.flag("review", f"Invoice dated {F['date']} is {age} days old (limit {STALE_DAYS}) — stale", "confirmation that this invoice is valid and still unpaid"); dstat = "review"
        R("R06", dstat, dev, f"not in the future, ≤ {STALE_DAYS} days old")
    if F.get("currency") != "USD":
        run.flag("review", f"Invoice is in {F['currency']} but POs are in USD — needs manual FX handling", "the invoice in USD, or the agreed exchange rate")
    R("R07", "review" if F.get("currency") != "USD" else "pass", f"invoice in {F['currency']}, POs in USD", "currencies must match")
    run.out("extract", f"{len(F['items'])} line{'s' if len(F['items']) != 1 else ''} · {F['confidence']}%" if F["items"] else f"{F['confidence']}% conf.")
    run.io("extract", {"characters": len(text), "pages": npages}, F["extracted"])
    lines = [f"Vendor: {F['vendor']}", f"{'Credit note' if credit else 'Invoice'} #: {F['invoice_no'] or '— missing'}",
             f"Date: {F['date'] or '— missing'}" + (f" ({F['date_note']})" if F.get("date_note") else "") + (f" · due {F['due_date']}" if F.get("due_date") else ""),
             f"Terms: {F['terms'] or 'not stated'}" + (f" (early-pay {F['early_pct']:g}% within {F['early_days']} days)" if F.get("early_pct") else ""),
             f"PO ref: {F['po'] or 'none on invoice'}" + (f" · GRN {F['grn']}" if F.get("grn") else "") + (f" · DN {F['dn']}" if F.get("dn") else ""),
             f"Total: {usd(F['total'])}" + (f" ({F['currency']})" if F["currency"] != "USD" else ""),
             (f"{len(F['items'])} line item(s) with SKUs" if F["items"] else "No itemised lines (bundled invoice)") +
             (f" · discount {usd(F['discount'])}" if F["discount"] else "") + (f" · shipping {usd(F['shipping'])}" if F["shipping"] else ""),
             f"Bank on invoice: {F['bank_name'] or '—'} ····{(F['bank_acct'] or '')[-4:] or '—'}" if F.get("bank_acct") else "No bank details on invoice",
             f"Extraction confidence: {F['confidence']}% (mean of per-field scores; policy minimum {P['min_conf']}%)"]
    done("extract", n0, lines)

    # 4 data validation: completeness was checked above; this is the arithmetic (needs nothing from the vendor master)
    run.set("validate", "running"); n0 = n_flags(); lines = []; label = "skipped"; bad_math = False
    items, sub, tax, disc, ship = F["items"], F["subtotal"], F["tax"], F["discount"], F["shipping"]
    if items:
        wrong = [(n, it) for n, it in enumerate(items, 1) if abs(it["qty"] * it["unit"] - it["amount"]) > MATH_TOL]
        for n, it in wrong:
            run.flag("review", f"Line {n} '{it['desc']}': {it['qty']:g} × {usd(it['unit'])} = {usd(it['qty']*it['unit'])}, but the invoice charges {usd(it['amount'])} ({usd(it['amount']-it['qty']*it['unit'])} over)", "a corrected invoice")
            lines.append(f"Line {n}: {it['qty']:g} × {usd(it['unit'])} = {usd(it['qty']*it['unit'])} ≠ {usd(it['amount'])} ✗")
        if not wrong: lines.append(f"All {len(items)} line extensions (qty × unit price) check ✓")
        bad_math |= bool(wrong); label = "mismatch" if wrong else "totals ✓"
        R("R08", "review" if wrong else "pass", f"{len(wrong)} of {len(items)} lines do not multiply out" if wrong else f"all {len(items)} lines multiply out", f"|qty × unit − amount| ≤ ${MATH_TOL:.2f}")
    if items and sub is not None:
        sm = sum(i["amount"] for i in items); ok = abs(sm - sub) <= MATH_TOL
        lines.append(f"Line items sum {usd(sm)} vs subtotal {usd(sub)} {'✓' if ok else '✗'}")
        if not ok: run.flag("review", "Line items do not add up to the subtotal", "a corrected invoice"); bad_math = True
        R("R09", "pass" if ok else "review", f"lines sum {usd(sm)}, subtotal {usd(sub)}", f"within ${MATH_TOL:.2f}")
        if tax is not None and all(i["tax_pct"] is not None for i in items):
            ratio = 1 - (disc / sub if sub else 0); exp = round(sum(i["amount"] * ratio * i["tax_pct"] / 100 for i in items), 2)
            okt = abs(exp - tax) <= TAX_TOL; lines.append(f"Tax recomputed from line rates {usd(exp)} vs printed {usd(tax)} {'✓' if okt else '✗'}")
            if not okt: run.flag("review", f"Printed tax {usd(tax)} does not match the tax recomputed from line rates ({usd(exp)})", "a corrected invoice"); bad_math = True
            R("R10", "pass" if okt else "review", f"recomputed {usd(exp)}, printed {usd(tax)}", f"within ${TAX_TOL:.2f}")
    if sub is not None and tax is not None and total is not None:
        exp = sub - disc + ship + tax; ok = abs(exp - total) <= MATH_TOL
        lines.append(f"Subtotal {usd(sub)}" + (f" − discount {usd(disc)}" if disc else "") + (f" + shipping {usd(ship)}" if ship else "") + f" + tax {usd(tax)} = {usd(exp)} vs total {usd(total)} {'✓' if ok else '✗'}")
        if not ok: run.flag("review", "Subtotal + tax does not equal the total", "a corrected invoice"); bad_math = True
        label = "mismatch" if bad_math else "totals ✓"
        R("R11", "pass" if ok else "review", f"computed {usd(exp)}, printed {usd(total)}", f"within ${MATH_TOL:.2f}")
    elif F["tax_embedded"]: lines.append(f"Tax ({F['embedded_rate']:g}%) is embedded in the total — only the total can be checked"); label = label if label != "skipped" else "embedded tax"
    if not lines: lines.append("Nothing to check arithmetically")
    run.out("validate", label)
    run.io("validate", {"subtotal": sub, "tax": tax, "total": total, "lines": len(items)}, {"result": label})
    done("validate", n0, lines)

    # 5a vendor master + bank account verification
    run.set("vendor", "running"); n0 = n_flags()
    best, score = None, 0
    for v in vendors():
        r = difflib.SequenceMatcher(None, norm_name(F["vendor"]), norm_name(v["name"])).ratio()
        if r > score: best, score = v, r
    vendor = best["name"] if best and score >= 0.85 else None
    vi = {}
    if not vendor:
        run.flag("reject", f"'{F['vendor']}' is not in the approved vendor master")
        R("R12", "reject", f"no match in the vendor master (best similarity {score:.0%})", "name similarity ≥ 85% and status approved")
        lines = [f"No match in vendor master (best similarity {score:.0%})", "→ send to vendor onboarding first"]
    elif best["status"] != "approved":
        run.flag("reject", f"{vendor} is on the {best['status']} list — no payments allowed")
        R("R12", "reject", f"{vendor} is {best['status'].upper()}", "status must be approved")
        lines = [f"Matched: {vendor}", f"Status: {best['status'].upper()}"]
    else:
        since = datetime.date.fromisoformat(best["since"]); age = (today - since).days
        vi = {"tier": best["tier"], "since": best["since"], "age_days": age, "terms_days": int(best["terms_days"]), "gl": best["gl"],
              "expected_tax": float(best["expected_tax"]), "bank_last4": best["bank_acct"][-4:], "bank": best["bank"]}
        R("R12", "pass", f"{vendor} ({score:.0%} name similarity), status approved", "name similarity ≥ 85% and status approved")
        lines = [f"Matched: {vendor} ({score:.0%} name similarity)", f"Status: approved · risk tier {best['tier']} · vendor since {best['since']} ({age} days)"]
        if best["tier"] not in P["allowed_tiers"]:
            run.flag("review", f"Vendor risk tier '{best['tier']}' is not eligible for straight-through processing under policy v{run.policy['version']}", "an AP manager's sign-off for this vendor")
            lines.append(f"Tier '{best['tier']}' is not in the eligible tiers ({', '.join(P['allowed_tiers'])}) ✗")
        R("R13", "review" if best["tier"] not in P["allowed_tiers"] else "pass", f"tier {best['tier']}", "eligible tiers: " + ", ".join(P["allowed_tiers"]))
        if age < NEW_VENDOR_DAYS: run.sig(15, f"New vendor — onboarded only {age} days ago"); lines.append(f"New vendor (<{NEW_VENDOR_DAYS} days) → extra scrutiny")
        R("R17", "info" if age < NEW_VENDOR_DAYS else "pass", f"onboarded {age} days ago", f"≥ {NEW_VENDOR_DAYS} days (otherwise adds risk points)")
        run.sig({"low": 0, "medium": 5, "high": 15}[best["tier"]], f"Vendor risk tier: {best['tier']}")
        if F.get("tax_id") and F["tax_id"].upper() != best["tax_id"].upper():
            run.flag("review", f"Tax ID on invoice ({F['tax_id']}) does not match the vendor master ({best['tax_id']}) — possible payment-fraud signal", "confirmation of your registered tax ID")
            run.sig(40, "Tax ID differs from the vendor master"); lines.append(f"Tax ID MISMATCH: invoice {F['tax_id']} vs master {best['tax_id']}")
            R("R14", "review", f"invoice {F['tax_id']} ≠ master {best['tax_id']}", "must match exactly")
        elif F.get("tax_id"): lines.append(f"Tax ID {F['tax_id']} matches the master ✓"); R("R14", "pass", f"{F['tax_id']} matches the master", "must match exactly")
        else: lines.append(f"No tax ID on invoice (master has {best['tax_id']}) — not checked")
        bank_bad = []
        if F.get("bank_acct"):
            if F["bank_acct"] != best["bank_acct"]:
                run.flag("review", f"Bank account on the invoice (····{F['bank_acct'][-4:]}) differs from the account on file (····{best['bank_acct'][-4:]}) — hold payment and verify by phone",
                         "a call-back confirmation of the new bank details, using the phone number on file")
                run.sig(60, "Bank account differs from the account on file"); lines.append(f"BANK MISMATCH: invoice ····{F['bank_acct'][-4:]} vs master ····{best['bank_acct'][-4:]} ({best['bank']})")
                bank_bad.append(f"account ····{F['bank_acct'][-4:]} ≠ ····{best['bank_acct'][-4:]} on file")
            else: lines.append(f"Bank account ····{best['bank_acct'][-4:]} ({best['bank']}) matches the master ✓")
            if F.get("ifsc") and F["ifsc"] != best["ifsc"]: run.sig(15, "IFSC differs from the master"); lines.append(f"IFSC differs: {F['ifsc']} vs {best['ifsc']}"); bank_bad.append("IFSC differs")
        else: lines.append(f"No bank details on invoice — payment goes to the account on file (····{best['bank_acct'][-4:]})")
        if F.get("beneficiary") and difflib.SequenceMatcher(None, norm_name(F["beneficiary"]), norm_name(vendor)).ratio() < .7:
            run.flag("review", f"Beneficiary name '{F['beneficiary']}' does not match the vendor '{vendor}'", "an explanation of why the payee differs")
            run.sig(25, "Payee name differs from the vendor"); lines.append(f"Payee '{F['beneficiary']}' ≠ vendor name"); bank_bad.append(f"payee '{F['beneficiary']}' ≠ vendor")
        if F.get("bank_change_note"):
            run.flag("review", "Invoice says the vendor's banking details have changed — classic payment-redirection pattern", "verbal confirmation of the change from a known contact")
            run.sig(20, "Invoice announces changed bank details"); lines.append("Invoice text announces new bank details ⚠"); bank_bad.append("invoice announces new bank details")
        if F.get("bank_acct") or F.get("beneficiary") or bank_bad:
            R("R15", "review" if bank_bad else "pass", "; ".join(bank_bad) if bank_bad else f"account ····{best['bank_acct'][-4:]} ({best['bank']}) matches", "account, IFSC and payee must match the master")
        if F.get("net_days") is not None and F["net_days"] != vi["terms_days"]:
            run.flag("info", f"Invoice terms Net {F['net_days']} differ from the contract (Net {vi['terms_days']}) — contract terms apply"); lines.append(f"Terms on invoice Net {F['net_days']} vs contract Net {vi['terms_days']} (contract wins)")
        rates = {i["tax_pct"] for i in F["items"] if i["tax_pct"] is not None} | {t["rate"] for t in F["tax_lines"] if t["rate"] is not None} | ({F["embedded_rate"]} if F["embedded_rate"] else set())
        if rates:
            exp_rate = vi["expected_tax"]; off = [r for r in rates if abs(r - exp_rate) > 0.01 and not (exp_rate == 0 and r == 0)]
            if off: run.flag("review", f"Tax rate {off[0]:g}% differs from the {exp_rate:g}% this vendor is registered at", "confirmation of the correct tax treatment"); lines.append(f"Tax rate {off[0]:g}% ≠ registered {exp_rate:g}% ✗")
            else: lines.append(f"Tax rate {', '.join(f'{r:g}%' for r in sorted(rates))} matches the vendor's registration ✓")
            R("R16", "review" if off else "pass", f"invoice {', '.join(f'{r:g}%' for r in sorted(rates))}, registered {exp_rate:g}%", "must equal the registered rate")
        if F.get("date") and F.get("due_date"):
            dd = (datetime.date.fromisoformat(F["due_date"]) - datetime.date.fromisoformat(F["date"])).days
            lines.append(f"Due date is {dd} days after invoice date" + (" ✓" if dd == vi["terms_days"] else f" (contract Net {vi['terms_days']})"))
    run.out("vendor", (vendor or "no match")[:16])
    run.io("vendor", {"vendor": F["vendor"], "tax_id": F.get("tax_id"), "bank_last4": (F.get("bank_acct") or "")[-4:]}, {"matched": vendor, "similarity": round(score, 2), "status": best["status"] if best else None, "tier": vi.get("tier")})
    done("vendor", n0, lines)
    F["vendor_matched"] = vendor; F["vendor_info"] = vi

    # 5b PO match
    run.set("po", "running"); n0 = n_flags()
    po = None
    pos = [dict(r) for r in c.execute("select * from pos")]
    lines = []; r18 = None
    if F["po"]:
        po = next((p for p in pos if p["po"] == F["po"]), None)
        if not po:
            run.flag("review", f"{F['po']} is not on file", f"the correct PO number (we have no {F['po']})"); lines.append(f"{F['po']} not found in PO register"); r18 = ("review", f"{F['po']} is not in the PO register")
        elif vendor and po["vendor"] != vendor:
            run.flag("reject", f"{po['po']} belongs to {po['vendor']}, not {vendor}"); lines.append(f"{po['po']} is registered to a different vendor"); r18 = ("reject", f"{po['po']} belongs to {po['vendor']}"); po = None
        else: lines.append(f"Explicit reference {po['po']} → matched · buyer {po['buyer']} · cost centre {po['cost_center']}"); r18 = ("pass", f"{po['po']} stated on the invoice · buyer {po['buyer']}")
    elif vendor and total is not None:
        cands = [p for p in pos if p["vendor"] == vendor and p["amount"] - p["billed"] > 0.01]
        cands.sort(key=lambda p: abs(p["amount"] - p["billed"] - total))
        lines.append("No PO reference on invoice — trying to infer from vendor + amount")
        if cands and abs(cands[0]["amount"] - cands[0]["billed"] - total) / total <= AUTO_TOL and \
                (len(cands) == 1 or abs(cands[1]["amount"] - cands[1]["billed"] - total) / total > AUTO_TOL):
            c0 = cands[0]
            lines.append(f"Only open PO of {vendor} with a matching balance: {c0['po']} (${c0['amount']-c0['billed']:,.2f} open)")
            run.flag("review", f"No PO on invoice; inferred {c0['po']} by vendor+amount — confirm before paying", "the PO number this invoice relates to")
            run.sig(10, "PO was inferred, not stated on the invoice"); F["po_suggested"] = c0["po"]; r18 = ("review", f"no PO on the invoice; {c0['po']} inferred from vendor + amount")
        else:
            lines.append("No single PO fits → cannot infer"); run.flag("review", "No PO reference and no unambiguous match", "the PO number this invoice relates to"); r18 = ("review", "no PO on the invoice and no unambiguous match")
    else: run.flag("review", "No PO reference on invoice"); lines.append("No PO reference and vendor/total unknown"); r18 = ("review", "no PO reference and vendor/total unknown")
    R("R18", *(r18 or ("na", "")), "PO must exist, be open, and belong to the matched vendor")
    thr19 = f"auto ≤ {AUTO_TOL:.0%} over, review ≤ {REVIEW_TOL:.0%}, reject above"
    if po and total is not None and credit:
        lines.append(f"Credit note against {po['po']}: ${po['billed']:,.2f} billed so far")
        bad = total > po["billed"] + 0.005
        if bad: run.flag("review", f"Credit of {usd(total)} exceeds the {usd(po['billed'])} billed on {po['po']}", "the original invoice this credit relates to")
        R("R19", "review" if bad else "pass", f"credit {usd(total)} vs {usd(po['billed'])} billed", "credit ≤ amount already billed")
    elif po and total is not None:
        remaining = po["amount"] - po["billed"]
        lines += [f"PO total ${po['amount']:,.2f} · already billed ${po['billed']:,.2f} · open ${remaining:,.2f}"]
        over = total - remaining
        if over <= 0.005:
            after = remaining - total
            lines.append("Within open balance" + (f" → ${after:,.2f} will remain (partial billing)" if after > 0.005 else " → PO fully billed"))
            R("R19", "pass", f"{usd(total)} ≤ {usd(remaining)} open" + (f" (partial billing, {usd(after)} remains)" if after > 0.005 else ""), thr19)
        else:
            pct = over / remaining if remaining > 0.005 else float("inf")
            ps = "100%+ (PO already fully billed)" if pct == float("inf") else f"{pct:.1%}"
            lines.append(f"Exceeds open balance by ${over:,.2f} ({ps}); tolerance auto ≤{AUTO_TOL:.0%}, review ≤{REVIEW_TOL:.0%}")
            if pct <= AUTO_TOL: lines.append("→ inside auto-approve tolerance"); R("R19", "pass", f"{usd(over)} over the open balance ({ps}) — inside tolerance", thr19)
            elif pct <= REVIEW_TOL: run.flag("review", f"Amount is {ps} over the PO balance (${over:,.2f}) — needs approver sign-off", "a credit note or confirmation of the extra charge"); R("R19", "review", f"{usd(over)} over the open balance ({ps})", thr19)
            else: run.flag("reject", f"Amount exceeds PO open balance by {ps} (${over:,.2f}) — over-billing"); R("R19", "reject", f"{usd(over)} over the open balance ({ps})", thr19)
    F["po_matched"] = po["po"] if po else None; F["po_rec"] = po
    run.out("po", (po["po"] if po else None) or "no PO")
    run.io("po", {"po_ref": F["po"], "total": total, "vendor": vendor}, {"po": F["po_matched"], "open_balance": round(po["amount"] - po["billed"], 2) if po else None})
    done("po", n0, lines)

    # 5c line-level match against the PO's lines (SKU first, description as fallback)
    run.set("lines", "running"); n0 = n_flags(); lines = []; F["line_results"] = []; price_bad = qty_bad = 0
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
                res.update(status="unlisted", note="not on the PO"); price_bad += 1
                run.flag("review", f"Line {n} '{it['desc']}' ({usd(it['amount'])}) is not on {po['po']}", f"a PO amendment or approval for '{it['desc']}'")
                lines.append(f"Line {n} {it['sku'] or ''} '{it['desc']}': not on {po['po']} ✗")
            else:
                var = (it["unit"] - m["unit"]) / m["unit"] if m["unit"] else 0; remaining = m["qty"] - m["billed_qty"]; bits = [f"matched PO line {m['line']} by {how}"]
                if var > PRICE_TOL:
                    res.update(status="price", note=f"+{var:.1%} vs PO price {usd(m['unit'])}"); price_bad += 1
                    run.flag("review", f"Line {n} '{it['desc']}': unit price {usd(it['unit'])} is {var:+.1%} above the PO price {usd(m['unit'])}", "a corrected invoice at the PO price, or a signed price amendment"); bits.append(f"price {usd(it['unit'])} vs PO {usd(m['unit'])} ({var:+.1%}) ✗")
                else: bits.append(f"price {usd(it['unit'])} vs PO {usd(m['unit'])} ✓" if abs(var) <= PRICE_TOL else f"price {var:+.1%} below PO (favourable)")
                if not credit and it["qty"] > remaining + 1e-9:
                    res.update(status="qty", note=f"bills {it['qty']:g}, only {remaining:g} open"); qty_bad += 1
                    run.flag("review", f"Line {n} '{it['desc']}': billing {it['qty']:g} units but only {remaining:g} remain open on the PO line", "confirmation of the quantity actually ordered"); bits.append(f"qty {it['qty']:g} > {remaining:g} open ✗")
                else: bits.append(f"qty {it['qty']:g} ≤ {remaining:g} open ✓")
                lines.append(f"Line {n} {it['sku'] or ''}: " + " · ".join(bits))
            ok += res["status"] == "ok"; F["line_results"].append(res)
        lab = f"{ok}/{len(F['items'])} ✓"
        R("R20", "review" if price_bad else "pass", f"{price_bad} line(s) off-PO or over price" if price_bad else f"all {len(F['items'])} lines on the PO at the PO price", f"unit price ≤ PO price + {PRICE_TOL:.0%}")
        R("R21", "review" if qty_bad else "pass", f"{qty_bad} line(s) exceed the open quantity" if qty_bad else "billed quantities within the open PO quantity", "billed qty ≤ ordered − already billed")
    if po and F["items"] is not None and total is not None and not credit:  # financial reconciliation, invoice vs what is still open on the PO
        osub = round(sum((p["qty"] - p["billed_qty"]) * p["unit"] for p in pol), 2)
        otax = round(sum((p["qty"] - p["billed_qty"]) * p["unit"] * p["tax"] / 100 for p in pol), 2)

        def rec(field, inv, pov):
            if inv is None: return {"field": field, "invoice": None, "po": pov, "delta": None, "status": "missing"}
            d = round(inv - pov, 2); return {"field": field, "invoice": inv, "po": pov, "delta": d, "status": "match" if abs(d) <= 0.02 else "partial" if d < 0 else "over"}
        F["recon"] = [rec("Subtotal", F["subtotal"], osub), rec("Tax", F["tax"], otax), rec("Total", total, round(po["amount"] - po["billed"], 2))]
    run.out("lines", lab)
    run.io("lines", {"invoice_lines": len(F["items"]), "po_lines": len(pol)}, {"matched": sum(1 for r in F["line_results"] if r["po_line"] is not None), "issues": price_bad + qty_bad})
    done("lines", n0, lines)

    # 5d goods receipt: three-way match (invoice vs PO vs what was actually received and not yet billed)
    run.set("grn", "running"); n0 = n_flags(); lines = []
    if credit: lines.append("Credit note — no receipt needed"); lab = "n/a"
    elif not po or not F["line_results"]: lines.append("Skipped — needs a PO and itemised lines"); lab = "skipped"
    else:
        short = 0; pmap = {p["line"]: p for p in pol}; lvl = "review" if P["require_grn"] else "info"; F["grn_rows"] = []
        for r in F["line_results"]:
            if r["po_line"] is None: continue
            p = pmap[r["po_line"]]; avail = p["received_qty"] - p["billed_qty"]
            F["grn_rows"].append({"n": r["n"], "desc": r["desc"], "invoiced": r["qty"], "received": p["received_qty"], "billed": p["billed_qty"], "available": avail, "grn": p["grn"], "ok": r["qty"] <= avail + 1e-9})
            if r["qty"] > avail + 1e-9:
                short += 1; r["grn_short"] = round(r["qty"] - avail, 4)
                run.flag(lvl, f"Three-way mismatch on line {r['n']} '{r['desc']}': invoiced {r['qty']:g}, only {avail:g} received and not yet billed ({p['grn']})", "proof of delivery for the remaining units, or a corrected invoice")
                lines.append(f"Line {r['n']}: invoiced {r['qty']:g} vs received {p['received_qty']:g} − already billed {p['billed_qty']:g} = {avail:g} available ✗ ({r['qty']-avail:g} short)" + ("" if P["require_grn"] else " — receipt not required by policy"))
            else: lines.append(f"Line {r['n']}: invoiced {r['qty']:g} ≤ {avail:g} received & unbilled ({p['grn']}) ✓")
        if F.get("grn") and not any(p["grn"] == F["grn"] for p in pol): lines.append(f"Invoice cites {F['grn']}, which is not a receipt on this PO")
        lab = "3-way ✓" if not short else f"{short} line(s) short"
        R("R22", ("review" if P["require_grn"] else "info") if short else "pass", f"{short} line(s) invoiced beyond what was received" if short else "every line is covered by a goods receipt",
          "invoiced qty ≤ received − billed" + ("" if P["require_grn"] else " (receipt not required by policy)"))
    run.out("grn", lab)
    run.io("grn", {"lines": len(F["line_results"]), "require_grn": P["require_grn"]}, {"short_lines": sum(1 for r in F["line_results"] if r.get("grn_short"))})
    done("grn", n0, lines)

    # 6a duplicates: file fingerprint, normalised number, and amount(+date)
    run.set("dup", "running"); n0 = n_flags()
    core = lambda n: re.sub(r"\D", "", n or "").lstrip("0")
    prior = [dict(r) for r in c.execute("select * from runs where vendor=? and decision in ('approved','review') and replay_of is null and id not in (?,?)", (vendor, run.id, run.replay_of or 0))] if vendor else []
    same_file = c.execute("select id,inv_no from runs where sha=? and replay_of is null and id not in (?,?) and decision in ('approved','review')", (F["sha"], run.id, run.replay_of or 0)).fetchone()
    dup = next((p for p in prior if F["invoice_no"] and core(p["inv_no"]) and core(p["inv_no"]) == core(F["invoice_no"])), None)
    mode = P["dup_mode"]
    near = None
    if mode != "relaxed" and total is not None:
        near = next((p for p in prior if abs((p["total"] or 0) - total) < 0.005 and (mode == "strict" or (F.get("date") and json.loads(p["data"] or "{}").get("fields", {}).get("date") == F["date"]))), None)
    lines = [f"Fingerprint SHA-256 {F['sha'][:12]}… — " + (f"identical file already processed as run #{same_file['id']}" if same_file else "file not seen before")]
    if same_file: run.flag("reject", f"This exact file was already processed (run #{same_file['id']}) — duplicate submission")
    R("R23", "reject" if same_file else "pass", f"identical to run #{same_file['id']}" if same_file else "SHA-256 not seen before", "file fingerprint must be new")
    if dup:
        run.flag("reject", f"Duplicate of previously processed invoice {dup['inv_no']} (${dup['total']:,.2f}) — same vendor, same number after normalising")
        lines.append(f"'{F['invoice_no']}' ≡ '{dup['inv_no']}' once prefixes/zeros/punctuation are stripped")
    elif near:
        run.flag("review", f"Possible duplicate: same vendor, amount" + ("" if mode == "strict" else " and date") + f" as {near['inv_no']} under a different number"); lines.append(f"Same amount (${total:,.2f})" + ("" if mode == "strict" else " and date") + f" as {near['inv_no']}")
    else: lines.append(f"Checked {len(prior)} prior invoice(s) for {vendor or 'vendor'} by number and by amount{'' if mode == 'strict' else '+date'}: no match" if mode != "relaxed" else f"Checked {len(prior)} prior invoice(s) by number only (relaxed policy)")
    R("R24", "reject" if dup else "pass", f"matches {dup['inv_no']} after normalising" if dup else f"no match among {len(prior)} prior invoice(s) from this vendor", "digits-only number, leading zeros stripped")
    R("R25", ("review" if near else "pass") if mode != "relaxed" else "na", (f"same amount as {near['inv_no']}" if near else "no look-alike found") if mode != "relaxed" else "switched off by policy (relaxed)",
      {"strict": "same vendor + same amount (any date)", "normal": "same vendor + same amount + same date", "relaxed": "off"}[mode])
    run.out("dup", "same file" if same_file else "duplicate" if dup else "possible dup" if near else "unique")
    run.io("dup", {"invoice_no": F["invoice_no"], "total": total, "strictness": mode}, {"prior_checked": len(prior), "duplicate": bool(same_file or dup), "look_alike": bool(near)})
    done("dup", n0, lines)

    # 6b fraud-risk score from every signal collected so far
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
    R("R26", "review" if band == "high" else "pass", f"score {score}/100 ({band})", f"hold at ≥ {RISK_HOLD}, escalate approval at ≥ {RISK_MED}")
    run.out("risk", f"{score}/100 {band}")
    run.io("risk", {"signals": len(run.risk)}, {"score": score, "band": band})
    done("risk", n0, lines)

    # 7a approval routing (authority matrix), GL coding and payment scheduling
    run.set("route", "running"); n0 = n_flags(); lines = []
    amt = abs(total or 0); level = next(i for i, (lim, _) in enumerate(AUTH) if lim is None or amt <= lim); why = f"{usd(amt)} ≤ {usd(AUTH[0][0])} AP limit" if level == 0 else f"{usd(amt)} exceeds the {usd(AUTH[level-1][0])} limit"
    if band == "medium" and level < 1: level, why = 1, f"medium risk score ({score}) escalates approval one level"
    role = AUTH[level][1]; F["route"] = {"role": role, "level": level, "reason": why}
    lines.append(f"Authority matrix: ≤{usd(AUTH[0][0])} auto · ≤{usd(AUTH[1][0])} Finance Manager · above → CFO")
    lines.append(f"Approver: {role} ({why})")
    if level > 0: run.flag("review", f"Needs {role} approval — {why}", kind="approval")
    R("R27", "review" if level > 0 else "pass", why, f"auto-approve ≤ {usd(AUTH[0][0])}; ≤ {usd(AUTH[1][0])} Finance Manager; above CFO")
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
    run.out("route", {0: "auto", 1: "Fin. Manager", 2: "CFO"}[level])
    run.io("route", {"total": total, "risk_band": band}, {"approver": role, "gl_lines": len(coding), "payment_due": pay.get("due")})
    done("route", n0, lines)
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
            if s["status"] == "pending" and s["key"] not in ("decide", "post"):
                s["status"] = "skip"; run.fill_na(s["key"], "skipped — an earlier stage stopped the run")
    run.set("decide", "running")
    F, ver = run.fields, run.policy["version"]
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
            nxt = "Send to AP reviewer" + (" and request missing info from the vendor." if asks else ".") + (f" Then {role} sign-off." if role and role != ROLES[0] else "")
    else:
        rej = [f for f in run.flags if f["level"] == "reject"]  # a duplicate explains a PO overrun, so lead with it
        summary = next((f for f in rej if f["text"].startswith(("Duplicate", "This exact file"))), rej[0])["text"]; nxt = "Do not pay. Notify vendor / procurement."
    email = None
    if asks:
        email = ("Subject: " + ("Credit note " if F.get("doc_type") == "credit_note" else "Invoice ") + (F.get("invoice_no") or "(no number)") + " — action needed\n\n"
                 f"Hello {F.get('vendor') or 'team'},\n\nWe could not process your document yet. Please send:\n" +
                 "\n".join(f"  • {a}" for a in dict.fromkeys(asks)) + "\n\nThanks,\nAccounts Payable")
    run.decision = d
    ev = [r for r in run.rules if r["status"] != "na"]
    cnt = {k: sum(r["status"] == k for r in ev) for k in ("pass", "review", "reject", "info")}
    why = [{"ok": False, "text": f"{r['name']} — {r['evidence']}"} for r in ev if r["status"] in ("reject", "review")] + \
          [{"ok": True, "text": f"{r['name']} — {r['evidence']}"} for r in ev if r["status"] == "pass"]
    run.result = {"decision": d, "summary": summary, "next": nxt, "email": email, "approver": role if d == "review" else None, "why": why, "counts": cnt, "policy": ver}
    run.out("decide", d.upper())
    run.io("decide", {"rules_evaluated": len(ev), "policy": f"v{ver}"}, {"decision": d, "passed": cnt["pass"], "for_review": cnt["review"], "rejected": cnt["reject"]})
    run.set("decide", {"approved": "ok", "review": "warn", "rejected": "fail"}[d],
            [f"Rules evaluated: {len(ev)} · passed {cnt['pass']} · for review {cnt['review']} · rejected {cnt['reject']} (policy v{ver})", f"{d.upper()}: {summary}"] +
            [("• " + f["text"]) for f in run.flags if f["level"] != "info"] + ["→ " + nxt])
    run.log(f"Decision: {d.upper()} — {summary}", {"approved": "ok", "review": "warn", "rejected": "err"}[d], "decide")
    # posting / parking
    run.set("post", "running")
    if d == "approved":
        je, jl = apply_posting(c, run.id, F, F.get("invoice_no") or run.fname); F["journal"] = jl; F["je"] = je
        run.out("post", je); run.io("post", {"decision": d}, {"journal_entry": je, "lines": len(jl)}); run.set("post", "ok", post_lines(je, jl, F))
    elif d == "review":
        run.out("post", "queued"); audit(c, run.id, "agent", "Parked in exception queue", summary); run.io("post", {"decision": d}, {"queue": "exceptions", "assigned_to": role if role and role != ROLES[0] else "AP reviewer"})
        run.set("post", "warn", [f"Parked in the exception queue → assigned to {role if role and role != ROLES[0] else 'AP reviewer'}", "No ledger posting until a person approves", "Approve or reject from the Exceptions page or the invoice review"])
    else:
        run.out("post", "blocked"); run.io("post", {"decision": d}, {"posted": False}); run.set("post", "fail", ["Blocked — nothing posted to the ledger", "Vendor to be notified"], error=summary)
    audit(c, run.id, "agent", f"Decision: {d.upper()}", summary + f" · policy v{ver}")
    run.status, run.ended = "done", time.time()
    c.execute("update runs set status='done',decision=?,vendor=?,inv_no=?,total=?,po=?,summary=?,data=?,sha=?,risk=?,approver=?,dur=? where id=?",
              (d, F.get("vendor_matched"), F.get("invoice_no"), F.get("total"), po, summary, json.dumps(run.public()), F.get("sha"),
               (F.get("risk") or {}).get("score"), run.result["approver"], run.ended - run.started, run.id))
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
    data["result"]["why"] = [{"ok": dec == "approved", "text": f"{'Approved' if dec == 'approved' else 'Rejected'} by a person" + (f": {note}" if note else "")}] + data["result"].get("why", [])
    data.setdefault("events", []).append({"ts": time.time(), "lvl": "ok" if dec == "approved" else "err", "stage": "decide", "msg": f"Manual {dec} by AP reviewer" + (f" — {note}" if note else "")})
    audit(c, rid, actor, f"{dec.capitalize()} (manual)", note or "no comment")
    c.execute("update runs set decision=?,summary=?,data=?,approver=null where id=?", (dec, summary, json.dumps(data), rid)); c.commit(); c.close()
    RUNS.pop(rid, None)
    return 200, {"ok": True, "decision": dec}


def start_run(path, fname, fast=False, policy_version=None, replay_of=None, overrides=None):
    c = db(); pol = get_policy(c, policy_version) or get_policy(c)
    rid = c.execute("insert into runs(filename,created,status,policy_version,replay_of) values(?,?,'running',?,?)", (fname, time.time(), pol["version"], replay_of)).lastrowid
    audit(c, rid, "system", "Received", f"{fname} · policy v{pol['version']}" + (f" · re-run of run #{replay_of}" if replay_of else ""))
    if overrides: audit(c, rid, "AP reviewer (you)", "Corrected extracted fields", json.dumps(overrides))
    c.commit(); c.close()
    run = RUNS[rid] = Run(rid, fname, 0.04 if fast else None, {"version": pol["version"], "values": pol["values"], "note": pol["note"], "created": pol["created"]}, replay_of, overrides)

    def go():
        try: process(run, path)
        except Exception as e:  # never leave a run hanging: mark the failing stage, send to a human
            traceback.print_exc()
            cur = next((x for x in run.stages if x["status"] == "running"), None)
            if cur: cur["status"], cur["lines"], cur["error"], cur["ended"] = "fail", [f"Unexpected error: {e}"], str(e), time.time()
            run.log(f"Unexpected error in '{cur['title'] if cur else 'pipeline'}': {e}", "err", cur["key"] if cur else None)
            run.flag("review", f"Unexpected error in '{cur['title'] if cur else 'pipeline'}': {e}")
            try: finish(run, db(), skip_rest=True)
            except Exception:
                traceback.print_exc()
                run.status, run.decision, run.ended = "done", "review", time.time()
                run.result = {"decision": "review", "summary": f"Pipeline error: {e}", "next": "Send to AP reviewer.", "email": None, "approver": None, "why": [], "counts": {}, "policy": pol["version"]}
                c2 = db(); c2.execute("update runs set status='done',decision='review',summary=?,data=? where id=?", (run.result["summary"], json.dumps(run.public()), rid)); c2.commit(); c2.close()
    threading.Thread(target=go, daemon=True).start()
    return rid


# ---------- http ----------
REVIEWERS = ["Priya Nair · AP Analyst", "Rahul Menon · Finance Manager", "Anita Shah · CFO office", "Admin (you)"]  # reviewer roster (configuration, not a user directory)
EXC = {"R01": "Processing failure", "R02": "Processing failure", "R03": "Processing failure", "R04": "Missing information", "R05": "Low extraction confidence", "R06": "Missing information",
       "R07": "Financial discrepancy", "R08": "Financial discrepancy", "R09": "Financial discrepancy", "R10": "Financial discrepancy", "R11": "Financial discrepancy", "R12": "Vendor mismatch",
       "R13": "Vendor mismatch", "R14": "Vendor mismatch", "R15": "Vendor mismatch", "R16": "Vendor mismatch", "R18": "PO not found", "R19": "Financial discrepancy", "R20": "Financial discrepancy",
       "R21": "Financial discrepancy", "R22": "GRN mismatch", "R23": "Duplicate invoice", "R24": "Duplicate invoice", "R25": "Duplicate invoice", "R26": "Approval / risk hold", "R27": "Approval / risk hold"}


def exception_types(j):
    out = []
    for r in j.get("rules") or []:
        if r["status"] in ("review", "reject"):
            t = EXC.get(r["id"])
            if r["id"] == "R18" and "unambiguous" in r["evidence"]: t = "Multiple possible PO matches"
            if t and t not in out: out.append(t)
    if any(str(f.get("text", "")).startswith("Unexpected error") for f in j.get("flags") or []) and "Processing failure" not in out: out.append("Processing failure")
    return out


def api_runs():
    c = db()
    rows = [dict(r) for r in c.execute("select id,filename,created,status,decision,vendor,inv_no,total,po,summary,risk,approver,policy_version,dur,replay_of,assignee,"
                                       "(select count(*) from audit a where a.run_id=runs.id and a.event like '%(manual)') as manual, "
                                       "case when decision in ('review','rejected') then data end as d "
                                       "from runs where seed=0 order by id desc limit 500")]
    c.close()
    for r in rows:
        d = r.pop("d", None); r["types"] = []
        if d:
            try: r["types"] = exception_types(json.loads(d))
            except ValueError: pass
    return rows


def api_state():
    c = db()
    pos = [dict(r) for r in c.execute("select * from pos order by po")]
    for p in pos:
        p["lines"] = [dict(r) for r in c.execute("select * from po_lines where po=? order by line", (p["po"],))]
        p["invoices"] = [dict(r) for r in c.execute("select id,inv_no,total,decision,seed,created from runs where po=? and decision='approved' order by id", (p["po"],))]
    pay = [dict(r) for r in c.execute("select * from payments order by pay_by limit 50")]
    c.close()
    return {"pos": pos, "vendors": vendors(), "payments": pay, "samples": sorted(f for f in os.listdir(SAMPLES) if f.endswith(".pdf")), "reviewers": REVIEWERS,
            "phases": [{"id": i, "title": t, "sub": sb, "stages": st} for i, t, sb, st in PHASES], "stages": [{"key": k, "title": t} for k, t in STAGES],
            "rules": [{"id": k, "stage": v[0], "name": v[1]} for k, v in RULES.items()]}


def api_overview():
    c = db()
    rows = [dict(r) for r in c.execute("select id,filename,created,decision,vendor,total,risk,data,dur,status,"
                                       "(select count(*) from audit a where a.run_id=runs.id and a.event like '%(manual)') as manual from runs where seed=0 and status='done'")]
    c.close()
    by = {"approved": 0, "review": 0, "rejected": 0}; reasons = {}; vend = {}; failed = []; types = {}; rc = {}; over = 0.0; over_n = 0
    for r in rows:
        by[r["decision"]] = by.get(r["decision"], 0) + 1
        try: d = json.loads(r["data"])
        except (ValueError, TypeError): d = {}
        for ru in d.get("rules", []):
            if ru["status"] in ("review", "reject"):
                rc[ru["id"]] = rc.get(ru["id"], 0) + 1
                if r["decision"] in ("review", "rejected"): reasons[FAILS.get(ru["id"], ru["name"])] = reasons.get(FAILS.get(ru["id"], ru["name"]), 0) + 1
        for t in exception_types(d): types[t] = types.get(t, 0) + 1
        for rec in (d.get("fields") or {}).get("recon") or []:
            if rec["field"] == "Total" and rec["status"] == "over": over += rec["delta"]; over_n += 1
        st = {s["key"]: s for s in d.get("stages", [])}
        if (st.get("intake") or {}).get("status") == "fail" or any(str(f.get("text", "")).startswith("Unexpected error") for f in d.get("flags", [])):
            failed.append({"id": r["id"], "filename": r["filename"], "error": (st.get("intake") or {}).get("error") or d.get("result", {}).get("summary")})
        r["_d"] = d
        if r["vendor"]: v = vend.setdefault(r["vendor"], [0, 0.0]); v[0] += 1; v[1] += r["total"] or 0
    n = len(rows); stp = sum(1 for r in rows if r["decision"] == "approved" and not r["manual"])
    today = datetime.date.today(); daily = []
    for i in range(13, -1, -1):
        d0 = today - datetime.timedelta(days=i); day = [r for r in rows if datetime.date.fromtimestamp(r["created"]) == d0]; ds = [r["dur"] for r in day if r["dur"]]
        daily.append({"date": d0.isoformat(), **{k: sum(r["decision"] == k for r in day) for k in ("approved", "review", "rejected")},
                      "value": round(sum(r["total"] or 0 for r in day if r["decision"] == "approved"), 2), "avg_dur": round(sum(ds) / len(ds), 1) if ds else None})
    durs = [r["dur"] for r in rows if r["dur"]]; risks = [r["risk"] for r in rows if r["risk"] is not None]
    running = [{"id": rid, "filename": x.fname, "done": sum(1 for s in x.stages if s["status"] not in ("pending", "running")), "total": len(x.stages),
                "stage": next((s["title"] for s in x.stages if s["status"] == "running"), "starting")} for rid, x in list(RUNS.items()) if x.status == "running"]
    return {"n": n, "by": by, "value_approved": round(sum(r["total"] or 0 for r in rows if r["decision"] == "approved"), 2), "stp": stp,
            "avg_dur": round(sum(durs) / len(durs), 1) if durs else None, "avg_risk": round(sum(risks) / len(risks)) if risks else None,
            "success_rate": round(100 * (n - len(failed)) / n, 1) if n else None, "failed": failed[-5:], "failed_n": len(failed), "running": running,
            "reasons": sorted(reasons.items(), key=lambda x: -x[1])[:7], "types": sorted(types.items(), key=lambda x: -x[1]),
            "vendors": sorted(([k, v[0], round(v[1], 2)] for k, v in vend.items()), key=lambda x: -x[2])[:8], "daily": daily,
            "dur_series": [{"id": r["id"], "dur": round(r["dur"], 1), "decision": r["decision"]} for r in sorted(rows, key=lambda r: r["id"]) if r["dur"]][-30:],
            "discrepancy": {"over_total": round(over, 2), "over_n": over_n, "math": sum(rc.get(k, 0) for k in ("R08", "R09", "R10", "R11")), "po_balance": rc.get("R19", 0),
                            "lines": rc.get("R20", 0) + rc.get("R21", 0), "grn": rc.get("R22", 0)},
            "dups": {"checked": n, "file": rc.get("R23", 0), "number": rc.get("R24", 0), "lookalike": rc.get("R25", 0)}}


def api_health():
    import pypdf
    out = []
    t = time.time(); txt = ""; ok, err = True, None
    try:
        f = next(x for x in sorted(os.listdir(SAMPLES)) if x.endswith(".pdf")); txt = PdfReader(f"{SAMPLES}/{f}").pages[0].extract_text() or ""; ok = len(txt) > 20
    except Exception as e: ok, err = False, str(e)
    out.append({"key": "reader", "name": "PDF reader", "status": "ok" if ok else "down", "detail": err or f"pypdf {pypdf.__version__} · read a test page in {round((time.time() - t) * 1000)} ms"})
    out.append({"key": "ocr", "name": "OCR", "status": "off", "detail": "Not enabled in this build — scanned PDFs are routed to a person"})
    t = time.time(); ok2 = False
    try: ok2 = bool(extract(txt)["vendor"])
    except Exception as e: err = str(e)
    out.append({"key": "extract", "name": "Extraction engine", "status": "ok" if ok2 else "down", "detail": f"Rule-based" + (f" + {GEMINI_MODELS[0]} fallback for unknown layouts" if GEMINI_KEY else " (no LLM)") + f" · parsed a test invoice in {round((time.time() - t) * 1000)} ms"})
    t = time.time()
    try: c = db(); n = c.execute("select count(*) from runs").fetchone()[0]; c.close(); out.append({"key": "db", "name": "Database", "status": "ok", "detail": f"SQLite · {n} runs · query {round((time.time() - t) * 1000, 1)} ms"})
    except Exception as e: out.append({"key": "db", "name": "Database", "status": "down", "detail": str(e)})
    act = sum(1 for x in RUNS.values() if x.status == "running")
    out.append({"key": "workers", "name": "Background workers", "status": "ok", "detail": f"{act} running · {threading.active_count()} threads alive"})
    return {"services": out, "ok": all(x["status"] != "down" for x in out), "ts": time.time()}


def run_payload(rid):
    if rid in RUNS:
        for _ in range(6):  # the worker thread may add keys while we serialise; take a consistent copy
            try: j = json.loads(json.dumps(RUNS[rid].public())); break
            except RuntimeError: time.sleep(0.01)
        else: return None
    else:
        r = db().execute("select data from runs where id=?", (rid,)).fetchone()
        if not (r and r[0]): return None
        j = json.loads(r[0])
    c = db()
    j["audit"] = [dict(r) for r in c.execute("select ts,actor,event,detail from audit where run_id=? order by id", (rid,))]
    a = c.execute("select assignee, replay_of from runs where id=?", (rid,)).fetchone(); j["assignee"], j["replay_of"] = (a[0], a[1]) if a else (None, None)
    c.close(); j["exc_types"] = exception_types(j); return j


def find_file(fname):
    for d in (SAMPLES, UPLOADS):
        if os.path.exists(f"{d}/{fname}"): return f"{d}/{fname}"


def review_action(kind, j):
    """assign / note / correct: every action is stored on the run and in the audit trail."""
    try: rid = int(j.get("id", 0))
    except (TypeError, ValueError): return 400, {"error": "Bad request."}
    c = db(); r = c.execute("select filename,decision from runs where id=? and seed=0", (rid,)).fetchone()
    if not r: c.close(); return 404, {"error": "Run not found."}
    actor = "AP reviewer (you)"
    if kind == "assign":
        who = str(j.get("reviewer") or "").strip()[:60]
        c.execute("update runs set assignee=? where id=?", (who or None, rid)); audit(c, rid, actor, "Assigned reviewer" if who else "Unassigned", who); c.commit(); c.close(); return 200, {"ok": True}
    if kind == "note":
        t = str(j.get("note") or "").strip()[:500]
        if not t: c.close(); return 400, {"error": "The note is empty."}
        audit(c, rid, actor, "Review note", t); c.commit(); c.close(); return 200, {"ok": True}
    c.close()  # correct: re-run the pipeline on the corrected values
    ov = {k: v for k, v in (j.get("fields") or {}).items() if k in ("vendor", "invoice_no", "date", "po", "total", "subtotal", "tax", "currency") and str(v).strip()}
    if not ov: return 400, {"error": "Enter at least one corrected value."}
    path = find_file(r[0])
    if not path: return 404, {"error": "The original file is no longer available."}
    n = start_run(path, r[0], bool(j.get("fast")), None, rid, ov)
    c = db(); audit(c, rid, actor, "Correction submitted", f"re-run as run #{n}: " + ", ".join(ov)); c.commit(); c.close()
    return 200, {"id": n}


def report_html(j):
    e = lambda x: _html.escape(str(x if x is not None else "—")); F, R = j.get("fields") or {}, j.get("result") or {}; d = j.get("decision") or "review"
    col = {"approved": "#1e9e6a", "review": "#d98e04", "rejected": "#d6455d"}[d]
    rules = "".join(f"<tr><td class=s style='color:{ {'pass':'#1e9e6a','review':'#d98e04','reject':'#d6455d'}.get(r['status'], '#888') }'>{e(r['status'].upper())}</td><td>{e(r['name'])}</td><td>{e(r['evidence'])}</td><td class=m>{e(r['threshold'])}</td></tr>" for r in j.get("rules", []) if r["status"] != "na")
    aud = "".join(f"<li><b>{e(a['event'])}</b> — {e(a['actor'])} {e(a['detail'])} <span class=m>{e(time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(a['ts'])))}</span></li>" for a in j.get("audit", []))
    fl = "".join(f"<tr><td>{e(r['label'])}</td><td>{e(r['value'])}</td><td>{r['conf']}%</td><td class=m>{e((r.get('src') or {}).get('line'))}</td></tr>" for r in F.get("field_report", []) if r.get("value") is not None)
    pv = (j.get("policy") or {}).get("version")
    return f"""<!doctype html><meta charset=utf-8><title>Decision report — run {j['id']}</title><style>body{{font:14px/1.5 -apple-system,Segoe UI,Inter,sans-serif;color:#1d1730;max-width:900px;margin:40px auto;padding:0 24px}}h1{{font-size:28px;margin:0}}h2{{font-size:13px;letter-spacing:.12em;text-transform:uppercase;color:#6b4ee6;margin:30px 0 8px}}table{{border-collapse:collapse;width:100%}}td{{border-bottom:1px solid #eee;padding:7px 8px;vertical-align:top}}.s{{font-weight:700;white-space:nowrap}}.m{{color:#888;font-size:12px}}.d{{display:inline-block;padding:6px 16px;border-radius:99px;color:#fff;background:{col};font-weight:700;letter-spacing:.06em}}</style>
<p class=m>iloveinvoice · decision report · run #{j['id']} · policy v{pv}</p><h1>{e(F.get('vendor_matched') or F.get('vendor'))} · {e(usd(F.get('total')))}</h1><p><span class=d>{ {'approved':'APPROVED','review':'NEEDS REVIEW','rejected':'REJECTED'}[d] }</span></p><p>{e(R.get('summary'))}</p><p class=m>Invoice {e(F.get('invoice_no'))} · PO {e(F.get('po_matched') or F.get('po'))} · file {e(j.get('filename'))} · risk {e((F.get('risk') or {}).get('score'))}/100 · next step: {e(R.get('next'))}</p>
<h2>Why this decision</h2><table>{''.join(f"<tr><td>{'✓' if w['ok'] else '✗'}</td><td>{e(w['text'])}</td></tr>" for w in R.get('why', []))}</table><h2>Rules evaluated</h2><table>{rules}</table><h2>Extracted fields</h2><table>{fl}</table><h2>Audit trail</h2><ul>{aud}</ul>"""


class H(BaseHTTPRequestHandler):
    def send(self, code, body, ctype="application/json", extra=None):
        b = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Cache-Control", "no-cache")
        for k, v in (extra or {}).items(): self.send_header(k, v)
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
        m = re.match(r"^/static/([\w.\-]+\.(css|js|svg))$", p)
        if m and os.path.exists(f"{ROOT}/app/static/{m[1]}"):
            return self.send(200, open(f"{ROOT}/app/static/{m[1]}", "rb").read(), {"css": "text/css", "js": "text/javascript", "svg": "image/svg+xml"}[m[2]] + "; charset=utf-8")
        if p == "/api/state": return self.send(200, api_state())
        if p == "/api/policy": return self.send(200, api_policy())
        if p in ("/api/overview", "/api/analytics"): return self.send(200, api_overview())
        if p == "/api/health": return self.send(200, api_health())
        m = re.match(r"^/api/report/(\d+)$", p)
        if m:
            j = run_payload(int(m[1]))
            if not j or j.get("status") != "done": return self.send(404, {"error": "Report not available"})
            return self.send(200, report_html(j).encode(), "text/html; charset=utf-8", {"Content-Disposition": f'attachment; filename="decision-report-run-{m[1]}.html"'})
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
        if u.path == "/api/policy":
            try: j = json.loads(body or b"{}")
            except ValueError: return self.send(400, {"error": "Bad request."})
            code, out = save_policy(j); return self.send(code, out)
        if u.path in ("/api/assign", "/api/note", "/api/correct"):
            try: j = json.loads(body or b"{}")
            except ValueError: return self.send(400, {"error": "Bad request."})
            code, out = review_action(u.path.split("/")[-1].replace("correct", "correct"), j); return self.send(code, out)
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
            return self.send(200, {"id": start_run(path, name, fast, int(q["policy"][0]) if q.get("policy", [""])[0].isdigit() else None)})
        if u.path == "/api/retry":
            r = db().execute("select filename from runs where id=? and seed=0", (int(q.get("id", ["0"])[0]),)).fetchone()
            if r:
                for d in (SAMPLES, UPLOADS):
                    if os.path.exists(f"{d}/{r[0]}"): return self.send(200, {"id": start_run(f"{d}/{r[0]}", r[0], q.get("fast", ["0"])[0] == "1", int(q["policy"][0]) if q.get("policy", [""])[0].isdigit() else None, int(q["id"][0]))})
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
