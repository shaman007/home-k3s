"""Confirm the specific Longhorn mount probe before suppressing a notification."""

import datetime as dt
import ipaddress
import json
import re
import time
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, build_opener

RULE = "Redirect STDOUT/STDIN to Network Connection in Container"
NOTICE = "Longhorn instance-manager descriptor lifecycle"
POD = re.compile(r"instance-manager-[a-f0-9]{32}")
IMAGE = "docker.io/longhornio/longhorn-instance-manager"
MANAGER = "/usr/local/bin/longhorn-instance-manager"
LOKI = "http://loki-gateway.loki.svc.cluster.local/loki/api/v1/query_range"
LIMIT = 128
IDENTITY = {
    "source": "falco",
    "eventsource": "syscall",
    "alertname": RULE,
    "rule": RULE,
    "k8s_ns_name": "longhorn-system",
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


def endpoint(peer, manager=False):
    """Require the Cilium identity for the appropriate Longhorn component."""
    labels = set(peer["labels"])
    if (
        peer["namespace"] != "longhorn-system"
        or peer["cluster_name"] != "default"
        or "k8s:io.cilium.k8s.policy.serviceaccount=longhorn-service-account"
        not in labels
    ):
        return False
    if manager:
        return (
            "k8s:app=longhorn-manager" in labels
            and {"kind": "DaemonSet", "name": "longhorn-manager"} in peer["workloads"]
        )
    return (
        POD.fullmatch(peer["pod_name"]) is not None
        and {
            "k8s:longhorn.io/component=instance-manager",
            "k8s:longhorn.io/managed-by=longhorn-manager",
        }
        <= labels
    )


def reviewed_network(f, flows):
    """Validate local listeners or resolve both Pod identities at event time."""
    src, dst = f["fd.name"].split("->")
    src, client = src.rsplit(":", 1)
    dst, service = dst.rsplit(":", 1)
    port = f["fd.sport"]
    server = f["fd.is_server"]
    if (
        src != f["fd.cip"]
        or service != str(port)
        or type(port) is not int
        or not re.fullmatch("[1-9][0-9]{0,4}", client)
        or int(client) > 65535
        or type(server) is not bool
    ):
        return False
    if src == dst and (src, f["fd.type"]) in (("::1", "ipv6"), ("127.0.0.1", "ipv4")):
        return (src == "::1" and not server and 8500 <= port <= 8503) or (
            src == "127.0.0.1" and server and port == 8500
        )
    local = src == dst
    pods = ipaddress.IPv4Network("10.42.0.0/16")
    if (
        f["fd.type"] != "ipv4"
        or any(ipaddress.IPv4Address(ip) not in pods for ip in (src, dst))
        or not (port == 8501 if server and not local else 10000 <= port <= 11999)
    ):
        return False
    instant = dt.datetime.fromtimestamp(f["evt.time"] / 1e9, dt.UTC)
    # Same-Pod traffic can bypass Cilium. Confirm that address via a concurrent
    # manager request to the same Pod's control port instead.
    found = False
    for row in flows(src, int(client), dst, port, instant):
        flow = row["flow"]
        tcp = flow["l4"]["TCP"]
        if (
            flow["IP"]["destination"] != dst
            or tcp["destination_port"] != (8501 if local else port)
            or (
                not local
                and (flow["IP"]["source"] != src or tcp["source_port"] != int(client))
            )
            or abs(dt.datetime.fromisoformat(flow["time"]) - instant)
            > dt.timedelta(seconds=2)
        ):
            return False
        if not endpoint(flow["source"], server or local) or not endpoint(
            flow["destination"]
        ):
            return False
        owner = flow["destination" if server or local else "source"]
        if owner["pod_name"] != f["k8s.pod.name"] or flow["verdict"] != "FORWARDED":
            return False
        if (
            flow.get("trace_observation_point") == "TO_ENDPOINT"
            and flow["is_reply"] is False
        ):
            found = True
    return found


def reviewed_redirect(f):
    """Only consider a successful, pre-exec TCP stdio duplication."""
    return (
        f["evt.type"] == "dup3"
        and f["evt.rawarg.oldfd"] > 2
        and f["evt.rawres"] == f["fd.num"] in (0, 1, 2)
        and f["fd.l4proto"] == "tcp"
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
        and f["proc.exepath"] in (MANAGER, "/tini")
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
        or f["evt.type"] in ("connect", "socket", "socketpair", "accept", "accept4")
        for f in child
    ):
        return False
    execs = [f for f in child if f["evt.type"] in ("execve", "execveat")]
    if len(execs) != 1:
        return False
    run, exit_event = execs[0], child[-1]
    nulls = [
        f for f in parent if f["evt.type"] == "openat" and f["fd.name"] == "/dev/null"
    ]
    if len(nulls) != 1:
        return False
    pipes = [
        f
        for f in parent
        if f["evt.type"] == "pipe2" and f["evt.time"] > nulls[0]["evt.time"]
    ]
    if not pipes:
        return False
    stdin = nulls[0]["evt.rawres"]
    output = min(pipes, key=lambda f: f["evt.time"])["evt.rawarg.fd2"]
    return (
        stdin > 2
        and output > 2
        and stdin != output
        and redirect["evt.rawarg.oldfd"]
        == (stdin if redirect["fd.num"] == 0 else output)
        and not any(
            (f["evt.type"] == "close" and f["evt.rawarg.fd"] in (stdin, output))
            or (
                f["evt.type"] in ("dup", "dup2", "dup3", "fcntl")
                and f["evt.rawres"] in (stdin, output)
            )
            for f in parent
        )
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


def confirms(rows, labels, description, instant, flows):
    """Bind the unmodified Sidekick message to its exact Falco event in Loki."""
    tag = rows[0]["output_fields"]["container.image.tag"]
    if not re.fullmatch(r"v1[.]13[.][0-9]+", tag):
        return False
    identity = {
        "container.id": labels["container_id"],
        "k8s.ns.name": "longhorn-system",
        "k8s.pod.name": labels["k8s_pod_name"],
        "container.image.repository": IMAGE,
        "container.image.tag": tag,
        "user.uid": 0,
    }
    events, matches = [], []
    for row in rows:
        f = row["output_fields"]
        if row["hostname"] != labels["hostname"] or row["source"] != "syscall":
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
    return (
        len(matches) == 1
        and mount_probe(events, matches[0])
        and reviewed_network(matches[0], flows)
    )


def confirmed(alert, query=lookup, pause=time.sleep, flows=lambda *_: ()):
    """Any missing, late or malformed evidence leaves the alert visible."""
    try:
        labels = alert["labels"]
        if not IDENTITY.items() <= labels.items() or labels["proc_exepath"] not in (
            "/tini",
            MANAGER,
        ):
            return False
        if not POD.fullmatch(labels["k8s_pod_name"]) or not labels["hostname"]:
            return False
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
        pause(0.35)  # Allow the exit and Sidekick's separate Loki delivery to finish.
        return confirms(query(cid, instant), labels, description, instant, flows)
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
