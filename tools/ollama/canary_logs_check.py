"""Run the revised log-analysis pipeline without history writes or report delivery."""

import json
import runpy
from datetime import datetime, timedelta, timezone

code = runpy.run_path("/canary-scripts/logs-check.py", run_name="canary")
preflight = {"ollama": code["ollama_preflight"]()}
if not (preflight["ollama"]["model_present"] and preflight["ollama"]["ok"]):
    raise AssertionError("Canary validation failed: canary_logs_check.py check 10")
start = datetime(2026, 11, 28, tzinfo=timezone.utc)
entries = [
    {
        "namespace": "canary",
        "container": "postgres",
        "pod": "synthetic-postgres",
        "line": "ERROR: remaining connection slots are reserved for superuser connections",
        "ts": start.isoformat(),
        "ts_ns": 1,
    }
]
analysis = code["analyze_logs_with_ollama"](
    start, start + timedelta(days=1), preflight, "", {"real_fault_candidates": entries}
)
print(json.dumps({"canary": "logs-check-output", "analysis": analysis}), flush=True)
if not preflight["analyst_execution"]["ok"]:
    raise AssertionError("Canary validation failed: canary_logs_check.py check 26")
if not (analysis.strip() and "<think>" not in analysis):
    raise AssertionError("Canary validation failed: canary_logs_check.py check 27")
if not "user impact: unverified" in analysis.replace("*", "").lower():
    raise AssertionError("Canary validation failed: canary_logs_check.py check 28")
if not "service unavailability" not in analysis.lower():
    raise AssertionError("Canary validation failed: canary_logs_check.py check 29")
if not "sustained outage" not in analysis.lower():
    raise AssertionError("Canary validation failed: canary_logs_check.py check 30")
if not any((word in analysis.lower() for word in ("connection", "postgres", "slot"))):
    raise AssertionError("Canary validation failed: canary_logs_check.py check 31")
print(
    json.dumps(
        {
            "canary": "logs-check",
            "ok": True,
            "execution": preflight["analyst_execution"],
            "analysis": analysis,
        }
    )
)
