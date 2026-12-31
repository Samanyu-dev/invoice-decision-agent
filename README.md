# Invoice → Decision (PS-1)

PDF invoice in → reasoned decision out (**approve / human review / reject**), every stage visible.

```bash
python3 -m venv .venv && .venv/bin/pip install reportlab pypdf pillow
.venv/bin/python app/gen_samples.py      # 9 sample PDFs + vendor/PO seed data
.venv/bin/python app/server.py           # http://localhost:8765
.venv/bin/python app/test_pipeline.py    # asserts the decision for all 9 samples
```

UI: **Live run** (node canvas, stages light up, step log, drafted vendor email, PDF view) and **Dashboard** (KPIs, run history with replay, PO ledger).
Use **Reset demo data** between rehearsals — approving an invoice consumes PO balance and later feeds duplicate detection.

## Pipeline
Intake → Read PDF → Extract fields → Vendor check → PO match → Duplicate check → Math check → Decision

## Rules (knobs at top of `app/server.py`)
- Vendor must be in the vendor master and `approved`; else **reject**.
- PO: explicit ref must exist and belong to that vendor. No ref → infer only if exactly one open PO of the vendor fits the amount, and even then → **review**.
- Amount vs PO *open balance* (amount − already billed): within balance = approve (partial billing allowed); ≤1% over = approve; 1–5% over = **review**; >5% over = **reject**.
- Duplicate: same vendor + same invoice number after stripping prefix/zeros/punctuation = **reject**; same vendor+amount+date under a different number = **review**.
- Missing invoice number / date / total, or arithmetic that doesn't add up = **review**, with a drafted email asking the vendor for exactly what's missing.
- Only **approved** invoices touch the PO ledger.

## Edge cases built (samples 02–12)
Dates accepted: `2026-12-18`, `20 Dec 2026`, `January 5, 2026`, `12-Jan-2026`, `22/12/2026` (day-first assumed, noted in the trace). Encrypted, corrupt, empty and oversized files are rejected with a clear message; any unexpected crash marks the failing step and routes to a human.

| Sample | Behaviour |
|---|---|
| 02 split PO | Vendor bills a PO in parts; approved against the *remaining* balance |
| 03 over-bill | Invoice exceeds what's left on a part-billed PO → reject |
| 04 duplicate | Re-sent invoice with a reformatted number (`INV 0088213` vs `INV-88213`) → reject |
| 05 no PO ref | PO inferred from vendor+amount, routed to review rather than auto-paid |
| 06 scanned | No text layer → routed to a human, never guessed |
| 07 variance | 2.6% over PO → review band |
| 08 blocked vendor | reject |
| 09 missing fields | review + vendor email |
| 10 tax ID mismatch | GSTIN on invoice ≠ vendor master → review (fraud signal) |
| 11 foreign currency | EUR invoice vs USD PO → review |
| 12 stale invoice | dated >180 days ago → review (future-dated also flagged) |

## Assumptions / known limits
- Extraction is deterministic (regex over the PDF text layer), tuned for the three layouts in the samples (itemised table, bundled/tax-embedded, alternative wording). Wilder layouts need an LLM extraction step in `extract()`.
- No OCR: scanned PDFs go to review by design. Adding vision/OCR means filling the `text` stage.
- Single currency (USD), no tax-ID verification against external registries, no auth. SQLite for state.
- Runs are paced (`STEP_DELAY`, default 0.7s/stage) so the live view is watchable.
