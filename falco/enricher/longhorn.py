"""Confirm the specific Longhorn mount probe before suppressing a notification."""

import datetime as dt
import json
import re
import time
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, build_opener

RULE = "Redirect STDOUT/STDIN to Network Connection in Container"
NOTICE = "Longhorn instance-manager descriptor lifecycle"
POD = "instance-manager-4d133ecb16263416890559cdf710eba4"
NODE = "talos-qlw-pbh"
IMAGE = "docker.io/longhornio/longhorn-instance-manager"
MANAGER = "/usr/local/bin/longhorn-instance-manager"
LOKI = "http://loki-gateway.loki.svc.cluster.local/loki/api/v1/query_range"
LIMIT = 128
# (source descriptor, destination, family, loopback, service port, server side)
REVIEWED = {
    (15, 0, "ipv6", "::1", 8501, False),
    (15, 0, "ipv4", "127.0.0.1", 8500, True),
    (21, 1, "ipv6", "::1", 8503, False),
    (21, 2, "ipv6", "::1", 8503, False),
}
IDENTITY = {
    "source": "falco",
    "eventsource": "syscall",
    "alertname": RULE,
    "rule": RULE,
    "hostname": NODE,
    "k8s_ns_name": "longhorn-system",
    "k8s_pod_name": POD,
    "container_name": "instance-manager",
    "container_image_repository": IMAGE,
    "proc_name": "longhorn-instan",
    "proc_pname": "longhorn-instan",
    "user_uid": "0",
}


# Only match a path in Falco telemetry. Never open it.
PROBE_FILE = re.compile(r"/tmp/kubelet-detect-safe-umount[0-9]+")  # nosec B108


class NoRedirect(HTTPRedirectHandler):
    """Keep the request on the configured gateway."""

    def redirect_request(self, *_args, **_kwargs):
        return None


def lookup(cid, instant):
    """Fetch one bounded window for one validated container, with no redirects."""
    if not re.fullmatch("[a-f0-9]{12}", cid):
        return []
    query = f'{{job="falco",rule=~"{NOTICE}|{RULE}"}} |= "{cid}"'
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


def reviewed_redirect(fields):
    """Match both endpoints and the exact direction of the captured dup3."""
    f = fields
    port = f["fd.sport"]
    ip = f["fd.cip"]
    shape = (
        f["evt.rawarg.oldfd"],
        f["fd.num"],
        f["fd.type"],
        ip,
        port,
        f["fd.is_server"],
    )
    return (
        shape in REVIEWED
        and isinstance(f["fd.is_server"], bool)
        and f["evt.type"] == "dup3"
        and f["evt.rawres"] == f["fd.num"]
        and f["fd.l4proto"] == "tcp"
        and re.fullmatch(
            rf"{re.escape(ip)}:[1-9][0-9]{{0,4}}->{re.escape(ip)}:{port}", f["fd.name"]
        )
        and int(f["fd.name"].split("->")[0].rsplit(":", 1)[1]) <= 65535
        and f["proc.name"] == f["proc.pname"] == "longhorn-instan"
        and f["proc.exepath"] in ("/tini", MANAGER)
        and f["container.name"] == "instance-manager"
        and f["proc.pid"] == f["thread.tid"]
        and f["proc.pid"] > 0
        and 0 < f["proc.duration"] < 1_000_000
    )


def mount_probe(events, redirect):
    """Require the parent's descriptor setup and the same child's complete probe."""
    birth = redirect["evt.time"] - redirect["proc.duration"]
    parent = [
        f
        for f in events
        if f["proc.pid"] == redirect["proc.ppid"]
        and f["proc.exepath"] == MANAGER
        and f["proc.name"] == "longhorn-instan"
        and birth - 2_000_000 < f["evt.time"] < birth
    ]
    child = sorted(
        (f for f in events if f["proc.pid"] == redirect["proc.pid"]),
        key=lambda f: f["evt.time"],
    )
    if not child or any(
        f["proc.ppid"] != redirect["proc.ppid"]
        or f["proc.pname"] != "longhorn-instan"
        or f["evt.type"] in ("connect", "socket", "accept", "accept4")
        for f in child
    ):
        return False
    execs = [f for f in child if f["evt.type"] in ("execve", "execveat")]
    if len(execs) != 1:
        return False
    run, exit_event = execs[0], child[-1]
    return (
        not any(
            f["evt.type"] == "close" and f["evt.rawarg.fd"] in (15, 21) for f in parent
        )
        and any(
            f["evt.type"] == "openat"
            and f["fd.name"] == "/dev/null"
            and f["evt.rawres"] == 15
            for f in parent
        )
        and any(f["evt.type"] == "pipe2" and f["evt.rawarg.fd2"] == 21 for f in parent)
        and child[0]["evt.type"] == "clone"
        and child[0]["evt.rawres"] == 0
        and child[0]["proc.name"] == "longhorn-instan"
        and child[0]["evt.time"] == birth
        and run["evt.type"] == "execve"
        and run["evt.rawres"] == 0
        and run["proc.exepath"] == exit_event["proc.exepath"] == "/usr/bin/umount"
        and redirect["evt.time"] < run["evt.time"] < birth + 2_000_000
        and exit_event["evt.type"] == "procexit"
        and exit_event["evt.time"] < birth + 30_000_000
        and any(
            f["evt.type"] == "openat"
            and f["evt.rawres"] >= 0
            and run["evt.time"] < f["evt.time"] < exit_event["evt.time"]
            and f["proc.exepath"] == "/usr/bin/umount"
            and PROBE_FILE.fullmatch(f["fd.name"])
            for f in child
        )
    )


def confirms(rows, labels, description, instant):
    """Bind the unmodified Sidekick message to its exact Falco event in Loki."""
    identity = {
        "container.id": labels["container_id"],
        "k8s.ns.name": "longhorn-system",
        "k8s.pod.name": POD,
        "container.image.repository": IMAGE,
        "container.image.tag": "v1.13.1",
        "user.uid": 0,
    }
    events, matches = [], []
    for row in rows:
        f = row["output_fields"]
        if row["hostname"] != NODE or row["source"] != "syscall":
            return False
        if not identity.items() <= f.items():
            return False
        if row["rule"] == NOTICE and row["priority"] == "Notice":
            events.append(f)
        elif (
            (row["rule"], row["priority"]) == (RULE, "Warning")
            and row["output"].rstrip("\n") == description
            and f["evt.time"] == instant
            and f["proc.exepath"] == labels["proc_exepath"]
            and reviewed_redirect(f)
        ):
            matches.append(f)
    return len(matches) == 1 and mount_probe(events, matches[0])


def confirmed(alert, query=lookup, pause=time.sleep):
    """Any missing, late or malformed evidence leaves the alert visible."""
    try:
        labels = alert["labels"]
        if not IDENTITY.items() <= labels.items() or labels["proc_exepath"] not in (
            "/tini",
            MANAGER,
        ):
            return False
        cid = labels["container_id"]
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
        pause(0.35)  # Allow the exit and Sidekick's separate Loki delivery to finish.
        return confirms(query(cid, instant), labels, description, instant)
    except (
        HTTPException,
        OSError,
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        OverflowError,
        RecursionError,
    ):
        return False
