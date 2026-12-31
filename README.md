# Invoice Decision Agent (PS-1)

PDF invoice in → reasoned decision out (**approve / human review / reject**), every stage visible, with a human approval queue, a double-entry posting, and an audit trail.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python app/server.py           # http://localhost:8765  (regenerates the sample PDFs + seed data on start)
.venv/bin/python app/test_pipeline.py    # asserts decision AND reason for all 20 samples + human approval + file-fingerprint dedupe
```

**UI:** *Editor* (node canvas that follows the run, click any node to see what it does / did, Result panel with findings, risk signals, line-vs-PO table, GL coding, journal entry, audit trail, approve / reject), *Executions* (KPIs, filterable run history with replay, payment schedule, PO ledger with line-level received/billed quantities), *Tests* (runs all 20 samples and checks each against its expected outcome).
Drop any PDF onto the page to run it. **Reset demo data** restores the ledger.

## Pipeline — 13 stages
| # | Stage | What it does |
|---|---|---|
| 1 | Intake | opens the PDF, size / pages / SHA-256 fingerprint; encrypted, corrupt, empty, >10 MB rejected |
| 2 | Read & classify | text per page; classifies **invoice / credit note / statement / unknown** from the title block; scans → human (no OCR) |
| 3 | Field extraction | header, due date, terms (incl. `2/10 Net 30`), PO / GRN / delivery-note refs, line items (SKU, qty, unit, tax %), discount, shipping, tax by rate, total, currency, tax ID, bank details; confidence score |
| 4 | Vendor & bank check | fuzzy vendor match, status, tax ID, **bank account / IFSC / payee vs master**, "our bank details changed" language, vendor age & risk tier |
| 5 | PO match | explicit or inferred PO, open balance, tolerance bands; credit notes checked against amount billed |
| 6 | Line match | each invoice line ↔ PO line (SKU, then description): unlisted lines, **unit price > PO price +2%**, qty beyond what is open |
| 7 | Goods receipt | **three-way match**: billed qty ≤ received − already billed, per line |
| 8 | Duplicate check | file SHA-256, normalised invoice number, same vendor + amount + date |
| 9 | Math & tax | qty × price per line, lines = subtotal, tax recomputed from line rates, subtotal − discount + shipping + tax = total, tax rate vs vendor registration, due date vs contract terms |
| 10 | Risk scoring | 0–100 from weighted signals; ≥50 holds payment, 25–49 escalates approval one level |
| 11 | Approval routing | authority matrix (≤$10k auto · ≤$50k Finance Manager · above CFO), GL coding + cost centre per line, payment date and early-pay discount capture |
| 12 | Decision | any reject → reject; any review → a person; else approve. Drafts the vendor email for missing info |
| 13 | Posting & payment | approved → balanced journal entry, PO + PO-line balances, payment schedule; review → exception queue (nothing posted); rejected → blocked |

Review items can be **approved or rejected by a person** (Result tab) — approval posts the same journal entry; everything is written to the audit trail. Approving a high-risk invoice asks for confirmation.

## Rules (knobs at the top of `app/server.py`)
`AUTO_TOL` 1% · `REVIEW_TOL` 5% · `PRICE_TOL` 2% · `MATH_TOL` $0.02 · `STALE_DAYS` 180 · `NEW_VENDOR_DAYS` 90 · `RISK_HOLD` 50 / `RISK_MED` 25 · `AUTH` approval matrix · `GL` account map.

## The 20 samples (all 2–3 page PDFs; dates are relative to today so they never go stale)
| # | Scenario | Outcome |
|---|---|---|
| 01 | Happy path: 3 pages, 2 SKU lines, exact PO/price/receipt, `2/10 Net 30` | approved, JE posted, early-pay saving scheduled |
| 02 | Split PO — bills 7 of the 12 open trips; date `20 Dec 2026` | approved |
| 03 | Over-billing — 13 trips, 5 left | rejected |
| 04 | Duplicate re-sent as `INV 0088213` vs `INV-88213` | rejected |
| 05 | Bundled invoice, no PO ref, `dd/mm/yyyy` date | review — PO inferred from vendor + amount |
| 06 | Scanned image PDF | review — no guessing |
| 07 | Extra "Priority support" line not on the PO, 2.6% over | review |
| 08 | Blocked vendor | rejected |
| 09 | No invoice number or date | review + vendor email |
| 10 | GSTIN differs from the vendor master | review, risk 60 (hold) |
| 11 | EUR invoice vs USD PO | review |
| 12 | 300 days old | review |
| 13 | **Three-way mismatch** — bills 30 grinders, 18 received | review |
| 14 | **Bank account changed** + "our banking details have changed" | review, risk 90 (hold) |
| 15 | **Price creep** — total ≈ PO but one unit price +15% | review (a PO-level check would pass this) |
| 16 | **$18,000** — needs Finance Manager sign-off; then approve it in the UI | review → approved by a person |
| 17 | **Credit note** against PO-1002 | approved, PO balance reduced |
| 18 | **Statement of account**, not an invoice | rejected |
| 19 | **Just under the limit** — new vendor, $9,950, Sunday date | review, risk 55 (hold) |
| 20 | **Line arithmetic** — 10 × $450 billed as $4,950 | review |

## Assumptions / known limits
- Extraction is deterministic (regex over the PDF text layer), tuned for the three layouts in the samples (itemised table, narrative rows with `[SKU]`, bundled with embedded tax). Unseen layouts degrade to "missing field → review", never to a wrong approval; wilder ones need an LLM step in `extract()`.
- No OCR — scanned PDFs go to a person by design.
- Single currency (USD); no external tax-ID registry; no authentication — the "AP reviewer" is whoever is using the UI. Vendor master, POs, goods receipts and the "ERP" (journal, payments) are SQLite tables seeded from `data/*.csv` — the ledger posting is internal, not a connector to a real ERP.
- Runs are paced (`STEP_DELAY`, default 0.6 s/stage) so the live view is watchable; the Tests tab runs fast.
- Hosted on a free Render instance: it sleeps when idle, and data resets on restart/redeploy. All visitors share one database.
