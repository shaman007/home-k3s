"""Bounded evidence collection shared by Falco notification filters."""

import datetime as dt
import json
import re
import subprocess  # nosec B404
import time
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, build_opener

RULE = "Redirect STDOUT/STDIN to Network Connection in Container"
LOKI = "http://loki-gateway.loki.svc.cluster.local/loki/api/v1/query_range"
LIMIT = 128


class NoRedirect(HTTPRedirectHandler):
    """Keep the request on the configured gateway."""

    def redirect_request(self, *_args, **_kwargs):
        return None


def lookup(cid, instant, notice):
    """Fetch one bounded window for one validated container, with no redirects."""
    if not re.fullmatch("[a-f0-9]{12}", cid):
        return []
    query = f'{{job="falco",rule=~"{notice}|{RULE}"}} |= "{cid}"'
    params = urlencode(
        {
            "query": query,
            "start": instant - 5_000_000,
            "end": instant + 31_000_000,
            "limit": LIMIT,
        }
    )
    with build_opener(NoRedirect).open(f"{LOKI}?{params}", timeout=1) as response:
        payload = json.loads(response.read(512 * 1024))
    if payload["status"] != "success" or payload.get("warnings"):
        return []
    rows = [
        json.loads(line)
        for stream in payload["data"]["result"]
        for _, line in stream["values"]
    ]
    return rows if len(rows) < LIMIT else []


def diagnostic(cid, instant, reason, **fields):
    """Log only validated identifiers, fixed reasons and numeric counters."""
    details = " ".join(f"{key}={value}" for key, value in fields.items())
    print(
        f"correlation cid={cid} event_ns={instant} reason={reason} {details}",
        flush=True,
    )


def warning_time(cid, description, ends_at):
    """Recover the event time only when both timestamps agree."""
    # Sidekick retains nanoseconds in the text but truncates endsAt to milliseconds.
    event = dt.datetime.fromisoformat(ends_at) - dt.timedelta(seconds=900)
    if (
        event.utcoffset() != dt.timedelta(0)
        or event.time().isoformat(timespec="milliseconds") != description[:12]
    ):
        diagnostic(cid, 0, "timestamp_mismatch")
        return None
    if not re.match(r"^\d\d:\d\d:\d\d\.\d{9}: Warning ", description):
        diagnostic(cid, 0, "invalid_warning")
        return None
    return int(event.timestamp()) * 1_000_000_000 + int(description[9:18])


def confirm(alert, verify, flows, query, pause):
    """Match the Sidekick timestamp and allow the trace and flow to arrive."""
    stage = "timestamp"
    cid, instant = "-", 0
    attempts = 0
    started = time.monotonic()
    try:
        labels = alert["labels"]
        if not re.fullmatch("[a-f0-9]{12}", labels["container_id"]):
            return False
        cid = labels["container_id"]
        description = alert["annotations"]["description"]
        instant = warning_time(cid, description, alert["endsAt"])
        if instant is None:
            return False
        stage = "loki"
        pause(0.75)
        rows = query(cid, instant)

        def observed(src, port, dst, service, when):
            """Retry only an empty result, never replace conflicting evidence."""
            nonlocal stage, attempts
            stage = "hubble"
            delays = ()
            if src != dst:
                if service == 8501 or 10000 <= service <= 11999:
                    delays = (0.5, 0.85)
                elif service == 9141:
                    delays = (0.5,)
            attempts = 1
            result = flows(src, port, dst, service, when)
            for delay in delays:
                if result != []:
                    break
                if service != 9141 and time.monotonic() - started + delay > 2.5:
                    diagnostic(cid, instant, "retry_budget", attempts=attempts)
                    raise TimeoutError("Hubble retries incomplete")
                pause(delay)
                attempts += 1
                result = flows(src, port, dst, service, when)
            diagnostic(
                cid,
                instant,
                "hubble_rows" if result else "hubble_empty",
                port=service,
                attempts=attempts,
                rows=len(result),
            )
            stage = "network"
            return result

        if not rows:
            diagnostic(cid, instant, "loki_empty_or_incomplete")
            return False
        stage = "trace"
        return verify(rows, labels, description, instant, observed)
    except (
        subprocess.SubprocessError,
        HTTPException,
        IndexError,
        OSError,
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        OverflowError,
        RecursionError,
    ) as exc:
        diagnostic(
            cid, instant, stage + "_error", error=type(exc).__name__, attempts=attempts
        )
        return False
