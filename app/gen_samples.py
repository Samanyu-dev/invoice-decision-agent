"""Generates sample invoice PDFs + vendors/PO seed data. Run: .venv/bin/python app/gen_samples.py"""
import csv, os
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SD, D = f"{ROOT}/samples", f"{ROOT}/data"
os.makedirs(SD, exist_ok=True); os.makedirs(D, exist_ok=True)

VENDORS = [  # name, tax_id, status
    ("Acme Supplies Pvt Ltd", "27AAACA1234F1Z5", "approved"),
    ("Northwind Logistics", "29AABCN5678K1Z2", "approved"),
    ("Brightline Media", "07AABCB9012M1Z9", "approved"),
    ("Globex Cloud Services", "06AAACG3456P1Z1", "approved"),
    ("Initech Software", "33AAACI7890Q1Z4", "approved"),
    ("Shadow Traders", "00ZZZZZ0000Z0Z0", "blocked"),
]
# po, vendor, amount (incl. tax), billed_to_date
POS = [
    ("PO-1001", "Acme Supplies Pvt Ltd", 4720.00, 0),
    ("PO-1002", "Northwind Logistics", 20000.00, 8000.00),   # part-billed
    ("PO-1003", "Brightline Media", 6000.00, 6000.00),        # fully billed (history)
    ("PO-1004", "Globex Cloud Services", 3150.00, 0),
    ("PO-1005", "Initech Software", 10000.00, 0),
]
with open(f"{D}/vendors.csv", "w", newline="") as f:
    csv.writer(f).writerows([("name", "tax_id", "status"), *VENDORS])
with open(f"{D}/pos.csv", "w", newline="") as f:
    csv.writer(f).writerows([("po", "vendor", "amount", "billed"), *POS])
# prior invoices already in the AP system (for duplicate detection)
with open(f"{D}/history.csv", "w", newline="") as f:
    csv.writer(f).writerows([("vendor", "invoice_no", "total", "date", "po"),
                             ("Brightline Media", "INV-88213", 6000.00, "2026-11-20", "PO-1003"),
                             ("Northwind Logistics", "NW-2026-0417", 8000.00, "2026-10-28", "PO-1002")])


def money(x): return f"{x:,.2f}"


def make(fname, layout, vendor, addr, inv_no, date, po, items, tax_pct, no_inv_no=False, no_date=False, taxid=None, S="$"):
    """layout A: itemised table, tax separate. B: bundled single line, tax embedded. C: different wording."""
    sub = sum(q * p for _, q, p in items)
    tax = round(sub * tax_pct / 100, 2)
    total = round(sub + tax, 2)
    c = canvas.Canvas(f"{SD}/{fname}", pagesize=A4)
    y = [800]

    def line(t, size=10, font="Helvetica", x=50, dy=16):
        c.setFont(font, size); c.drawString(x, y[0], t); y[0] -= dy
    line(vendor, 16, "Helvetica-Bold", dy=20)
    line(addr, 9, dy=14 if taxid else 26)
    if taxid: line(f"GSTIN: {taxid}", 9, dy=26)
    if layout == "C":
        line("TAX INVOICE", 14, "Helvetica-Bold", dy=22)
        if not no_inv_no: line(f"Ref: {inv_no}")
        if not no_date: line(f"Issued: {date}")
        if po: line(f"Your order ref: {po}")
        line("Bill to: Zenith Retail Ltd", dy=24)
        for d, q, p in items:
            line(f"{d} - {q} x {S}{money(p)} = {S}{money(q*p)}")
        y[0] -= 10
        line(f"Net: {S}{money(sub)}"); line(f"GST {tax_pct}%: {S}{money(tax)}")
        line(f"Amount Due: {S}{money(total)}", 12, "Helvetica-Bold")
    else:
        line("INVOICE", 14, "Helvetica-Bold", dy=22)
        if not no_inv_no: line(f"Invoice No: {inv_no}")
        if not no_date: line(f"Invoice Date: {date}")
        if po: line(f"PO Number: {po}")
        line("Bill To: Zenith Retail Ltd", dy=24)
        if layout == "A":
            line("Description                          Qty      Unit Price      Amount", 9, "Helvetica-Bold")
            for d, q, p in items:
                line(f"{d:<38}{q:<9}{S}{money(p):<15}{S}{money(q*p)}")
            y[0] -= 10
            line(f"Subtotal: {S}{money(sub)}"); line(f"Tax ({tax_pct}%): {S}{money(tax)}")
            line(f"Total Due: {S}{money(total)}", 12, "Helvetica-Bold")
        else:  # B: bundled, tax embedded
            line(f"Services as per agreement (bundled)   {S}{money(total)}")
            y[0] -= 10
            line(f"Total (incl. {tax_pct}% VAT): {S}{money(total)}", 12, "Helvetica-Bold")
    c.save()
    return total


