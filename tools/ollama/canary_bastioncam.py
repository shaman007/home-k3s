"""Exercise the deployed Bastioncam enricher using only a synthetic in-memory DB."""

import json
from bastioncam.db import connect
from bastioncam.llm import build_segments, enrich_pending, refresh_period_summary

db = connect(":memory:")
stamp = "2026-11-28T12:00:00+00:00"
db.execute("INSERT INTO panes(id,session_name,pane_key,first_seen,last_seen) VALUES(1,'model-canary','synthetic',?,?)", (stamp, stamp))
db.execute("INSERT INTO snapshots(id,pane_id,captured_at,content,content_hash) VALUES(1,1,?,?,?)",
           (stamp, "In project lantern, ran pytest tests/test_restore.py: 12 passed. Verified PostgreSQL restoration in a separate database; production was untouched.", "synthetic-canary"))
db.commit()
assert build_segments(db, settle_seconds=0) == 1
assert enrich_pending(db, "http://127.0.0.1:11435", "qwen3.5:4b", "nomic-embed-text", 1) == 1
row = db.execute("SELECT status,summary,embedding FROM segments").fetchone()
assert row["status"] == "done" and "<think>" not in row["summary"]
assert "lantern" in row["summary"].lower() and "12" in row["summary"]
assert len(json.loads(row["embedding"])) == 768
assert refresh_period_summary(db, "http://127.0.0.1:11435", "qwen3.5:4b") == 1
period = db.execute("SELECT summary FROM period_summaries").fetchone()[0]
assert period.strip() and "<think>" not in period
print(json.dumps({"canary": "bastioncam", "ok": True, "status": row["status"],
                  "summary": row["summary"], "embedding_dimensions": 768,
                  "period_summary": period}))
