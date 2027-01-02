"""Require same-process evidence for the Longhorn loopback notification exception."""

import json
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import yaml

from falco.enricher import longhorn as lh
from falco.enricher import relay

POD = "instance-manager-" + "a" * 32
NODE = "node-a"
REVIEWED = [
    (15, 0, "ipv6", "::1", 8501, False),
    (16, 0, "ipv6", "::1", 8502, False),
    (33, 0, "ipv4", "127.0.0.1", 8500, True),
    (23, 1, "ipv6", "::1", 8503, False),
    (144, 2, "ipv6", "::1", 8501, False),
]
BIRTH = 1797435569532922990
CID = "0123456789ab"
PROBE = "/tmp/kubelet-detect-safe-umount3300754794"  # nosec B108
DESCRIPTION = "15:39:29.532985336: Warning " + lh.RULE + " | fixture"


def record(kind, age, parent=False, **fields):
    """Build a bounded Falco event with a common identity and nanosecond clock."""
    data = {
        "container.id": CID,
        "k8s.ns.name": "longhorn-system",
        "k8s.pod.name": POD,
        "container.image.repository": lh.IMAGE,
        "container.image.tag": "v1.13.1",
        "user.uid": 0,
        "proc.pid": 184550 if parent else 147053,
        "proc.ppid": 184550,
        "proc.name": "longhorn-instan",
        "proc.pname": "longhorn-instan",
        "proc.exepath": lh.MANAGER if age < 200000 else "/usr/bin/umount",
        "evt.time": BIRTH + age,
        "evt.type": kind,
        "evt.rawres": 0,
        **fields,
    }
    return {
        "hostname": NODE,
        "source": "syscall",
        "rule": lh.NOTICE,
        "priority": "Notice",
        "output_fields": data,
    }


def fixture(shape):
    """Pair a candidate with a synthetic complete mount-check trace."""
    old, fd, family, ip, port, server = shape
    warning = record(
        "dup3",
        62346,
        **{
            "proc.duration": 62346,
            "proc.exepath": "/tini",
            "thread.tid": 147053,
            "evt.rawarg.oldfd": old,
            "evt.rawres": fd,
            "fd.num": fd,
            "fd.type": family,
            "fd.cip": ip,
            "fd.sport": port,
            "fd.l4proto": "tcp",
            "fd.is_server": server,
            "fd.name": f"{ip}:42500->{ip}:{port}",
            "container.name": "instance-manager",
        },
    )
    warning.update(rule=lh.RULE, output=DESCRIPTION + "\n", priority="Warning")
    rows = [
        record(
            "openat",
            -120000,
            True,
            **{"fd.name": "/dev/null", "evt.rawres": old if fd == 0 else 15},
        ),
        record("pipe2", -100000, True, **{"evt.rawarg.fd2": old if fd else 21}),
        record("clone", 0),
        warning,
        record("execve", 263482),
        record(
            "openat",
            1298928,
            **{"fd.name": PROBE, "evt.rawres": 3},
        ),
        record("procexit", 7660193),
    ]
    alert = {
        "labels": {
            **lh.IDENTITY,
            "container_name": "instance-manager",
            "hostname": NODE,
            "k8s_pod_name": POD,
            "container_id": CID,
            "proc_exepath": "/tini",
        },
        "annotations": {"description": DESCRIPTION},
        "endsAt": "2026-12-16T15:54:29.532Z",
    }
    return alert, rows


def check(alert, rows):
    """Run the filter without a live gateway or timer."""
    return lh.confirmed(alert, lambda _cid, _time: rows, lambda _delay: None)


