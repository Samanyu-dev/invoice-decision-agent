"""Generates realistic multi-page invoice PDFs + master data (vendors, PO lines, goods receipts, history).
Dates are relative to today so the samples never go stale. Run: .venv/bin/python app/gen_samples.py"""
import csv, datetime as dt, os
from reportlab.lib.colors import HexColor, white, black
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SD, D = f"{ROOT}/samples", f"{ROOT}/data"
os.makedirs(SD, exist_ok=True); os.makedirs(D, exist_ok=True)
for f in os.listdir(SD):
    if f.endswith(".pdf"): os.remove(f"{SD}/{f}")
TODAY = dt.date.today()
def ago(n): return TODAY - dt.timedelta(days=n)
def last_sunday(): d = ago(3); return d - dt.timedelta(days=(d.weekday() - 6) % 7)

# ---- master data ----------------------------------------------------------------------------------------------------
# key: (name, gstin, status, bank_acct, bank, ifsc, tier, since, terms_days, gl, expected_tax%, brand colour, address)
V = {
 "acme": ("Acme Supplies Pvt Ltd", "27AAACA1234F1Z5", "approved", "50200012345678", "HDFC Bank", "HDFC0001234", "low", "2021-03-14", 30, "5100", 18, "#1f6f43", "12 Industrial Area, Phase II, Pune 411019"),
 "nw":   ("Northwind Logistics", "29AABCN5678K1Z2", "approved", "60100098765432", "ICICI Bank", "ICIC0004321", "low", "2020-08-02", 45, "5400", 0, "#1d4e89", "88 Dock Road, Ballard Estate, Mumbai 400001"),
 "bl":   ("Brightline Media", "07AABCB9012M1Z9", "approved", "91700011223344", "Axis Bank", "UTIB0002211", "medium", "2023-05-20", 30, "5600", 18, "#7a2e8e", "5 Studio Lane, Hauz Khas, New Delhi 110016"),
 "gx":   ("Globex Cloud Services", "06AAACG3456P1Z1", "approved", "33300055667788", "State Bank of India", "SBIN0005566", "low", "2022-01-10", 30, "5300", 18, "#0e7c86", "Cyber Hub, DLF Phase 3, Gurugram 122002"),
 "in":   ("Initech Software", "33AAACI7890Q1Z4", "approved", "44400099887766", "Kotak Mahindra Bank", "KKBK0003344", "medium", "2024-09-30", 30, "5300", 0, "#b4531a", "9 Tech Park, OMR, Chennai 600096"),
 "vt":   ("Vertex Industrial Tools", "24AAACV4455R1Z8", "approved", "71200033445566", "Bank of Baroda", "BARB0ANDHER", "low", "2019-06-11", 30, "5200", 18, "#8a1c2b", "Plot 14, GIDC Estate, Vadodara 390010"),
 "or":   ("Orbit Packaging Co", "19AAACO7788L1Z3", "approved", "82300044556677", "Yes Bank", "YESB0000123", "medium", ago(26).isoformat(), 15, "5100", 0, "#c2410c", "Unit 7, Salt Lake Sector V, Kolkata 700091"),
 "sh":   ("Shadow Traders", "00ZZZZZ0000Z0Z0", "blocked", "00000000000000", "Unknown", "XXXX0000000", "high", "2024-01-01", 0, "5500", 0, "#444444", "Unit 4, Somewhere"),
}
with open(f"{D}/vendors.csv", "w", newline="") as f:
    w = csv.writer(f); w.writerow(["name", "tax_id", "status", "bank_acct", "bank", "ifsc", "tier", "since", "terms_days", "gl", "expected_tax"])
    for v in V.values(): w.writerow(v[:11])

