"""Runs every sample through the real pipeline (in order, shared ledger) and checks the decision AND the reason. Run: .venv/bin/python app/test_pipeline.py"""
import os, sys, time
os.environ["STEP_DELAY"] = "0"; os.environ.pop("GEMINI_API_KEY", None)   # the suite is deterministic: rules only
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
 # long-form 5-page invoices: one clean approval, two exceptions, one rejection
 "21_approved_vertex_5pg.pdf": ("approved", ""), "22_exception_acme_5pg.pdf": ("review", "Three-way mismatch"),
 "23_rejected_globex_5pg.pdf": ("rejected", "over-billing"), "24_exception_northwind_5pg.pdf": ("review", "Bank account on the invoice"),
 # complex layouts the rules were not written for: QuickBooks-style and SAP-style are read by the rules; narrative prose needs the LLM (see the monkeypatched check below)
 "25_complex_quickbooks_acme.pdf": ("approved", ""), "26_complex_sap_vertex.pdf": ("approved", ""), "27_complex_prose_globex.pdf": ("review", "Missing invoice number"),
 "28_complex_unknown_vendor.pdf": ("rejected", "approved vendor master"), "29_complex_services_initech.pdf": ("approved", ""),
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

# LLM fallback, offline: a canned model answer must turn the unreadable prose invoice into an approval, and touch nothing the rules already read
S.GEMINI_KEY = "test"
S.llm_call = lambda prompt: {"vendor": "Globex Cloud Services", "invoice_no": "GX-77345", "date": "2026-12-28", "due_date": None, "po": "PO-1004", "currency": "USD", "subtotal": 2669.49, "tax": 480.51, "total": 3150.0,
                             "tax_id": None, "bank_acct": None, "items": [{"sku": None, "desc": "Managed hosting package", "qty": 1, "unit": 2669.49, "tax_pct": 18, "amount": 2669.49}]}
c = S.db(); c.execute("delete from runs where filename='27_complex_prose_globex.pdf'"); c.commit(); c.close()
rid = S.start_run(f"{S.SAMPLES}/27_complex_prose_globex.pdf", "27_complex_prose_globex.pdf")
while S.RUNS[rid].status != "done": time.sleep(0.01)
r = S.RUNS[rid]; ok = r.decision == "approved" and "items" in r.fields["llm_filled"] and r.fields["field_report"] is not None
print(("ok  " if ok else "FAIL"), "LLM fallback (stubbed) reads the prose invoice:", r.decision, r.fields["llm_filled"]); bad += not ok
h = S.api_health(); ok = any("fallback" in x["detail"] for x in h["services"] if x["key"] == "extract")   # health must not crash when a key is configured
print(("ok  " if ok else "FAIL"), "health check works with the LLM fallback configured"); bad += not ok
S.GEMINI_KEY = ""
# every run carries its rule evaluation, timestamps and backend events
ok_rules = True
for rid, r in S.RUNS.items():
    if r.result is None or len(r.rules) != len(S.RULES) or not r.events or any(st["status"] not in ("skip",) and st["started"] is None for st in r.stages if st["status"] != "pending"): ok_rules = False; print("     bad run", rid, len(r.rules))
print(("ok  " if ok_rules else "FAIL"), f"every run evaluated all {len(S.RULES)} rules and has stage timestamps + backend events"); bad += not ok_rules

# policy versions: change a policy, re-run an old invoice under old and new versions
c = S.db(); r13 = c.execute("select id from runs where filename='13_three_way_vertex.pdf'").fetchone()[0]; c.close()
def rerun(rid, pol):
    f = S.db().execute("select filename from runs where id=?", (rid,)).fetchone()[0]
    n = S.start_run(f"{S.SAMPLES}/{f}", f, True, pol, rid)
    while S.RUNS[n].status != "done": time.sleep(0.01)
    return S.RUNS[n]
v = dict(S.DEFAULT_POLICY, require_grn=False, auto_limit=25000.0, mgr_limit=100000.0)
code, out = S.save_policy(dict(v, note="GRN not required, higher limits")); code2, _ = S.save_policy(dict(v))
a1, a2 = rerun(r13, 1), rerun(r13, out["version"])
okp = code == 200 and out["version"] == 2 and code2 == 409 and a1.decision == "review" and a1.policy["version"] == 1 and a2.decision == "approved" and a2.policy["version"] == 2
print(("ok  " if okp else "FAIL"), f"policy v2 saved (duplicate save refused); same invoice: v1 -> {a1.decision}, v2 -> {a2.decision} (replays are reproducible per version)"); bad += not okp
_, err = S.save_policy(dict(S.DEFAULT_POLICY, auto_tol=0.2, review_tol=0.05)); okv = bool(err)
print(("ok  " if okv else "FAIL"), "invalid policy rejected:", err); bad += not okv
tight = rerun(r13, 1); strict = S.save_policy(dict(S.DEFAULT_POLICY, min_conf=100, note="strict conf"))[1]["version"]
rc = rerun(S.db().execute("select id from runs where filename='01_happy_acme.pdf' order by id limit 1").fetchone()[0], strict)
okc = rc.decision != "approved" and any("confidence" in f["text"].lower() for f in rc.flags)
print(("ok  " if okc else "FAIL"), "min-confidence policy gates an otherwise clean invoice:", rc.result["summary"][:70]); bad += not okc
# reviewer actions persist: assign, note, and a corrected re-run
c = S.db(); r09 = c.execute("select id from runs where filename='09_missing_fields.pdf'").fetchone()[0]; c.close()
c1, _ = S.review_action("assign", {"id": r09, "reviewer": S.REVIEWERS[0]}); c2, _ = S.review_action("note", {"id": r09, "note": "called vendor"})
code3, out3 = S.review_action("correct", {"id": r09, "fast": True, "fields": {"invoice_no": "INV-9001", "date": "2026-12-20"}})
while S.RUNS[out3["id"]].status != "done": time.sleep(0.01)
fx = S.RUNS[out3["id"]]; pl = S.run_payload(r09)
okr = (c1, c2, code3) == (200, 200, 200) and pl["assignee"] == S.REVIEWERS[0] and "Missing information" in pl["exc_types"] and not any("Missing invoice number" in f["text"] for f in fx.flags) \
      and fx.fields["field_report"][1]["conf"] == 100 and {x["event"] for x in pl["audit"]} >= {"Assigned reviewer", "Review note", "Correction submitted"}
print(("ok  " if okr else "FAIL"), "assign + note + corrected re-run persist to the audit trail; corrections clear the missing-field flag and score 100%"); bad += not okr
h = S.api_health(); ov = S.api_overview(); okh = h["ok"] and {x["key"] for x in h["services"]} == {"reader", "ocr", "extract", "db", "workers"} and ov["n"] >= 20 and ov["success_rate"] is not None and sum(ov["by"].values()) == ov["n"]
print(("ok  " if okh else "FAIL"), "health checks + analytics are computed from real state:", ov["n"], "runs,", ov["success_rate"], "% success"); bad += not okh
rep = S.report_html(S.run_payload(r09)); okp = "Decision report" in rep and "Audit trail" in rep
print(("ok  " if okp else "FAIL"), "downloadable decision report renders"); bad += not okp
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
