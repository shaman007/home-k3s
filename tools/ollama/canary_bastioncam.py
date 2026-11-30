"""Exercise the deployed Bastioncam enricher using only a synthetic in-memory DB."""

import json
import importlib

# The canary runs inside the pinned Bastioncam application image.
connect = importlib.import_module("bastioncam.db").connect
llm = importlib.import_module("bastioncam.llm")

db = connect(":memory:")
STAMP = "2026-11-28T12:00:00+00:00"
db.execute(
    (
        "INSERT INTO panes(id,session_name,pane_key,first_seen,last_seen)"
        " VALUES(1,'model-canary','synthetic',?,?)"
    ),
    (STAMP, STAMP),
)
db.execute(
    "INSERT INTO snapshots(id,pane_id,captured_at,content,content_hash) VALUES(1,1,?,?,?)",
    (
        STAMP,
        (
            "In project lantern, ran pytest tests/test_restore.py: 12 "
            "passed. Verified PostgreSQL restoration in a separate database; "
            "production was untouched."
        ),
        "synthetic-canary",
    ),
)
db.commit()
if not llm.build_segments(db, settle_seconds=0) == 1:
    raise AssertionError("Canary validation failed: canary_bastioncam.py check 29")
if not llm.enrich_pending(db, "http://127.0.0.1:11435", "qwen3.5:4b", "nomic-embed-text", 1) == 1:
    raise AssertionError("Canary validation failed: canary_bastioncam.py check 30")
row = db.execute("SELECT status,summary,embedding FROM segments").fetchone()
if not (row["status"] == "done" and "<think>" not in row["summary"]):
    raise AssertionError("Canary validation failed: canary_bastioncam.py check 32")
if not ("lantern" in row["summary"].lower() and "12" in row["summary"]):
    raise AssertionError("Canary validation failed: canary_bastioncam.py check 33")
if not len(json.loads(row["embedding"])) == 768:
    raise AssertionError("Canary validation failed: canary_bastioncam.py check 34")
if not llm.refresh_period_summary(db, "http://127.0.0.1:11435", "qwen3.5:4b") == 1:
    raise AssertionError("Canary validation failed: canary_bastioncam.py check 35")
period = db.execute("SELECT summary FROM period_summaries").fetchone()[0]
if not (period.strip() and "<think>" not in period):
    raise AssertionError("Canary validation failed: canary_bastioncam.py check 37")
print(
    json.dumps(
        {
            "canary": "bastioncam",
            "ok": True,
            "status": row["status"],
            "summary": row["summary"],
            "embedding_dimensions": 768,
            "period_summary": period,
        }
    )
)
