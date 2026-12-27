"""Confirm the reviewed local Prometheus scrape and FRR child lifecycle."""

import datetime as dt
import ipaddress
import re
import time

if __package__:
    from falco.enricher import evidence
else:
    import evidence

NOTICE = "FRR metrics safe process lifecycle"
HOST = "w386"
ADDRESS = "192.168.30.209"
IMAGE = "quay.io/frrouting/frr"
IDENTITY = {
    "source": "falco",
    "eventsource": "syscall",
    "alertname": evidence.RULE,
    "rule": evidence.RULE,
    "hostname": HOST,
    "k8s_ns_name": "metallb-system",
    "container_name": "frr-metrics",
    "container_image_repository": IMAGE,
    "proc_name": "frr-metrics",
    "user_uid": "100",
}


def scrape(event, flows):
    """Require the precise forwarded request to the reporting host."""
    client = str(ipaddress.IPv4Address(event["fd.cip"]))
    match = re.fullmatch(
        re.escape(client) + r":([1-9][0-9]{0,4})->" + re.escape(ADDRESS) + ":9141",
        event["fd.name"],
    )
    if not match or not client.startswith("10.42.0."):
        return False
    port = int(match[1])
    if not 1024 <= port <= 65535:
        return False
    when = dt.datetime.fromtimestamp(event["evt.time"] / 1e9, dt.UTC)
    peer = None
    forwarded = False
    for row in flows(client, port, ADDRESS, 9141, when):
        flow = row["flow"]
        source = flow["source"]
        tcp = flow["l4"]["TCP"]
        if not (
            flow["node_name"] == HOST
            and flow["traffic_direction"] == "EGRESS"
            and flow["verdict"] == "FORWARDED"
            and flow["is_reply"] is False
            and flow["IP"]["source"] == client
            and flow["IP"]["destination"] == ADDRESS
            and tcp["source_port"] == port
            and tcp["destination_port"] == 9141
            and abs(dt.datetime.fromisoformat(flow["time"]) - when)
            <= dt.timedelta(seconds=2)
            and flow["destination"]["identity"] == 1
            and "reserved:host" in flow["destination"]["labels"]
            and source["namespace"] == "monitoring"
            and source["cluster_name"] == "default"
            and source["workloads"]
            == [{"kind": "Deployment", "name": "prometheus-deployment"}]
            and re.fullmatch(
                r"prometheus-deployment-[a-z0-9]{9,10}-[a-z0-9]{5}", source["pod_name"]
            )
            and {
                "k8s:app=prometheus-server",
                "k8s:io.cilium.k8s.policy.serviceaccount=prometheus-server",
            }
            <= set(source["labels"])
            and (peer is None or peer == source)
        ):
            return False
        peer = source
        if flow.get("trace_observation_point") == "TO_STACK":
            forwarded = True
        elif "trace_observation_point" in flow or flow["event_type"]["type"] != 5:
            return False  # Only an accompanying policy verdict may lack a trace point.
    return forwarded


def confirms(rows, labels, description, instant, flows):
    """Require exactly the observed six events, all on the same thread."""
    if len(rows) != 6:
        return False
    ordered = sorted(rows, key=lambda row: row["output_fields"]["evt.time"])
    fields = [row["output_fields"] for row in ordered]
    clone, warning, out, err, run, end = fields
    birth = clone["evt.time"]
    if not (
        [f["evt.type"] for f in fields]
        == ["clone", "dup3", "dup3", "dup3", "execve", "procexit"]
        and [f["evt.rawres"] for f in fields[:5]] == [0, 0, 1, 2, 0]
        and warning["evt.time"] == instant
        and birth
        < instant
        < out["evt.time"]
        < err["evt.time"]
        < run["evt.time"]
        < end["evt.time"]
        and instant - birth < 1_000_000
        and run["evt.time"] - birth < 2_000_000
        and end["evt.time"] - birth < 30_000_000
        and ordered[1]["output"].rstrip("\n") == description
        and warning["container.name"] == "frr-metrics"
        and warning["fd.num"] == 0
        and warning["fd.type"] == "ipv4"
        and warning["fd.l4proto"] == "tcp"
        and warning["fd.is_server"] is False
        and warning["fd.sport"] == 9141
        and warning["evt.rawarg.oldfd"] == 11
        and out["evt.rawarg.oldfd"] == err["evt.rawarg.oldfd"] == 13
        and out["fd.name"] == err["fd.name"] == ""
        and clone["proc.pid"] > 0
        and clone["proc.ppid"] > 0
    ):
        return False
    if not same_process(ordered, fields, labels, birth):
        return False
    return scrape(warning, flows)


def same_process(ordered, fields, labels, birth):
    """Reject mixed containers, child identities or inconsistent timestamps."""
    for index, (row, f) in enumerate(zip(ordered, fields)):
        expected = (evidence.RULE, "Warning") if index == 1 else (NOTICE, "Notice")
        if not (
            (row["rule"], row["priority"]) == expected
            and row["hostname"] == HOST
            and row["source"] == "syscall"
            and f["container.id"] == labels["container_id"]
            and f["container.image.repository"] == IMAGE
            and f["container.image.tag"] == "10.6.2"
            and f["k8s.ns.name"] == "metallb-system"
            and f["k8s.pod.name"] == labels["k8s_pod_name"]
            and f["user.uid"] == 100
            and f["proc.pid"] == f["thread.tid"] == fields[0]["proc.pid"]
            and f["proc.ppid"] == fields[0]["proc.ppid"]
            and f["proc.pname"] == "<NA>"
            and f["proc.duration"] == f["evt.time"] - birth
            and f["proc.name"] == ("frr-metrics" if index < 4 else "vtysh")
            and f["proc.exepath"] == ("" if index < 4 else "/usr/bin/vtysh")
        ):
            return False
    return True


def lookup(cid, instant):
    """Fetch only this workload's lifecycle and redirect records."""
    return evidence.lookup(cid, instant, NOTICE)


def confirmed(alert, flows, query=lookup, pause=time.sleep):
    """Reject other workloads before any lookup."""
    labels = alert["labels"]
    return (
        IDENTITY.items() <= labels.items()
        and re.fullmatch(r"metallb-frr-k8s-[a-z0-9]{5}", labels["k8s_pod_name"])
        is not None
        and evidence.confirm(alert, confirms, flows, query, pause)
    )