# PO lines: po, line, sku, desc, qty, unit, tax%, billed_qty, received_qty, grn
POL = [
 ("PO-1001", 1, "PKG-FILM-20", "Packaging film rolls", 40, 85.00, 18, 0, 40, "GRN-7001"),
 ("PO-1001", 2, "PKG-WRAP-11", "Pallet wrap", 20, 30.00, 18, 0, 20, "GRN-7001"),
 ("PO-1002", 1, "FRT-TRIP", "Freight service (per trip)", 20, 1000.00, 0, 8, 20, "GRN-7102"),
 ("PO-1003", 1, "MKT-Q4-PROD", "Q4 campaign production", 1, 5084.75, 18, 1, 1, "GRN-6903"),
 ("PO-1004", 1, "CLD-HOST", "Managed hosting package", 1, 2669.49, 18, 0, 1, "GRN-7210"),
 ("PO-1005", 1, "SW-LIC-ANN", "Annual licence", 1, 7500.00, 0, 0, 1, "GRN-7301"),
 ("PO-1005", 2, "SW-IMP-SVC", "Implementation services", 5, 500.00, 0, 0, 5, "GRN-7302"),
 ("PO-1006", 1, "VT-DRL-01", "Industrial drill set", 20, 450.00, 18, 0, 20, "GRN-7410"),
 ("PO-1006", 2, "VT-GRD-02", "Angle grinder", 30, 220.00, 18, 0, 18, "GRN-7411"),   # only 18 of 30 delivered
 ("PO-1008", 1, "PKG-BOX-10", "Corrugated shipping box", 500, 4.00, 18, 0, 500, "GRN-7520"),
 ("PO-1008", 2, "PKG-TAPE-05", "Packing tape roll", 200, 1.50, 18, 0, 200, "GRN-7520"),
 ("PO-1009", 1, "CLD-RSV-01", "Reserved compute, annual", 1, 15254.24, 18, 0, 1, "GRN-7601"),
 ("PO-1011", 1, "PKG-CRATE-XL", "Export crate (XL)", 50, 199.00, 0, 0, 50, "GRN-7702"),
]
PO_HDR = {  # po -> (vendor, billed_to_date, cost_centre, buyer)
 "PO-1001": ("Acme Supplies Pvt Ltd", 0, "CC-OPS-210", "R. Menon"), "PO-1002": ("Northwind Logistics", 8000.00, "CC-LOG-110", "S. Iyer"),
 "PO-1003": ("Brightline Media", 6000.00, "CC-MKT-300", "A. Kapoor"), "PO-1004": ("Globex Cloud Services", 0, "CC-IT-150", "D. Rao"),
 "PO-1005": ("Initech Software", 0, "CC-IT-150", "D. Rao"), "PO-1006": ("Vertex Industrial Tools", 0, "CC-OPS-220", "R. Menon"),
 "PO-1008": ("Acme Supplies Pvt Ltd", 0, "CC-OPS-210", "R. Menon"), "PO-1009": ("Globex Cloud Services", 0, "CC-IT-150", "D. Rao"),
 "PO-1011": ("Orbit Packaging Co", 0, "CC-OPS-230", "S. Iyer")}
with open(f"{D}/po_lines.csv", "w", newline="") as f:
    w = csv.writer(f); w.writerow(["po", "line", "sku", "desc", "qty", "unit", "tax", "billed_qty", "received_qty", "grn"]); w.writerows(POL)
with open(f"{D}/pos.csv", "w", newline="") as f:
    w = csv.writer(f); w.writerow(["po", "vendor", "amount", "billed", "currency", "cost_center", "buyer"])
    for po, (vn, billed, cc, by) in PO_HDR.items():
        ls = [(round(q * u, 2), t) for p, _, _, _, q, u, t, _, _, _ in POL if p == po]  # tax per rate group, exactly as the invoices compute it
        amt = round(sum(a for a, _ in ls) + sum(round(sum(a for a, t2 in ls if t2 == t) * t / 100, 2) for t in {t for _, t in ls}), 2)
        w.writerow([po, vn, f"{amt:.2f}", f"{billed:.2f}", "USD", cc, by])
BL_DATE = ago(41).isoformat()
with open(f"{D}/history.csv", "w", newline="") as f:  # prior invoices already in AP (duplicate detection)
    w = csv.writer(f); w.writerow(["vendor", "invoice_no", "total", "date", "po"])
    w.writerow(["Brightline Media", "INV-88213", "6000.00", BL_DATE, "PO-1003"])
    w.writerow(["Northwind Logistics", "NW-2026-0417", "8000.00", ago(64).isoformat(), "PO-1002"])


