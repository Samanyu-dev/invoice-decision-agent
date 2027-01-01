# Invoice Decision Agent (PS-1)

PDF invoice in → reasoned decision out (**approve / human review / reject**), every stage visible, with a human approval queue, a double-entry posting, and an audit trail.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python app/server.py           # http://localhost:8765  (regenerates the sample PDFs + seed data on start)
.venv/bin/python app/test_pipeline.py    # asserts decision AND reason for all 20 samples + human approval + file-fingerprint dedupe
```

## The product — iloveinvoice (7 pages behind a floating "dynamic island" nav)
| Page | What it is |
|---|---|
| **Dashboard** | Landing page. Hero + processing success rate, mixed-treatment metrics (total, auto-approved, awaiting review, rejected, value approved, avg processing time), volume / decision-mix / value / exceptions charts over 14 days, recent activity, the **processing queue** (in progress / pending / failed) and **system health** (PDF reader, OCR, extraction engine, database, workers — each checked live) |
| **Process Invoice** | Upload (drag-drop or browse, validation, real upload progress, PDF preview, remove) → **live workflow**: 13 compact nodes in a serpentine canvas with animated connectors, overall progress, elapsed time, issue count. **Click any node** for a floating inspector (what it does, status, input, output, rules evaluated, execution time, warnings, errors). Below: an editor-style execution log streamed from backend events with pause-scroll. On completion it transitions to the report |
| **iloveinvoice report** | Verdict (decision, total, vendor, invoice no., matched PO, duration, risk) · split view with the PDF (zoom, pages, download) beside extracted fields grouped as vendor / invoice / financial / line items with per-field confidence and source page+line · review notes · invoice-vs-PO reconciliation with tolerances and GRN comparison · **why this decision** (the real rules) · manual-review panel · actions (audit trail, download decision report, original PDF, back to dashboard) · execution timeline, log, audit trail, journal |
| **History** | Search, decision filter, date range, column sorting, pagination, CSV export, open details / execution |
| **Exceptions** | Queue by type (missing information, vendor mismatch, PO not found, financial discrepancy, duplicate, low confidence, GRN mismatch, multiple PO matches, processing failure, approval/risk hold). Each answers *what happened · why · evidence · what to resolve · what you can do*, with approve / reject, **correct extracted data** (re-runs the workflow), notes, assign reviewer, retry, audit history — all persisted |
| **Procurement** | Vendors, purchase orders (value, invoiced, remaining, line items, approved invoices) and goods receipts, from the real database |
| **Analytics** | Approval / rejection / review / straight-through rates, processing-time trend, vendor distribution, exception types, financial discrepancies, duplicate-detection stats, failures |
| **Settings** | Versioned approval policy · regression tests (20 samples) · system health + demo reset |

Drop a PDF anywhere on the page to start. *Demo pacing* (default 1.6 s per stage) keeps the live view followable; switch it off for full speed.

## Pipeline — 13 stages in 8 phases (stage numbers are historical; execution order is intake → text → extract → validate → vendor → PO → reconciliation → GRN → duplicates → risk → routing → decision → posting)
| # | Stage | What it does |
|---|---|---|
| 1 | Document received | opens the PDF, size / pages / SHA-256 fingerprint; encrypted, corrupt, empty, >10 MB rejected |
| 2 | PDF processing | native text per page (OCR is the fallback, not enabled); classifies **invoice / credit note / statement / unknown** from the title block; scans → human (no OCR) |
| 3 | Information extraction | header, due date, terms (incl. `2/10 Net 30`), PO / GRN / delivery-note refs, line items (SKU, qty, unit, tax %), discount, shipping, tax by rate, total, currency, tax ID, bank details; per-field confidence + source location |
| 4 | Vendor & bank check | fuzzy vendor match, status, tax ID, **bank account / IFSC / payee vs master**, "our bank details changed" language, vendor age & risk tier |
| 5 | PO match | explicit or inferred PO, open balance, tolerance bands; credit notes checked against amount billed |
| 6 | Line match | each invoice line ↔ PO line (SKU, then description): unlisted lines, **unit price > PO price +2%**, qty beyond what is open |
| 7 | Goods receipt | **three-way match**: billed qty ≤ received − already billed, per line |
| 8 | Duplicate check | file SHA-256, normalised invoice number, same vendor + amount + date |
| 9 | Validation | *(runs 4th)* qty × price per line, lines = subtotal, tax recomputed from line rates, subtotal − discount + shipping + tax = total |
| 10 | Risk scoring | 0–100 from weighted signals; ≥50 holds payment, 25–49 escalates approval one level |
| 11 | Approval routing | authority matrix (≤$10k auto · ≤$50k Finance Manager · above CFO), GL coding + cost centre per line, payment date and early-pay discount capture |
| 12 | Decision | any reject → reject; any review → a person; else approve. Drafts the vendor email for missing info |
| 13 | Posting & payment | approved → balanced journal entry, PO + PO-line balances, payment schedule; review → exception queue (nothing posted); rejected → blocked |

Review items can be **approved or rejected by a person** (Result tab) — approval posts the same journal entry; everything is written to the audit trail. Approving a high-risk invoice asks for confirmation.

## Rules and policy
27 rules are evaluated for every invoice (`RULES` in `app/server.py`); each records **result, evidence and threshold**, or *n/a* when it cannot apply (e.g. no bank details printed). The decision is derived from them: any reject → reject; any review → a person; else approve.
The numbers an administrator may change live in the **versioned policy** (`DEFAULT_POLICY`, editable on the Policy page, stored in the `policies` table): auto / review / unit-price tolerances, minimum extraction confidence, duplicate strictness (strict · normal · relaxed), eligible vendor tiers, GRN required, auto-approval and Finance Manager limits, stale / new-vendor windows, risk thresholds. Arithmetic rounding slack (`MATH_TOL`, `TAX_TOL`), the GL map and the approver roles are code constants.
Re-running an exception under another version is a new run (excluded from duplicate detection against its source), so history shows both.

API: `GET /api/state · /api/runs · /api/runs/<id> · /api/policy · /api/overview (=analytics) · /api/health · /api/report/<id>` (downloadable decision report), `POST /api/run?sample=…|raw PDF · /api/decide · /api/assign · /api/note · /api/correct · /api/policy · /api/retry?id=&policy= · /api/reset`.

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
- Runs are paced (`STEP_DELAY`, default 1.6 s per stage plus ~0.14 s per log line) so the live view is watchable; stage durations on screen are wall-clock *including* that pacing. Fast mode / the Tests page run at full speed.
- Extraction confidence is rule-based (labelled field vs positional guess, cross-checks such as subtotal + tax = total) — it is not a model probability.
- Re-running an *approved* invoice is not offered: the ledger has already moved on, so a replay would not be a faithful reproduction. The stored policy snapshot, rules and evidence are the record.
- The PDF viewer uses the browser's built-in PDF support. Highlighting extracted values *on* the PDF isn't possible (the extractor records page + line, not coordinates), so each field shows its source line instead.
- OCR is not enabled and extraction is rule-based (no LLM); the health panel says so rather than claiming otherwise. Reviewer names come from a roster in `server.py` (`REVIEWERS`), not a user directory — there is no authentication. "Retry" re-runs the whole pipeline; stages cannot be re-run individually.
- Hosted on a free Render instance: it sleeps when idle, and data resets on restart/redeploy. All visitors share one database.

## Complex layouts: rules first, LLM second
Samples 25–29 are invoices laid out the way real vendors do it (QuickBooks-style, SAP-style with a continued table and carry-forward lines, narrative prose, a services invoice, an unknown vendor).
- **Rules** read labelled layouts: vendor names glued to address lines are cleaned against the vendor master, totals are found under "Balance Due / Total amount payable / Amount due", dates under "Issue / Posting / Document date", lines in SKU-table, SAP and plain `description · qty · rate · amount` forms.
- **LLM fallback** (`GEMINI_API_KEY`, Gemini Interactions API, model fallback + retries) runs only when the rules recognise too little: no total, no lines, a document title read as the vendor, or exactly one of number/date missing. It fills only what the rules left empty. Numbers it reads are not trusted on their own: the validation stage re-does the arithmetic (lines × price, subtotal, tax, total) independently.
- `test_pipeline.py` runs rules only (deterministic) and checks the LLM path with a stubbed model answer.

## Optional LLM fallback (Gemini)
Extraction is rule-based. If `GEMINI_API_KEY` is set (environment variable only, never committed), an invoice whose layout the rules cannot read
(no total, or no line items and no embedded tax) is sent to Gemini (`GEMINI_MODEL`, default `gemini-3.5-flash-lite`) to fill **only the fields the rules left empty**.
Those fields are capped at 72% confidence and labelled "Read by Gemini (LLM fallback)". If the API is unreachable the run continues with the rule-based result.
The invoice text of such files is sent to Google; leave the variable unset to keep everything local.
