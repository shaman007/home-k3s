"""Confirm the specific Longhorn mount probe before suppressing a notification."""

import datetime as dt
import ipaddress
import json
import re
import ssl
import time
from http.client import HTTPException, HTTPSConnection
from pathlib import Path

if __package__:
    from falco.enricher import evidence
else:
    import evidence

RULE = evidence.RULE
NOTICE = "Longhorn instance-manager descriptor lifecycle"
POD = re.compile(r"instance-manager-[a-f0-9]{32}")
IMAGE = "docker.io/longhornio/longhorn-instance-manager"
MANAGER = "/usr/local/bin/longhorn-instance-manager"
IDENTITY = {
    "source": "falco",
    "eventsource": "syscall",
    "alertname": RULE,
    "rule": RULE,
    "k8s_ns_name": "longhorn-system",
    "container_image_repository": IMAGE,
    "proc_name": "longhorn-instan",
    "proc_pname": "longhorn-instan",
    "user_uid": "0",
}


# Only match a path in Falco telemetry. Never open it.
PROBE_FILE = re.compile(r"/tmp/kubelet-detect-safe-umount[0-9]+")  # nosec B108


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


def reviewed_network(f, flows, reject):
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
        return reject("socket_fields")
    if src == dst and (src, f["fd.type"]) in (("::1", "ipv6"), ("127.0.0.1", "ipv4")):
        return (
            (src == "::1" and not server and 8500 <= port <= 8503)
            or (src == "127.0.0.1" and server and port == 8500)
            or reject("loopback_scope")
        )
    local = src == dst
    pods = ipaddress.IPv4Network("10.42.0.0/16")
    if (
        f["fd.type"] != "ipv4"
        or any(ipaddress.IPv4Address(ip) not in pods for ip in (src, dst))
        or not (port == 8501 if server and not local else 10000 <= port <= 11999)
    ):
        return reject("socket_scope")
    instant = dt.datetime.fromtimestamp(f["evt.time"] / 1e9, dt.UTC)
    # Same-Pod traffic can bypass Cilium. Confirm that address via a concurrent
    # manager request to the same Pod's control port instead.
    observations = flows(src, int(client), dst, port, instant)
    # Only an explicit empty response after the full probe and socket checks.
    if observations == []:
        evidence.diagnostic(f["container.id"], f["evt.time"], "probe_without_flow")
        return True
    found = False
    for row in observations:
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
            return reject("tuple_or_time")
        if not endpoint(flow["source"], server or local) or not endpoint(
            flow["destination"]
        ):
            return reject("peer_identity")
        owner = flow["destination" if server or local else "source"]
        if owner["pod_name"] != f["k8s.pod.name"] or flow["verdict"] != "FORWARDED":
            return reject("owner_or_verdict")
        if (
            flow.get("trace_observation_point") == "TO_ENDPOINT"
            and flow["is_reply"] is False
        ):
            found = True
    return found or reject("missing_endpoint_trace")


def kubernetes_owner(f, node):
    """Check only the named Pod, using a rotating token and the cluster CA."""
    name = f["k8s.pod.name"]
    cid = f["container.id"]
    if not POD.fullmatch(name) or not re.fullmatch("[a-f0-9]{12}", cid):
        return False
    root = Path("/var/run/longhorn-api")
    api = HTTPSConnection(
        "kubernetes.default.svc",
        context=ssl.create_default_context(cafile=str(root / "ca.crt")),
        timeout=0.6,
    )
    try:
        api.request(
            "GET",
            f"/api/v1/namespaces/longhorn-system/pods/{name}",
            headers={"Authorization": "Bearer " + (root / "token").read_text().strip()},
        )
        with api.getresponse() as response:
            if response.status != 200:
                return False
            pod = json.loads(response.read(512 * 1024))
    finally:
        api.close()

    return matches_pod(pod, f, node)