# ---- PDF rendering --------------------------------------------------------------------------------------------------
def money(x): return f"{x:,.2f}"
def fmt(d, style): return {"iso": d.isoformat(), "dMy": d.strftime("%d %b %Y"), "dmy": d.strftime("%d/%m/%Y"), "Mdy": d.strftime("%B %d, %Y").replace(" 0", " ")}[style]
TERMS = ["Payment is due by the date shown above; late payments attract interest at 1.5% per month.",
         "Goods remain the property of the supplier until paid for in full.",
         "Claims for shortages or damage must be raised within 7 days of delivery.",
         "All disputes are subject to the jurisdiction of the courts at the supplier's registered city.",
         "Prices are exclusive of any taxes that are not itemised on the first page.",
         "Remittance by bank transfer only; cheques are not accepted. Quote the document reference with every payment."]


def invoice(fname, vk, layout, no, date, po, items, *, doc="TAX INVOICE", terms=None, bank=None, taxid=True, no_no=False, no_date=False,
            S="$", cur="USD", ship=0.0, disc=0.0, grn=None, dn=None, dstyle="iso", note=None, due_days=None, gstin=None):
    """items: (sku, desc, qty, unit, tax%[, printed_amount]). layout A = table, C = narrative rows, B = one bundled line (tax embedded)."""
    name, master_gstin, _, acct, bname, ifsc, _, _, tdays, _, _, col, addr = V[vk]
    if bank: acct = bank
    gstin_pdf = gstin or master_gstin
    rows = [(s, d, q, u, t, (a[0] if a else round(q * u, 2))) for s, d, q, u, t, *a in items]
    sub = round(sum(r[5] for r in rows), 2); dsc = round(sub * disc / 100, 2)
    taxes = {}
    for _, _, _, _, t, a in rows: taxes[t] = taxes.get(t, 0) + a * (1 - disc / 100) * t / 100
    taxes = {t: round(v, 2) for t, v in taxes.items() if t}
    total = round(sub - dsc + ship + sum(taxes.values()), 2)
    credit = doc == "CREDIT NOTE"
    tdays = tdays if terms is None else None
    terms_s = terms or f"Net {tdays}"
    due = date + dt.timedelta(days=due_days if due_days is not None else (tdays if tdays is not None else 30))
    npages = 2 if credit else 3
    c = canvas.Canvas(f"{SD}/{fname}", pagesize=A4); c.setTitle(f"{doc.title()} {no}"); c.setAuthor(name)
    W, H = A4

    def band():
        c.setFillColor(HexColor(col)); c.rect(0, H - 100, W, 100, fill=1, stroke=0)
        c.setFillColor(white); c.setFont("Helvetica-Bold", 20); c.drawString(40, H - 38, name)
        c.setFont("Helvetica", 9); c.drawString(40, H - 64, addr)
        if taxid: c.drawString(40, H - 80, f"GSTIN: {gstin_pdf}  |  PAN: {gstin_pdf[2:12]}")
        c.setFillColor(black)

    def footer(p):
        c.setStrokeColor(HexColor("#cccccc")); c.line(40, 44, W - 40, 44); c.setFont("Helvetica", 8); c.setFillColor(HexColor("#666666"))
        c.drawString(40, 31, f"{name}  ·  computer-generated document  ·  page {p} of {npages}"); c.setFillColor(black)

    def txt(x, y, s, size=10, font="Helvetica", colr=black):
        c.setFont(font, size); c.setFillColor(colr); c.drawString(x, y, s); c.setFillColor(black)

    # ---- page 1 ----
    band(); y = H - 126
    txt(40, y, doc, 16, "Helvetica-Bold", HexColor(col)); y -= 24
    if not no_no: txt(40, y, (f"Credit Note No: {no}" if credit else f"Invoice No: {no}") if layout != "C" else f"Ref: {no}", 10.5, "Helvetica-Bold"); y -= 15
    if not no_date: txt(40, y, ("Issued: " if layout == "C" else "Invoice Date: ") + fmt(date, dstyle)); y -= 15
    if layout != "B" and not no_date: txt(40, y, f"Due Date: {due.isoformat()}"); y -= 15
    txt(40, y, f"Payment Terms: {terms_s}"); y -= 15
    if po: txt(40, y, f"Your order ref: {po}" if layout == "C" else f"PO Number: {po}"); y -= 15
    if dn: txt(40, y, f"Delivery Note: {dn}"); y -= 15
    if grn: txt(40, y, f"Goods Receipt Ref: {grn}"); y -= 15
    txt(40, y, f"Currency: {cur}"); y -= 22
    txt(40, y, "Bill To: Zenith Retail Ltd, 21 Commerce Park, Bengaluru 560001", 9.5); y -= 13
    txt(40, y, "Ship To: Zenith Retail Ltd - Central Warehouse, Hosur Road, Bengaluru", 9.5); y -= 26
    if layout == "A":
        c.setFillColor(HexColor("#eef2ef")); c.rect(36, y - 6, W - 72, 20, fill=1, stroke=0)
        txt(40, y, f"{'#':<3}{'SKU':<14}{'Description':<31}{'Qty':>5} {'UoM':<4}{'Unit price':>12}{'Tax':>6}{'Amount':>14}", 8, "Courier-Bold"); y -= 20
        for i, (s, d, q, u, t, a) in enumerate(rows, 1):
            if i % 2 == 0: c.setFillColor(HexColor("#f7f9f7")); c.rect(36, y - 6, W - 72, 17, fill=1, stroke=0)
            qs = f"{q:g}"
            txt(40, y, f"{i:<3}{s:<14}{d[:30]:<31}{qs:>5} {'EA':<4}{S + money(u):>12}{str(t) + '%':>6}{S + money(a):>14}", 8, "Courier"); y -= 17
        c.setStrokeColor(HexColor("#bbbbbb")); c.line(36, y + 8, W - 36, y + 8); y -= 14
    elif layout == "C":
        for s, d, q, u, t, a in rows:
            txt(40, y, f"[{s}] {d} - {q:g} x {S}{money(u)} = {S}{money(a)}"); y -= 16
        y -= 10
    else:
        txt(40, y, f"Services as per agreement (bundled)   {S}{money(total)}"); y -= 26
    if layout != "B":
        txt(40, y, f"{'Net' if layout == 'C' else 'Subtotal'}: {S}{money(sub)}"); y -= 15
        if dsc: txt(40, y, f"Discount ({disc:g}%): -{S}{money(dsc)}"); y -= 15
        if ship: txt(40, y, f"Shipping & Handling: {S}{money(ship)}"); y -= 15
        for t, v in taxes.items(): txt(40, y, f"{'GST' if layout == 'C' else 'Tax'} {t:g}%: {S}{money(v)}" if layout == "C" else f"Tax ({t:g}%): {S}{money(v)}"); y -= 15
        y -= 4
        label = "Total Credit" if credit else ("Amount Due" if layout == "C" else "Total Due")
        txt(40, y, f"{label}: {S}{money(total)}", 13, "Helvetica-Bold", HexColor(col))
    else:
        txt(40, y, f"Total (incl. {int(max(taxes) if taxes else 18)}% VAT): {S}{money(total)}", 13, "Helvetica-Bold", HexColor(col))
    footer(1); c.showPage()

    # ---- page 2: payment details + remittance advice ----
    band(); y = H - 126
    txt(40, y, "Payment details", 14, "Helvetica-Bold", HexColor(col)); y -= 22
    if credit:
        txt(40, y, "This credit note will be applied against your next payment run."); y -= 16
        txt(40, y, "No payment is required from your side."); y -= 24
    else:
        txt(40, y, "Bank Details (for remittance)", 10, "Helvetica-Bold"); y -= 16
        txt(40, y, f"Beneficiary: {name}"); y -= 14; txt(40, y, f"Bank: {bname}"); y -= 14
        txt(40, y, f"Account No: {acct}"); y -= 14; txt(40, y, f"IFSC: {ifsc}"); y -= 22
    if note: txt(40, y, note, 10, "Helvetica-Bold", HexColor("#9a1c1c")); y -= 24
    txt(40, y, "Remittance advice", 12, "Helvetica-Bold"); y -= 18
    c.setStrokeColor(HexColor("#999999")); c.setDash(3, 3); c.rect(36, y - 92, W - 72, 100, fill=0); c.setDash()
    txt(48, y - 8, f"Please quote: {no}", 10); txt(48, y - 24, f"Remitter: Zenith Retail Ltd  ->  Payee: {name}", 10)
    txt(48, y - 40, f"Payment due: {due.isoformat()}", 10)
    txt(48, y - 58, f"{'Credit' if credit else 'Amount'} Due: {S}{money(total)}", 11, "Helvetica-Bold"); y -= 118
    txt(40, y, "Contact: accounts@" + name.lower().split()[0] + ".example  ·  +91 20 5550 0147", 9)
    footer(2); c.showPage()

    # ---- page 3: terms & conditions + delivery acknowledgement ----
    if not credit:
        band(); y = H - 126
        txt(40, y, "Terms and conditions", 14, "Helvetica-Bold", HexColor(col)); y -= 22
        for i, t in enumerate(TERMS, 1): txt(40, y, f"{i}. {t}", 9); y -= 15
        y -= 14; txt(40, y, "Proof of delivery", 12, "Helvetica-Bold"); y -= 18
        txt(40, y, "Received in good condition by: ______________________    Signature: ______________", 9); y -= 16
        txt(40, y, "Carrier: Blue Dart Freight    Vehicle: MH-12-QX-4471", 9)
        footer(3); c.showPage()
    c.save(); return total