class LonghornAlerts(unittest.TestCase):
    """Preserve warnings for incomplete or ambiguous evidence."""

    def test_diagnostics_follow_the_reviewed_pod(self):
        """Keep the new Pod scoped to Notice with no static Warning bypass."""
        config = Path(__file__).resolve().parents[1] / "falco" / "values.yaml"
        rules = yaml.safe_load(config.read_text())["customRules"]
        (notice,) = yaml.safe_load(rules["runtime-longhorn-fd-context.yaml"])
        self.assertEqual(notice["rule"], lh.NOTICE)
        self.assertEqual(notice["priority"], "NOTICE")
        condition = " ".join(notice["condition"].split())
        self.assertIn("k8s.pod.name startswith instance-manager-", condition)
        self.assertIn(
            "(container.name = instance-manager or container.name = val(container.id))",
            condition,
        )
        self.assertNotIn("fd.num", condition)
        self.assertNotIn("longhorn", rules["runtime-safe-output.yaml"])

    @patch.object(lh, "kubernetes_owner")
    def test_id_fallback_requires_the_same_probe(self, owner):
        """Neither Kubernetes identity nor a short name alone confirms a probe."""
        alert, rows = fixture(REVIEWED[0])
        self.assertTrue(check(alert, rows))
        owner.assert_not_called()
        warning = rows[3]["output_fields"]
        alert["labels"]["container_name"] = CID
        self.assertFalse(check(alert, rows))
        warning["container.name"] = CID
        for missing in (4, 5, 6):
            self.assertFalse(check(alert, rows[:missing] + rows[missing + 1 :]))
        alert["labels"]["container_name"] = warning["container.name"] = "abcdef123456"
        self.assertFalse(check(alert, rows))
        owner.assert_not_called()
        alert["labels"]["container_name"] = warning["container.name"] = CID
        owner.return_value = True
        self.assertTrue(check(alert, rows))
        owner.assert_called_once_with(warning, NODE)
        owner.return_value = False
        self.assertFalse(check(alert, rows))
        owner.side_effect = TimeoutError
        self.assertFalse(check(alert, rows))

    @patch.object(lh.ssl, "create_default_context")
    @patch.object(lh.Path, "read_text", return_value="fixture")
    @patch.object(lh, "HTTPSConnection")
    def test_pod_lookup(self, connect, read, context):
        """Bind the short name to the running instance-manager on the reporting node."""
        alert, rows = fixture(REVIEWED[0])
        alert["labels"]["container_name"] = rows[3]["output_fields"][
            "container.name"
        ] = CID
        owner = {
            "controller": True,
            "kind": "InstanceManager",
            "name": POD,
            "apiVersion": "longhorn.io/v1beta2",
        }
        meta = {"name": POD, "namespace": "longhorn-system", "ownerReferences": [owner]}
        spec = {"nodeName": NODE, "serviceAccountName": "longhorn-service-account"}
        running = {"startedAt": "2026-12-15T00:00:00Z"}
        container = {
            "name": "instance-manager",
            "image": lh.IMAGE + ":v1.13.1",
            "containerID": "containerd://" + CID + "f" * 52,
            "state": {"running": running},
        }
        status = {"phase": "Running", "containerStatuses": [container]}
        pod = {"metadata": meta, "spec": spec, "status": status}
        api = connect.return_value
        response = api.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.side_effect = lambda _: json.dumps(pod)
        self.assertTrue(check(alert, rows))
        self.assertEqual(
            api.request.call_args.args,
            ("GET", f"/api/v1/namespaces/longhorn-system/pods/{POD}"),
        )
        api.close.assert_called_once()
        for obj, change in (
            (owner, {"controller": False}),
            (owner, {"kind": "ReplicaSet"}),
            (meta, {"name": POD + "0"}),
            (meta, {"namespace": "other"}),
            (meta, {"deletionTimestamp": "2026-12-17T00:00:00Z"}),
            (spec, {"nodeName": "other"}),
            (spec, {"serviceAccountName": "default"}),
            (running, {"startedAt": "2026-12-17T00:00:00Z"}),
            (container, {"containerID": "containerd://" + "f" * 64}),
            (container, {"containerID": "containerd://" + CID}),
            (container, {"name": "sidecar"}),
            (container, {"image": lh.IMAGE + ":v1.13.2"}),
            (status, {"containerStatuses": [container, container]}),
        ):
            with self.subTest(change=change), patch.dict(obj, change):
                self.assertFalse(check(alert, rows))
        response.status = 403
        self.assertFalse(check(alert, rows))

    def test_dynamic_identity(self):
        """Pod, node and patch can rotate together, never within a trace."""
        alert, rows = fixture(REVIEWED[1])
        for row in rows:
            row["hostname"] = alert["labels"]["hostname"] = "node-b"
            row["output_fields"]["k8s.pod.name"] = alert["labels"]["k8s_pod_name"] = (
                "instance-manager-" + "b" * 32
            )
            row["output_fields"]["container.image.tag"] = "v1.13.4"
        self.assertTrue(check(alert, rows))
        rows[0]["hostname"] = NODE
        self.assertFalse(check(alert, rows))

    def check_retries(self, alert, rows, flow, local):
        """Only retry an empty cross-Pod query within the scheduling budget."""
        valid = [{"flow": flow}]
        dropped = [{"flow": dict(flow, verdict="DROPPED")}]
        for responses, expected, reason in [
            ([[], valid], True, "probe_without_flow" if local else "probe_confirmed"),
            (
                [[], [], valid],
                True,
                "probe_without_flow" if local else "probe_confirmed",
            ),
            ([[], [], []], True, "probe_without_flow"),
            ([None, valid], False, "hubble_error"),
            (
                [[{"flow": dict(flow, trace_observation_point="FROM_ENDPOINT")}]],
                False,
                "missing_endpoint_trace",
            ),
            ([[{"lost_events": {}}], valid], False, "network_error"),
            ([dropped, valid], False, "owner_or_verdict"),
            ([TimeoutError("private message"), valid], False, "hubble_error"),
        ]:
            delayed = Mock(side_effect=responses)
            pause = Mock()
            with patch("builtins.print") as log:
                result = lh.confirmed(alert, Mock(return_value=rows), pause, delayed)
            attempts = 1 if local or responses[0] != [] else len(responses)
            self.assertEqual(result, expected)
            self.assertEqual(
                delayed.call_args_list, [delayed.call_args_list[0]] * attempts
            )
            self.assertEqual(
                pause.call_args_list, [call(0.75), call(0.5), call(0.85)][:attempts]
            )
            self.assertIn("reason=" + reason, str(log.call_args_list))
            self.assertNotIn("private message", str(log.call_args_list))
        if not local:
            delayed = Mock(side_effect=[[], TimeoutError(), valid])
            with patch("builtins.print") as log:
                self.assertFalse(
                    lh.confirmed(alert, Mock(return_value=rows), Mock(), delayed)
                )
            self.assertEqual(delayed.call_count, 2)
            self.assertIn(
                "reason=hubble_error error=TimeoutError attempts=2",
                str(log.call_args_list),
            )
            delayed = Mock(side_effect=[[], dropped, valid])
            self.assertFalse(
                lh.confirmed(alert, Mock(return_value=rows), Mock(), delayed)
            )
            self.assertEqual(delayed.call_count, 2)
            with patch.object(lh.evidence.time, "monotonic", side_effect=[0, 2.2]):
                delayed = Mock(side_effect=[[], valid])
                self.assertFalse(
                    lh.confirmed(alert, Mock(return_value=rows), Mock(), delayed)
                )
                delayed.assert_called_once()

    def test_network_identity(self):
        """Exercise manager, cross-Pod and self connections and incomplete flows."""
        for server, local in [(True, False), (False, False), (True, True)]:
            alert, rows = fixture(REVIEWED[3])
            f = rows[3]["output_fields"]
            src, dst = "10.42.1.5", "10.42.2.16"
            if local:
                src = dst
            port = 8501 if server and not local else 10816
            f.update(
                {
                    "fd.type": "ipv4",
                    "fd.cip": src,
                    "fd.sport": port,
                    "fd.is_server": server,
                    "fd.name": f"{src}:33000->{dst}:{port}",
                }
            )
            labels = [
                "k8s:io.cilium.k8s.policy.serviceaccount=longhorn-service-account"
            ]
            im = {
                "namespace": "longhorn-system",
                "cluster_name": "default",
                "pod_name": POD,
                "labels": labels
                + [
                    "k8s:longhorn.io/component=instance-manager",
                    "k8s:longhorn.io/managed-by=longhorn-manager",
                ],
            }
            manager = {
                **im,
                "pod_name": "longhorn-manager-abcde",
                "labels": labels + ["k8s:app=longhorn-manager"],
                "workloads": [{"kind": "DaemonSet", "name": "longhorn-manager"}],
            }
            flow = {
                "time": "2026-12-16T15:39:29.532Z",
                "verdict": "FORWARDED",
                "trace_observation_point": "TO_ENDPOINT",
                "is_reply": False,
                "IP": {"source": "10.42.1.5", "destination": dst},
                "l4": {
                    "TCP": {
                        "source_port": 33000,
                        "destination_port": 8501 if local else port,
                    }
                },
                "source": manager if server or local else im,
                "destination": (
                    im
                    if server or local
                    else {**im, "pod_name": "instance-manager-" + "c" * 32}
                ),
            }

            def verify(alert=alert, rows=rows, flow=flow):
                return lh.confirmed(
                    alert, lambda *_: rows, lambda _: None, lambda *_: [{"flow": flow}]
                )

            self.check_retries(alert, rows, flow, local)
            for index in range(len(rows)):
                empty = Mock(return_value=[])
                partial = rows[:index] + rows[index + 1 :]
                self.assertFalse(
                    lh.confirmed(alert, Mock(return_value=partial), Mock(), empty)
                )
                empty.assert_not_called()
            self.assertTrue(verify())
            flow["verdict"] = "DROPPED"
            self.assertFalse(verify())
            flow["verdict"] = "FORWARDED"
            for changes in ({"namespace": "other"}, {"labels": []}):
                with patch.dict(flow["source"], changes):
                    self.assertFalse(verify())
            with patch.dict(flow, time="2026-12-16T15:40:00Z"):
                self.assertFalse(verify())
            with patch.dict(flow["l4"]["TCP"], destination_port=4444):
                self.assertFalse(verify())
            with patch.dict(
                f, **{"fd.sport": 4444, "fd.name": f"{src}:33000->{dst}:4444"}
            ):
                self.assertFalse(verify())
            f["fd.name"] = f"{src}:33000->203.0.113.1:{port}"
            self.assertFalse(verify())

    def test_require_complete_trace_for_each_tuple(self):
        """Require the full probe for every accepted descriptor."""
        for shape in REVIEWED:
            alert, rows = fixture(shape)
            self.assertTrue(check(alert, rows[::-1]))
            for index in range(len(rows)):
                self.assertFalse(check(alert, rows[:index] + rows[index + 1 :]))
            self.assertFalse(check(alert, rows + [record("connect", 100000)]))
            self.assertFalse(check(alert, rows + [record("execve", 110000)]))
            self.assertFalse(
                check(
                    alert,
                    rows
                    + [record("close", -1000, True, **{"evt.rawarg.fd": shape[0]})],
                )
            )

    def test_unreviewed_events_are_forwarded(self):
        """Reject altered identities, endpoints and child events."""
        shape = (15, 0, "ipv6", "::1", 8501, False)
        for index, field, value in [
            (0, "proc.pid", 1),
            (0, "fd.name", "/dev/other"),
            (1, "evt.rawarg.fd2", 15),
            (2, "evt.time", BIRTH + 1),
            (3, "evt.rawres", 1),
            (3, "evt.rawarg.oldfd", 16),
            (3, "fd.name", "::1:42500->2001:db8::1:8501"),
            (3, "fd.cip", "::2"),
            (3, "fd.is_server", True),
            (3, "fd.sport", 9000),
            (3, "fd.l4proto", "udp"),
            (3, "proc.duration", 0),
            (3, "proc.exepath", "/bin/sh"),
            (3, "user.uid", 1),
            (3, "container.image.tag", "v1.13.2"),
            (3, "k8s.pod.name", "another"),
            (4, "proc.pid", 147054),
            (4, "proc.exepath", "/bin/sh"),
            (4, "evt.rawres", -1),
            (5, "fd.name", "/var/unrelated"),
            (5, "container.id", "another"),
            (6, "evt.time", BIRTH + 30000000),
        ]:
            with self.subTest(field=field):
                alert, rows = fixture(shape)
                rows[index]["output_fields"][field] = value
                self.assertFalse(check(alert, rows))
        for key in lh.IDENTITY:
            alert, rows = fixture(shape)
            del alert["labels"][key]
            self.assertFalse(check(alert, rows))

    def test_untrusted_warning_time(self):
        """Forward malformed timestamps without querying Loki or logging the body."""
        alert, _ = fixture(REVIEWED[0])
        description = alert["annotations"]["description"]
        for message in ("private", description[:12] + "private"):
            alert["annotations"]["description"] = message
            query = Mock()
            with patch("builtins.print") as log:
                self.assertFalse(lh.confirmed(alert, query, Mock()))
            query.assert_not_called()
            log.assert_called_once()
            self.assertNotIn("private", str(log.call_args_list))

    def test_evidence_unavailable_or_mismatched(self):
        """Fail open when lookup or message correlation fails."""
        alert, rows = fixture(next(iter(REVIEWED)))
        for error in (TimeoutError(), ValueError(), KeyError()):
            with patch.object(lh, "lookup", side_effect=error) as lookup:
                self.assertFalse(lh.confirmed(alert, lookup, lambda _: None))
                lookup.assert_called_once_with(CID, BIRTH + 62346)
        self.assertFalse(check(alert, [{}]))
        alert["annotations"]["description"] += " changed"
        self.assertFalse(check(alert, rows))
        with patch.object(lh, "confirmed", side_effect=[True, False]):
            self.assertEqual(relay.filter_alerts([alert, {}]), [{}])
