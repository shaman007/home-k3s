"""Run the revised log-analysis pipeline without history writes or report delivery."""

import json
import os
from datetime import datetime, timedelta, timezone

code = {"__name__": "canary"}
exec(compile(os.environ["LOGS_CHECK_SOURCE"], "logs-check.py", "exec"), code)
preflight = {"ollama": code["ollama_preflight"]()}
assert preflight["ollama"]["model_present"] and preflight["ollama"]["ok"]
start = datetime(2026, 11, 28, tzinfo=timezone.utc)
entries = [{"namespace":"canary", "container":"postgres", "pod":"synthetic-postgres",
            "line":"ERROR: remaining connection slots are reserved for superuser connections",
            "ts":start.isoformat(), "ts_ns":1}]
analysis = code["analyze_logs_with_ollama"](start, start + timedelta(days=1), preflight, "", {"real_fault_candidates":entries})
print(json.dumps({"canary":"logs-check-output", "analysis":analysis}), flush=True)
assert preflight["analyst_execution"]["ok"]
assert analysis.strip() and "<think>" not in analysis
assert "user impact: unverified" in analysis.replace("*", "").lower()
assert "service unavailability" not in analysis.lower()
assert "sustained outage" not in analysis.lower()
assert any(word in analysis.lower() for word in ("connection", "postgres", "slot"))
print(json.dumps({"canary":"logs-check", "ok":True, "execution":preflight["analyst_execution"], "analysis":analysis}))