def statement(fname, vk):
    name, gstin, _, acct, bname, ifsc, _, _, _, _, _, col, addr = V[vk]
    c = canvas.Canvas(f"{SD}/{fname}", pagesize=A4); W, H = A4
    c.setFillColor(HexColor(col)); c.rect(0, H - 92, W, 92, fill=1, stroke=0); c.setFillColor(white)
    c.setFont("Helvetica-Bold", 20); c.drawString(40, H - 38, name); c.setFont("Helvetica", 9); c.drawString(40, H - 64, addr); c.setFillColor(black)
    y = H - 126; c.setFont("Helvetica-Bold", 16); c.drawString(40, y, "STATEMENT OF ACCOUNT"); y -= 22
    c.setFont("Helvetica", 10)
    for s in [f"Statement date: {TODAY.isoformat()}", "Customer: Zenith Retail Ltd", "", "Document         Date         Amount      Status"]:
        c.drawString(40, y, s); y -= 15
    for n, d, a, st in [("ACM-2026-0931", ago(13), 4720.00, "Open"), ("ACM-2026-0944", ago(8), 2714.00, "Open"), ("ACM-2026-0877", ago(40), 1980.50, "Paid")]:
        c.setFont("Courier", 9); c.drawString(40, y, f"{n:<16}{d.isoformat():<13}{money(a):>10}   {st}"); y -= 15
    y -= 10; c.setFont("Helvetica-Bold", 11); c.drawString(40, y, f"Closing balance: ${money(7434.00)}")
    c.setFont("Helvetica", 8); c.drawString(40, 31, "This statement lists open items for reconciliation only and is not a request for payment."); c.save()


