"""Regression cases for identity-based suppression of Falco notifications."""

import importlib.util
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "falco_hubble_relay",
    Path(__file__).resolve().parents[1] / "falco/enricher/relay.py",
)
RELAY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RELAY)


def alert(src, dst, tag):
    """Build the actual Sidekick payload shape for the observed Falco event."""
    pod = "argocd-repo-server-6868d84794-2285m"
    message = (
        f"21:45:11.386571490: Warning {RELAY.RULE} | process=argocd-repo-ser "
        "executable= parent=<NA> pid=197325 tid=197325 ppid=<NA> vpid=10294 vtid=10294 "
        f"process_age_ns=107731 syscall=dup3 result=0 oldfd=10 fd=0 fd_type=ipv4 "
        f"connection={src}:48084->{dst}:8081 image_tag={tag} "
        f"socket_is_server=true protocol=tcp client_ip={src} server_port=8081 "
        "container_id=7a82a4bcb78e container=argocd-repo-server "
        f"image=quay.io/argoproj/argocd namespace=argocd pod={pod} uid=999"
    )
    return {
        "labels": {
            "source": "falco",
            "alertname": RELAY.RULE,
            "k8s_ns_name": "argocd",
            "k8s_pod_name": pod,
        },
        "annotations": {"description": message},
        "endsAt": "2026-12-02T22:00:11.386571490Z",
    }


def endpoint(name, kind, pod):
    """Mirror fields emitted by Cilium 1.20.5."""
    return {
        "namespace": "argocd",
        "cluster_name": "default",
        "pod_name": pod,
        "workloads": [{"name": name, "kind": kind}],
        "labels": [
            f"k8s:app.kubernetes.io/name={name}",
            f"k8s:io.cilium.k8s.policy.serviceaccount={name}",
        ],
    }


def flow(key, **overrides):
    """Build the capture-time flow record for a candidate."""
    src, port, dst, pod, instant = key
    return {
        "flow": {
            "time": instant.isoformat(),
            "verdict": "FORWARDED",
            "trace_observation_point": "TO_ENDPOINT",
            "is_reply": False,
            "IP": {"source": src, "destination": dst},
            "l4": {"TCP": {"source_port": port, "destination_port": 8081}},
            "source": endpoint(
                RELAY.CONTROLLER, "StatefulSet", RELAY.CONTROLLER + "-0"
            ),
            "destination": endpoint(RELAY.REPO, "Deployment", pod),
            **overrides,
        }
    }


class HubbleRelayTests(unittest.TestCase):
    """Keep warnings visible whenever identity evidence is incomplete."""

    def test_pod_ip_and_version_change(self):
        for src, dst, tag in [
            ("10.42.1.83", "10.42.1.155", "v3.6.4"),
            ("10.42.0.45", "10.42.2.19", "v4.0.1"),
        ]:
            item = alert(src, dst, tag)
            self.assertEqual([], RELAY.filter_alerts([item], lambda key: [flow(key)]))

    def test_wrong_peer_and_missing_or_ambiguous_evidence_stay_visible(self):
        item = alert("10.42.1.83", "10.42.1.155", "v3.6.4")
        key = RELAY.candidate(item)
        valid = flow(key)
        other = flow(
            key, source=endpoint("argocd-server", "Deployment", "argocd-server-x")
        )
        for records in (
            [],
            [other],
            [valid, other],
            [valid, {"lost_events": {}}],
            [flow(key, time="2026-12-02T21:40:00Z")],
            [flow(key, l4={"TCP": {"source_port": 48085, "destination_port": 8081}})],
            [
                flow(
                    key,
                    destination=endpoint(
                        RELAY.REPO, "Deployment", "argocd-repo-server-other"
                    ),
                )
            ],
            [flow(key, trace_observation_point="FROM_ENDPOINT")],
        ):
            self.assertEqual([item], RELAY.filter_alerts([item], lambda _, records=records: records))

    def test_lookup_failure_and_non_candidate_stay_visible(self):
        item = alert("10.42.1.83", "10.42.1.155", "v3.6.4")
        other = {**item, "labels": {**item["labels"], "k8s_ns_name": "monitoring"}}

        def unavailable(_):
            raise TimeoutError

        self.assertEqual([item, other], RELAY.filter_alerts([item, other], unavailable))
        self.assertIsNone(RELAY.candidate(other))
