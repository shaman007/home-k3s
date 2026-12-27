"""Bounded evidence collection shared by Falco notification filters."""

import datetime as dt
import json
import re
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


def confirm(alert, verify, flows, query, pause):
    """Match the Sidekick timestamp and allow the trace and flow to arrive."""
    try:
        labels = alert["labels"]
        cid = labels["container_id"]
        if not re.fullmatch("[a-f0-9]{12}", cid):
            return False
        description = alert["annotations"]["description"]
        # Sidekick retains nanoseconds in the text but truncates endsAt to milliseconds.
        event = dt.datetime.fromisoformat(alert["endsAt"]) - dt.timedelta(seconds=900)
        if (
            event.utcoffset() != dt.timedelta(0)
            or event.time().isoformat(timespec="milliseconds") != description[:12]
        ):
            return False
        if not re.match(r"^\d\d:\d\d:\d\d\.\d{9}: Warning ", description):
            return False
        instant = int(event.timestamp()) * 1_000_000_000 + int(description[9:18])
        pause(0.75)
        rows = query(cid, instant)

        def observed(src, port, dst, service, when):
            """Retry only an empty result, never replace conflicting evidence."""
            result = flows(src, port, dst, service, when)
            if result == [] and service in (8501, 9141) and src != dst:
                print("empty Hubble result, retrying exact tuple", flush=True)
                pause(0.5)
                result = flows(src, port, dst, service, when)
            return result

        if not rows:
            print("no complete Loki response, forwarding alert", flush=True)
            return False
        return verify(rows, labels, description, instant, observed)
    except (
        HTTPException,
        IndexError,
        OSError,
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        OverflowError,
        RecursionError,
    ):
        return False
