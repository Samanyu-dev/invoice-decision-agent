"""Runs every sample through the real pipeline (in order, shared ledger) and checks the decision AND the reason. Run: .venv/bin/python app/test_pipeline.py"""
import os, sys, time
os.environ["STEP_DELAY"] = "0"
sys.path.insert(0, os.path.dirname(__file__))
import server as S
S.DB = "/tmp/zamp-test.db"; S.init_db()

# sample -> (expected decision, text that must appear in the run's flags/summary)
WANT = {
 "01_happy_acme.pdf": ("approved", ""), "02_split_po_northwind.pdf": ("approved", ""), "03_overbill_northwind.pdf": ("rejected", "over-billing"),
 "04_duplicate_brightline.pdf": ("rejected", "Duplicate"), "05_missing_po_globex.pdf": ("review", "inferred PO-1004"), "06_scanned_initech.pdf": ("review", "No readable text"),
 "07_variance_initech.pdf": ("review", "not on PO-1005"), "08_unapproved_vendor.pdf": ("rejected", "blocked list"), "09_missing_fields.pdf": ("review", "Missing invoice number"),
 "10_taxid_mismatch.pdf": ("review", "Tax ID on invoice"), "11_foreign_currency.pdf": ("review", "EUR"), "12_stale_invoice.pdf": ("review", "stale"),
 "13_three_way_vertex.pdf": ("review", "Three-way mismatch"), "14_bank_change_acme.pdf": ("review", "Bank account on the invoice"), "15_price_variance_acme.pdf": ("review", "above the PO price"),
 "16_high_value_globex.pdf": ("review", "Needs Finance Manager approval"), "17_credit_note_northwind.pdf": ("approved", ""), "18_statement_acme.pdf": ("rejected", "statement of account"),
 "19_just_under_limit_orbit.pdf": ("review", "High fraud-risk"), "20_line_math_vertex.pdf": ("review", "but the invoice charges"),
}
bad = 0
for f in sorted(os.listdir(S.SAMPLES)):
    if not f.endswith(".pdf"): continue
    rid = S.start_run(f"{S.SAMPLES}/{f}", f)
    while S.RUNS[rid].status != "done": time.sleep(0.01)
    r = S.RUNS[rid]; want, needle = WANT[f]
    blob = " | ".join(x["text"] for x in r.flags) + " | " + (r.result["summary"] or "")
    ok = r.decision == want and needle.lower() in blob.lower()
    bad += not ok
    print(("ok  " if ok else "FAIL"), f"{f:34} {r.decision:9} risk={(r.fields.get('risk') or {}).get('score','-'):>3}  {r.result['summary'][:78]}")
    if not ok: print("     expected", want, "containing", repr(needle), "\n     flags:", [x["text"][:90] for x in r.flags])

# human approval: approve the high-value invoice, check ledger + journal balance; then the file-hash duplicate guard
c = S.db(); rid = c.execute("select id from runs where filename='16_high_value_globex.pdf'").fetchone()[0]; c.close()
code, out = S.human_decide(rid, "approve", "ok per PO")
c = S.db(); j = c.execute("select sum(debit),sum(credit) from journal where run_id=?", (rid,)).fetchone(); po = c.execute("select billed from pos where po='PO-1009'").fetchone()[0]; c.close()
okh = code == 200 and abs(j[0] - j[1]) < 0.005 and abs(po - 18000) < 0.01
print(("ok  " if okh else "FAIL"), "human approval posts a balanced journal and updates the PO:", code, round(j[0], 2), round(j[1], 2), po); bad += not okh
rid = S.start_run(f"{S.SAMPLES}/01_happy_acme.pdf", "01_happy_acme.pdf")
while S.RUNS[rid].status != "done": time.sleep(0.01)
okd = S.RUNS[rid].decision == "rejected" and "exact file" in S.RUNS[rid].result["summary"].lower()
print(("ok  " if okd else "FAIL"), "re-uploading an approved file is caught by its fingerprint:", S.RUNS[rid].result["summary"][:70]); bad += not okd
print("ALL OK" if not bad else f"{bad} FAILED"); sys.exit(1 if bad else 0)