def matches_pod(pod, f, node):
    """Reject stale or conflicting container records, including Pod replacement."""
    name, cid = f["k8s.pod.name"], f["container.id"]
    meta, spec, status = pod["metadata"], pod["spec"], pod["status"]
    (owner,) = [ref for ref in meta["ownerReferences"] if ref.get("controller") is True]
    (container,) = [
        c for c in status["containerStatuses"] if c["name"] == "instance-manager"
    ]
    started = dt.datetime.fromisoformat(container["state"]["running"]["startedAt"])
    return (
        meta["name"] == name
        and meta["namespace"] == "longhorn-system"
        and not meta.get("deletionTimestamp")
        and owner["kind"] == "InstanceManager"
        and owner["apiVersion"] == "longhorn.io/v1beta2"
        and owner["name"] == name
        and spec["nodeName"] == node
        and spec["serviceAccountName"] == "longhorn-service-account"
        and status["phase"] == "Running"
        and container["image"] == IMAGE + ":" + f["container.image.tag"]
        and re.fullmatch(
            "containerd://" + cid + "[0-9a-f]{52}", container["containerID"]
        )
        is not None
        and started.utcoffset() == dt.timedelta(0)
        and started.timestamp() <= f["evt.time"] / 1e9
    )


def reviewed_redirect(f):
    """Only consider a successful, pre-exec TCP stdio duplication."""
    return (
        f["evt.type"] == "dup3"
        and f["evt.rawarg.oldfd"] > 2
        and f["evt.rawres"] == f["fd.num"] in (0, 1, 2)
        and f["fd.l4proto"] == "tcp"
        and f["proc.name"] == f["proc.pname"] == "longhorn-instan"
        and f["proc.exepath"] in ("/tini", MANAGER)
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

    def reject(reason):
        evidence.diagnostic(labels["container_id"], instant, reason)
        return False

    tag = rows[0]["output_fields"]["container.image.tag"]
    if not re.fullmatch(r"v1[.]13[.][0-9]+", tag):
        return reject("trace_identity")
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
        if (
            row["hostname"] != labels["hostname"]
            or row["source"] != "syscall"
            or not identity.items() <= f.items()
        ):
            return reject("trace_identity")
        if row["rule"] == NOTICE and row["priority"] == "Notice":
            events.append(f)
        elif (
            (row["rule"], row["priority"]) == (RULE, "Warning")
            and row["output"].rstrip("\n") == description
            and f["evt.time"] == instant
            and f["proc.exepath"] == labels["proc_exepath"]
            and f["container.name"] == labels["container_name"]
            and reviewed_redirect(f)
        ):
            matches.append(f)
    if len(matches) != 1:
        return reject("redirect_mismatch")
    if not mount_probe(events, matches[0]):
        return reject("mount_probe_mismatch")
    if labels["container_name"] != "instance-manager":
        try:
            if not kubernetes_owner(matches[0], labels["hostname"]):
                return reject("pod_identity_mismatch")
        except (
            HTTPException,
            OSError,
            KeyError,
            TypeError,
            ValueError,
            AttributeError,
        ):
            return reject("pod_lookup_error")
        evidence.diagnostic(labels["container_id"], instant, "pod_identity_confirmed")
    if not reviewed_network(matches[0], flows, reject):
        return False
    evidence.diagnostic(labels["container_id"], instant, "probe_confirmed")
    return True


def lookup(cid, instant):
    """Fetch only this workload's lifecycle and redirect records."""
    return evidence.lookup(cid, instant, NOTICE)


def confirmed(alert, query=lookup, pause=time.sleep, flows=lambda *_: ()):
    """Any missing, late or malformed evidence leaves the alert visible."""
    try:
        labels = alert["labels"]
        # Falco may expose the short runtime ID in place of the container name.
        if labels["container_name"] not in ("instance-manager", labels["container_id"]):
            return False
        if not IDENTITY.items() <= labels.items() or labels["proc_exepath"] not in (
            "/tini",
            MANAGER,
        ):
            return False
        if not POD.fullmatch(labels["k8s_pod_name"]) or not labels["hostname"]:
            return False
        return evidence.confirm(alert, confirms, flows, query, pause)
    except (KeyError, TypeError, AttributeError):
        return False