def scanned(fname, lines):
    img = Image.new("L", (1000, 760), 244); d = ImageDraw.Draw(img); f = ImageFont.load_default(size=24)
    for i, t in enumerate(lines): d.text((40, 40 + i * 38), t, fill=40, font=f)
    img = img.rotate(0.9, fillcolor=244); img.save(f"{SD}/_tmp.png")
    c = canvas.Canvas(f"{SD}/{fname}", pagesize=A4); c.drawImage(f"{SD}/_tmp.png", 40, 380, width=515, height=392); c.save(); os.remove(f"{SD}/_tmp.png")


Y = TODAY.year
invoice("01_happy_acme.pdf", "acme", "A", f"ACM-{Y}-0931", ago(13), "PO-1001",
        [("PKG-FILM-20", "Packaging film rolls", 40, 85.00, 18), ("PKG-WRAP-11", "Pallet wrap", 20, 30.00, 18)], terms="2/10 Net 30", grn="GRN-7001", dn="DN-44821")
invoice("02_split_po_northwind.pdf", "nw", "C", f"NW-{Y}-0533", ago(11), "PO-1002", [("FRT-TRIP", "Freight, batch 2", 7, 1000.00, 0)], dstyle="dMy")
invoice("03_overbill_northwind.pdf", "nw", "C", f"NW-{Y}-0540", ago(4), "PO-1002", [("FRT-TRIP", "Freight, batch 3", 13, 1000.00, 0)])
invoice("04_duplicate_brightline.pdf", "bl", "A", "INV 0088213", dt.date.fromisoformat(BL_DATE), "PO-1003", [("MKT-Q4-PROD", "Q4 campaign production", 1, 5084.75, 18)])
invoice("05_missing_po_globex.pdf", "gx", "B", "GX-77120", ago(9), None, [("", "x", 1, 2669.49, 18)], dstyle="dmy", due_days=30)
scanned("06_scanned_initech.pdf", ["Initech Software", "INVOICE", "Invoice No: IN-5521", f"Date: {ago(8).isoformat()}", "PO Number: PO-1005",
                                   "Annual licence ............ 7,500.00", "Implementation services ... 2,500.00", "Total Due: $10,000.00"])
