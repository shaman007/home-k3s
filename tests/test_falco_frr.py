"""Regression cases for the same-node Prometheus FRR scrape."""

import unittest
from unittest.mock import Mock, patch

from falco.enricher import frr, relay

BIRTH = 1798385096794069139
DESCRIPTION = "15:24:56.794123778: Warning " + frr.evidence.RULE + " | fixture"
POD = "metallb-frr-k8s-abcde"
CID = "0123456789ab"
CLIENT = "10.42.0.178"


def fixture():
    """Reproduce the observed child sequence without retaining raw logs."""
    alert = {
        "labels": dict(frr.IDENTITY, k8s_pod_name=POD, container_id=CID),
        "annotations": {"description": DESCRIPTION},
        "endsAt": "2026-12-27T15:39:56.794Z",
    }
    rows = []
    for kind, age, result, old in [
        ("clone", 0, 0, None),
        ("dup3", 54639, 0, 11),
        ("dup3", 56289, 1, 13),
        ("dup3", 57349, 2, 13),
        ("execve", 269438, 0, None),
        ("procexit", 14403212, None, None),
    ]:
        child = kind in ("execve", "procexit")
        warning = old == 11
        fields = {
            "container.id": CID,
            "container.image.repository": frr.IMAGE,
            "container.image.tag": "10.6.2",
            "k8s.ns.name": "metallb-system",
            "k8s.pod.name": POD,
            "user.uid": 100,
            "proc.pid": 24,
            "thread.tid": 24,
            "proc.ppid": 20,
            "proc.pname": "<NA>",
            "proc.duration": age,
            "proc.name": "vtysh" if child else "frr-metrics",
            "proc.exepath": "/usr/bin/vtysh" if child else "",
            "evt.time": BIRTH + age,
            "evt.type": kind,
            "evt.rawres": result,
            "evt.rawarg.oldfd": old,
            "fd.name": "",
        }
        rows.append(
            {
                "rule": frr.evidence.RULE if warning else frr.NOTICE,
                "priority": "Warning" if warning else "Notice",
                "output": DESCRIPTION if warning else "",
                "source": "syscall",
                "hostname": "w386",
                "output_fields": fields,
            }
        )
    rows[1]["output_fields"].update(
        {
            "container.name": "frr-metrics",
            "fd.type": "ipv4",
            "fd.num": 0,
            "fd.name": f"{CLIENT}:54620->192.168.30.209:9141",
            "fd.cip": CLIENT,
            "fd.sport": 9141,
            "fd.is_server": False,
            "fd.l4proto": "tcp",
        }
    )
    flow = {
        "node_name": "w386",
        "traffic_direction": "EGRESS",
        "trace_observation_point": "TO_STACK",
        "verdict": "FORWARDED",
        "is_reply": False,
        "time": "2026-12-27T15:24:56.794Z",
        "IP": {"source": CLIENT, "destination": "192.168.30.209"},
        "l4": {"TCP": {"source_port": 54620, "destination_port": 9141}},
        "destination": {
            "identity": 1,
            "labels": ["reserved:host", "reserved:kube-apiserver"],
        },
        "source": {
            "namespace": "monitoring",
            "cluster_name": "default",
            "pod_name": "prometheus-deployment-64bf9c8cc4-abcde",
            "workloads": [{"kind": "Deployment", "name": "prometheus-deployment"}],
            "labels": [
                "k8s:app=prometheus-server",
                "k8s:io.cilium.k8s.policy.serviceaccount=prometheus-server",
            ],
        },
    }
    return alert, rows, flow


class FrrAlerts(unittest.TestCase):
    """Preserve alerts for every near miss."""

    def test_trace(self):
        """Neither workload identity nor vtysh alone is sufficient."""
        alert, rows, flow = fixture()

        def verify():
            return frr.confirmed(
                alert, lambda *_: [{"flow": flow}], lambda *_: rows, lambda _: None
            )

        self.assertTrue(verify())
        for index, field, value in [
            (0, "proc.pid", 25),
            (1, "evt.rawarg.oldfd", 10),
            (1, "fd.num", 1),
            (1, "fd.is_server", True),
            (1, "fd.sport", 8080),
            (1, "proc.exepath", "/bin/sh"),
            (1, "container.image.tag", "latest"),
            (2, "fd.name", "socket"),
            (3, "evt.rawarg.oldfd", 14),
            (4, "proc.exepath", "/bin/sh"),
            (5, "proc.ppid", 1),
        ]:
            with patch.dict(rows[index]["output_fields"], {field: value}):
                self.assertFalse(verify())
        for field in frr.IDENTITY:
            with patch.dict(alert["labels"], {field: "other"}):
                self.assertFalse(verify())
        rows.pop()
        self.assertFalse(verify())

    def test_flows(self):
        """A conflicting observation must survive even alongside valid evidence."""
        alert, rows, flow = fixture()
        for target, key, value in [
            (flow, "node_name", "other"),
            (flow, "time", "2026-12-27T15:24:59Z"),
            (flow, "verdict", "DROPPED"),
            (flow, "is_reply", True),
            (flow, "trace_observation_point", "TO_ENDPOINT"),
            (flow["IP"], "source", "10.42.0.179"),
            (flow["IP"], "destination", "192.168.30.100"),
            (flow["l4"]["TCP"], "source_port", 54621),
            (flow["l4"]["TCP"], "destination_port", 80),
            (flow["source"], "labels", ["k8s:app=prometheus-server"]),
            (flow["source"], "workloads", []),
            (flow["source"], "namespace", "default"),
            (flow["destination"], "labels", ["reserved:remote-node"]),
        ]:
            with patch.dict(target, {key: value}):
                flows = Mock(return_value=[{"flow": fixture()[2]}, {"flow": flow}])
                self.assertFalse(
                    frr.confirmed(alert, flows, lambda *_: rows, lambda _: None)
                )
                flows.assert_called_once()

    def test_policy_verdict_alone_is_insufficient(self):
        """Require a TO_STACK trace even when Hubble includes a policy decision."""
        alert, rows, flow = fixture()
        policy = dict(flow, event_type={"type": 5})
        del policy["trace_observation_point"]
        for records, expected in [([policy], False), ([policy, flow], True)]:
            observed = Mock(return_value=[{"flow": entry} for entry in records])
            self.assertEqual(
                frr.confirmed(alert, observed, Mock(return_value=rows), lambda _: None),
                expected,
            )

    def test_relay(self):
        """Keep unrelated events and fail open on data loss."""
        alert, rows, flow = fixture()
        with (
            patch.object(frr.evidence, "lookup", return_value=rows),
            patch.object(relay, "observe") as observe,
        ):
            observe.return_value = [{"flow": flow}]
            self.assertEqual(relay.filter_alerts([alert, {}]), [{}])
            observe.return_value = [{"lost_events": {}}]
            self.assertEqual(relay.filter_alerts([alert]), [alert])
