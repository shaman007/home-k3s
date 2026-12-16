"""Require same-process evidence for the Longhorn loopback notification exception."""

import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from falco.enricher import longhorn as lh
from falco.enricher import relay

BIRTH = 1797435569532922990
CID = "0123456789ab"
PROBE = "/tmp/kubelet-detect-safe-umount3300754794"  # nosec B108
DESCRIPTION = "15:39:29.532985336: Warning " + lh.RULE + " | fixture"


def record(kind, age, parent=False, **fields):
    """Build a bounded Falco event with a common identity and nanosecond clock."""
    data = {
        "container.id": CID,
        "k8s.ns.name": "longhorn-system",
        "k8s.pod.name": lh.POD,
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
        "hostname": lh.NODE,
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
        record("openat", -120000, True, **{"fd.name": "/dev/null", "evt.rawres": 15}),
        record("pipe2", -100000, True, **{"evt.rawarg.fd2": 21}),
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
        "labels": {**lh.IDENTITY, "container_id": CID, "proc_exepath": "/tini"},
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
        self.assertIn(
            f"(k8s.pod.name = {lh.POD} and container.image.tag = v1.13.1)", condition
        )
        self.assertIn("container.name = instance-manager", condition)
        self.assertIn("container.image.tag = v1.13.1 and fd.num in (15, 21)", condition)
        self.assertNotIn(lh.POD, rules["runtime-safe-output.yaml"])

    def test_require_complete_trace_for_each_tuple(self):
        """Require the full probe for every accepted descriptor."""
        for shape in lh.REVIEWED:
            alert, rows = fixture(shape)
            self.assertTrue(check(alert, rows[::-1]))
            for index in range(len(rows)):
                self.assertFalse(check(alert, rows[:index] + rows[index + 1 :]))
            self.assertFalse(check(alert, rows + [record("connect", 100000)]))
            self.assertFalse(check(alert, rows + [record("execve", 110000)]))
            self.assertFalse(
                check(
                    alert,
                    rows + [record("close", -1000, True, **{"evt.rawarg.fd": 15})],
                )
            )

    def test_unreviewed_events_are_forwarded(self):
        """Reject altered identities, endpoints and child events."""
        shape = (15, 0, "ipv6", "::1", 8501, False)
        for index, field, value in [
            (0, "proc.pid", 1),
            (0, "fd.name", "/dev/other"),
            (1, "evt.rawarg.fd2", 22),
            (2, "evt.time", BIRTH + 1),
            (3, "evt.rawres", 1),
            (3, "evt.rawarg.oldfd", 16),
            (3, "fd.name", "::1:42500->2001:db8::1:8501"),
            (3, "fd.cip", "::2"),
            (3, "fd.is_server", True),
            (3, "fd.sport", 8503),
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

    def test_evidence_unavailable_or_mismatched(self):
        """Fail open when lookup or message correlation fails."""
        alert, rows = fixture(next(iter(lh.REVIEWED)))
        for error in (TimeoutError(), ValueError(), KeyError()):
            with patch.object(lh, "lookup", side_effect=error) as lookup:
                self.assertFalse(lh.confirmed(alert, lookup, lambda _: None))
                lookup.assert_called_once_with(CID, BIRTH + 62346)
        self.assertFalse(check(alert, [{}]))
        alert["annotations"]["description"] += " changed"
        self.assertFalse(check(alert, rows))
        with patch.object(lh, "confirmed", side_effect=[True, False]):
            self.assertEqual(relay.filter_alerts([alert, {}]), [{}])