def make_scanned(fname, lines):
    img = Image.new("L", (1000, 700), 245)
    d = ImageDraw.Draw(img)
    f = ImageFont.load_default(size=24)
    for i, t in enumerate(lines):
        d.text((40, 40 + i * 40), t, fill=40, font=f)
    img = img.rotate(0.8, fillcolor=245)
    img.save(f"{SD}/_tmp.png")
    c = canvas.Canvas(f"{SD}/{fname}", pagesize=A4)
    c.drawImage(f"{SD}/_tmp.png", 40, 400, width=515, height=360); c.save()
    os.remove(f"{SD}/_tmp.png")


A = "Acme Supplies Pvt Ltd"
make("01_happy_acme.pdf", "A", A, "12 Industrial Area, Pune", "ACM-2026-0931", "2026-12-18", "PO-1001",
     [("Packaging film rolls", 40, 85.00), ("Pallet wrap", 20, 30.00)], 18, taxid="27AAACA1234F1Z5")           # 4000*1.18 = 4720
make("02_split_po_northwind.pdf", "C", "Northwind Logistics", "88 Dock Rd, Mumbai", "NW-2026-0533", "20 Dec 2026",
     "PO-1002", [("Freight, Dec batch 2", 1, 7000.00)], 0)                              # 7000 <= 12000 left
make("03_overbill_northwind.pdf", "C", "Northwind Logistics", "88 Dock Rd, Mumbai", "NW-2026-0540", "2026-12-27",
     "PO-1002", [("Freight, Dec batch 3", 1, 13500.00)], 0)                             # > 12000 left
make("04_duplicate_brightline.pdf", "A", "Brightline Media", "5 Studio Lane, Delhi", "INV 0088213", "2026-11-20",
     "PO-1003", [("Q4 campaign production", 1, 5084.75)], 18)                            # same invoice re-sent
make("05_missing_po_globex.pdf", "B", "Globex Cloud Services", "Cyber Hub, Gurugram", "GX-77120", "22/12/2026",
     None, [("x", 1, 2669.49)], 18)                                                      # 3150 incl VAT, no PO ref
make_scanned("06_scanned_initech.pdf", ["Initech Software", "INVOICE", "Invoice No: IN-5521", "Date: 2026-12-23",
                                        "PO Number: PO-1005", "Annual licence", "Total Due: $10,000.00"])
make("07_variance_initech.pdf", "A", "Initech Software", "9 Tech Park, Chennai", "IN-5530", "2026-12-24", "PO-1005",
     [("Annual licence", 1, 10000.00), ("Priority support add-on", 1, 260.00)], 0)      # 10,260 vs 10,000 = +2.6%
make("08_unapproved_vendor.pdf", "A", "Shadow Traders", "Unit 4, Somewhere", "ST-001", "2026-12-26", "PO-1001",
     [("Consulting", 1, 4720.00)], 0)
make("09_missing_fields.pdf", "C", "Initech Software", "9 Tech Park, Chennai", "-", "-", "PO-1005",
     [("Implementation services", 5, 500.00)], 0, no_inv_no=True, no_date=True)
make("10_taxid_mismatch.pdf", "A", "Initech Software", "9 Tech Park, Chennai", "IN-5540", "2026-12-28", "PO-1005",
     [("Support renewal", 1, 5000.00)], 0, taxid="33AAACI0000Q9Z9")                        # wrong GSTIN
make("11_foreign_currency.pdf", "A", "Initech Software", "9 Tech Park, Chennai", "IN-5541", "2026-12-28", "PO-1005",
     [("Annual licence", 1, 10000.00)], 0, S="EUR ")                                       # EUR vs USD PO
make("12_stale_invoice.pdf", "A", "Globex Cloud Services", "Cyber Hub, Gurugram", "GX-61002", "2025-02-10", "PO-1004",
     [("Hosting, Jan 2025", 1, 1000.00)], 0)                                               # 10+ months old
print("generated", len(os.listdir(SD)), "pdfs")