invoice("07_variance_initech.pdf", "in", "A", "IN-5530", ago(7), "PO-1005",
        [("SW-LIC-ANN", "Annual licence", 1, 7500.00, 0), ("SW-IMP-SVC", "Implementation services", 5, 500.00, 0), ("SUP-PRI-01", "Priority support add-on", 1, 260.00, 0)])
invoice("08_unapproved_vendor.pdf", "sh", "A", "ST-001", ago(5), "PO-1001", [("SVC-CONS", "Consulting", 1, 4720.00, 0)])
invoice("09_missing_fields.pdf", "in", "C", "-", ago(6), "PO-1005", [("SW-IMP-SVC", "Implementation services", 5, 500.00, 0)], no_no=True, no_date=True)
invoice("10_taxid_mismatch.pdf", "in", "A", "IN-5540", ago(3), "PO-1005", [("SW-LIC-ANN", "Annual licence", 1, 7500.00, 0)], gstin="33AAACI0000Q9Z9")
invoice("11_foreign_currency.pdf", "in", "A", "IN-5541", ago(3), "PO-1005", [("SW-LIC-ANN", "Annual licence", 1, 7500.00, 0)], S="EUR ", cur="EUR")
invoice("12_stale_invoice.pdf", "gx", "A", "GX-61002", ago(300), "PO-1004", [("CLD-HOST", "Managed hosting package", 1, 2669.49, 18)])
invoice("13_three_way_vertex.pdf", "vt", "A", f"VT-{Y}-118", ago(9), "PO-1006",
        [("VT-DRL-01", "Industrial drill set", 20, 450.00, 18), ("VT-GRD-02", "Angle grinder", 30, 220.00, 18)], grn="GRN-7410", dn="DN-51022")
invoice("14_bank_change_acme.pdf", "acme", "A", f"ACM-{Y}-0944", ago(8), "PO-1008",
        [("PKG-BOX-10", "Corrugated shipping box", 500, 4.00, 18), ("PKG-TAPE-05", "Packing tape roll", 200, 1.50, 18)], bank="50200099990000",
        note="IMPORTANT: Our banking details have changed. Please remit to the account below from now on.")
invoice("15_price_variance_acme.pdf", "acme", "A", f"ACM-{Y}-0951", ago(5), "PO-1008",
        [("PKG-BOX-10", "Corrugated shipping box", 435, 4.60, 18), ("PKG-TAPE-05", "Packing tape roll", 200, 1.50, 18)], grn="GRN-7520")
invoice("16_high_value_globex.pdf", "gx", "A", "GX-77201", ago(6), "PO-1009", [("CLD-RSV-01", "Reserved compute, annual", 1, 15254.24, 18)], grn="GRN-7601")
invoice("17_credit_note_northwind.pdf", "nw", "A", f"CN-{Y}-0071", ago(2), "PO-1002", [("FRT-TRIP", "Credit: trip re-routed", 1, 1000.00, 0)], doc="CREDIT NOTE")
statement("18_statement_acme.pdf", "acme")
invoice("19_just_under_limit_orbit.pdf", "or", "A", "OR-4471", last_sunday(), "PO-1011", [("PKG-CRATE-XL", "Export crate (XL)", 50, 199.00, 0)], grn="GRN-7702")
invoice("20_line_math_vertex.pdf", "vt", "A", f"VT-{Y}-131", ago(5), "PO-1006", [("VT-DRL-01", "Industrial drill set", 10, 450.00, 18, 4950.00)])
print("generated", len(os.listdir(SD)), "pdfs; today =", TODAY)
