"""Runs every sample through the pipeline in order and asserts the decision. .venv/bin/python app/test_pipeline.py"""
import os
os.environ["STEP_DELAY"] = "0"
import server as S
S.DB = "/tmp/zamp-test.db"
S.init_db()
WANT = {"01": "approved", "02": "approved", "03": "rejected", "04": "rejected", "05": "review",
        "06": "review", "07": "review", "08": "rejected", "09": "review", "10": "review", "11": "review", "12": "review"}
for f in sorted(os.listdir(S.SAMPLES)):
    if not f.endswith(".pdf"): continue
    rid = S.start_run(f"{S.SAMPLES}/{f}", f)
    r = S.RUNS[rid]
    while r.status != "done": pass
    print(f"{f:32} {r.decision:9} {r.result['summary']}")
    assert r.decision == WANT[f[:2]], f"{f}: expected {WANT[f[:2]]}"
print("ALL OK")
