# iloveinvoice — 5-minute demo: storyboard + voiceover

Every beat below uses a feature that exists in the deployed app. Invoices are in `samples/`.
Run pacing is the default (about 35 s per invoice), so use **Fast mode** on the Process page where a beat says "fast".

| Time | On screen | Voiceover (read as written, or in your own words) |
|---|---|---|
| 0:00–0:20 | Title card, then the Dashboard | "Accounts payable teams open hundreds of invoice PDFs a month, match each one to a purchase order by hand, and decide. This is iloveinvoice: it reads the invoice, runs 27 business rules, and explains its decision." |
| 0:20–0:45 | Dashboard: hero, metrics, queue, system health | "The dashboard is live data from the backend: volumes, decisions, value approved, what is processing now, and real health checks. Note OCR says 'off': scanned files go to a person by design." |
| 0:45–1:00 | Process Invoice, upload drop zone | "A reviewer drops a PDF here. It is validated, stored and fingerprinted." |
| 1:00–2:10 | Upload `21_approved_vertex_5pg.pdf`; workflow runs; click a node (PO matching) | "Happy path: a five-page Vertex invoice with twelve lines. Thirteen stages run one by one. The log on the bottom is streamed from backend events. Click any stage to see its input, output and the rules it evaluated. Vendor verified, PO-1012 matched line by line, goods receipt covers every line, no duplicate, risk is low." |
| 2:10–2:40 | Report page for run 21 | "The decision is **Approved**, with the evidence: extracted fields with confidence, invoice against PO side by side, and every rule that passed. Approval posts a balanced journal entry and reduces the PO balance." |
| 2:40–3:20 | Upload `22_exception_acme_5pg.pdf` (fast) → report | "Exception one. Acme bills a bubble-wrap line 6% above the PO price and invoices 120 pallets when only 90 were received. The system does not guess: it routes to a person, says what is wrong, and drafts the email to the vendor." |
| 3:20–3:50 | Upload `24_exception_northwind_5pg.pdf` (fast) | "Exception two is a fraud pattern: Northwind's bank account changed and the invoice says so. Risk score 100. Payment is held until someone verifies by phone." |
| 3:50–4:20 | Upload `23_rejected_globex_5pg.pdf` (fast) | "Rejection: Globex re-bills a six-month contract when five months were already invoiced. That is 500% over the PO's open balance, so it is rejected outright." |
| 4:20–4:45 | Exceptions page: assign, note, correct a field, approve | "Everything needing a person lands here. The reviewer can assign it, add notes, correct an extracted field, which re-runs the pipeline, or approve and reject. Each action is stored in the audit trail." |
| 4:45–5:00 | Settings → Policy, then History | "Policies are versioned: change a tolerance, save a new version, and replay an old invoice under either. History keeps every run, with CSV export. Extraction is rule-based today; an LLM fallback is the next step." |

## Assumptions to say out loud (or keep in the description)
- Vendors, POs, goods receipts and history are seeded demo data.
- OCR is not enabled; scanned PDFs go to manual review.
- Extraction is regex-based and tuned to the layouts in `samples/`; unknown layouts degrade to "review", never to a wrong approval.
- Reviewer names are a fixed roster, not real accounts.

## Before recording
1. Open the site a minute early (free Render instance sleeps).
2. Press **Reset demo data** so nothing shows as a duplicate.
3. Upload in the order above; the approved invoice must go first.


---

## Film cue sheet (the rendered video, `video/film/renders/iloveinvoice_demo.mp4`, 4:58, silent)

The film has no audio track so your voiceover is the only sound. Timestamps are exact; the table above is the wording, this is where each beat lands.

| Film time | Scene | What's on screen | Say (roughly) |
|---|---|---|---|
| 0:00–0:20 | Cold open | 20 real invoice pages (the four 5-page samples) fly through 3D space; "Someone opens each one. Finds the PO. Checks every number. Decides." then the iloveinvoice reveal | The problem and the product in one breath |
| 0:20–0:44 | Dashboard | Real dashboard footage; counters tick up; "Every number is a real query"; OCR honestly "off" | Live data, real health checks |
| 0:44–0:58 | Upload | PDF dragged onto the page, preview, "Validated · stored · fingerprinted" | A reviewer drops the PDF |
| 0:58–2:10 | Live workflow | 13 stages in slow motion; camera flies node to node; a card explains each stage with its real result; the real backend log streams in the corner; the PO-matching inspector opens | Walk the stages; click a node to see input, output, rules |
| 2:10–2:40 | Decision report | Approved · fields with confidence + source line · reconciliation · 27 of 27 rules | The why, not just the what |
| 2:40–3:18 | Exception 1 | 3× time-lapse of the run, nodes turn amber, flag chips, then the report | Price +6.1% and 120 billed vs 90 received |
| 3:18–3:48 | Exception 2 | Bank account mismatch, "our banking details have changed", risk 100 | Payment-redirection fraud caught twice |
| 3:48–4:18 | Rejection | PO node goes red, 500% over the open balance | Rejected outright, with the reason |
| 4:18–4:40 | Exceptions page | Assign, note, approve; the queue updates itself | Humans stay in the loop; everything is audited |
| 4:40–4:58 | Tour + outro | Policy, history, analytics, procurement, then the live URL and repo | Versioned policy, and where to try it |
