"""Protect runtime sensor output privacy and the cross-namespace delivery boundary."""

import datetime
import http.server
import json
import os
import operator as operators
import re
from pathlib import Path
import socket
import subprocess  # nosec B404
import tempfile
import threading
import time
import unittest
import urllib.request

import yaml
from tests.runtime_binary import fixture_binary, wait_for_ready

ROOT = Path(__file__).resolve().parents[1]


def reviewed_macro_matches(macros, name, event):
    """Evaluate the reviewed predicate subset for boundary contracts, not BPF proof.

    No production code uses this helper. Falco's native validator separately checks
    field/operator support; these cases protect the intended truth table on edits.
    """
    tokens = re.findall(r'"[^"\\]*(?:\\.[^"\\]*)*"|[()]|[=<>]|[\w./:-]+', macros[name])
    position = 0

    def atom():
        nonlocal position
        token = tokens[position]
        position += 1
        # Parser punctuation, never an authentication token.
        if token == "(":  # nosec B105
            value = expression()
            if tokens[position] != ")":
                raise AssertionError("unbalanced reviewed predicate")
            position += 1
            return value
        if token in macros:
            return reviewed_macro_matches(macros, token, event)
        operator, raw = tokens[position : position + 2]
        position += 2
        expected = (
            json.loads(raw)
            if raw.startswith('"')
            else int(raw)
            if raw.isdigit()
            else {"true": True, "false": False}.get(raw, raw)
        )
        actual = event.get(token)
        if actual is None:
            return False
        comparisons = {"=": operators.eq, "<": operators.lt, ">": operators.gt}
        if operator in comparisons:
            return comparisons[operator](actual, expected)
        if operator == "startswith":
            return isinstance(actual, str) and actual.startswith(expected)
        raise AssertionError("unsupported reviewed predicate operator: " + operator)

    def conjunction():
        nonlocal position
        value = atom()
        while position < len(tokens) and tokens[position] == "and":
            position += 1
            right = atom()
            value = value and right
        return value

    def expression():
        nonlocal position
        value = conjunction()
        while position < len(tokens) and tokens[position] == "or":
            position += 1
            right = conjunction()
            value = value or right
        return value

    result = expression()
    if position != len(tokens):
        raise AssertionError("unparsed reviewed predicate tokens")
    return result


class FalcoRuntimeTest(unittest.TestCase):
    """These are security/coverage contracts, not proof of actual BPF attachment."""

    def test_only_requested_rules_can_emit_sanitized_events(self):
        """Verify only requested rules can emit sanitized events."""
        values = yaml.safe_load((ROOT / "falco/values.yaml").read_text())
        controls = values["falco"]["rules"]
        self.assertEqual({"disable": {"rule": "*"}}, controls[0])
        selected = {control["enable"]["rule"] for control in controls[1:]}
        overrides = [
            r
            for content in values["customRules"].values()
            for r in yaml.safe_load(content)
            if "rule" in r
        ]
        self.assertEqual(selected, {rule["rule"] for rule in overrides})
        self.assertEqual(6, len(selected))
        forbidden = ("proc.cmdline", "proc.args", "proc.env", "evt.args", "user.name")
        for rule in overrides:
            for field in forbidden:
                self.assertNotIn(field, rule["output"])
            self.assertIn("%container.id", rule["output"])
            self.assertIn("%k8s.pod.name", rule["output"])
            if "override" in rule:
                self.assertEqual("replace", rule["override"]["output"])
        self.assertFalse(values["falco"]["json_include_message_property"])
        self.assertEqual([], values["falco"]["append_output"])
        self.assertFalse(values["falcoctl"]["artifact"]["follow"]["enabled"])

    def test_redirect_diagnostics_have_an_explicit_safe_field_allowlist(self):
        """Retain numeric/socket context without argv, env or exception widening."""
        values = yaml.safe_load((ROOT / "falco/values.yaml").read_text())
        rules = yaml.safe_load(values["customRules"]["runtime-safe-output.yaml"])
        redirect = next(
            r
            for r in rules
            if r.get("rule", "") == "Redirect STDOUT/STDIN to Network Connection in Container"
        )
        diagnostic = {
            "proc.pid",
            "thread.tid",
            "evt.type",
            "evt.rawres",
            "fd.num",
            "fd.type",
            "fd.name",
            "container.image.tag",
            "fd.is_server",
            "fd.l4proto",
            "fd.cip",
            "fd.sport",
            "proc.ppid",
            "proc.vpid",
            "thread.vtid",
            "proc.duration",
            "evt.rawarg.oldfd",
        }
        existing = {
            "proc.name",
            "proc.exepath",
            "proc.pname",
            "container.id",
            "container.name",
            "container.image.repository",
            "k8s.ns.name",
            "k8s.pod.name",
            "user.uid",
        }
        self.assertEqual(
            existing | diagnostic, set(re.findall(r"%([a-zA-Z0-9_.]+)", redirect["output"]))
        )
        self.assertEqual(
            (
                'and container.id != "runtime" and not '
                "(argocd_reviewed_preexec_redirect or "
                "metallb_reviewed_preexec_stdin or longhorn_reviewed_preexec_stdin)"
            ),
            " ".join(redirect["condition"].split()),
        )
        self.assertEqual(
            {"rule", "output", "priority", "override", "condition", "exceptions"}, set(redirect)
        )
        self.assertEqual("WARNING", redirect["priority"])
        docs = list(yaml.safe_load_all((ROOT / "falco/sidekick.yaml").read_text()))
        config = yaml.safe_load(
            next(d for d in docs if d["kind"] == "ConfigMap")["data"]["config.yaml"]
        )
        for field in diagnostic:
            self.assertEqual("", config["alertmanager"]["extralabels"][field.replace(".", "_")])

    def test_repo_lifecycle_context_is_scoped_and_cannot_page(self):
        """Verify repo lifecycle context is scoped and cannot page."""
        values = yaml.safe_load((ROOT / "falco/values.yaml").read_text())
        rules = yaml.safe_load(values["customRules"]["runtime-safe-output.yaml"])
        diagnostic = next(
            r for r in rules if r.get("rule", "") == "Argo repo-server safe process lifecycle"
        )
        self.assertEqual("NOTICE", diagnostic["priority"])
        self.assertEqual(
            {
                "proc.name",
                "proc.exepath",
                "proc.pname",
                "proc.pid",
                "thread.tid",
                "proc.ppid",
                "proc.vpid",
                "thread.vtid",
                "proc.duration",
                "evt.type",
                "evt.rawres",
                "evt.rawarg.oldfd",
                "evt.rawarg.flags",
                "fd.num",
                "fd.type",
                "fd.name",
                "container.id",
                "container.image.repository",
                "container.image.tag",
                "k8s.ns.name",
                "k8s.pod.name",
                "user.uid",
            },
            set(re.findall(r"%([a-zA-Z0-9_.]+)", diagnostic["output"])),
        )
        self.assertEqual(
            "evt.type in (clone, clone3, fork, vfork, dup, dup2, dup3, execve, execveat, procexit) "
            "and k8s.ns.name = argocd and k8s.pod.name startswith argocd-repo-server- "
            "and container.image.repository = quay.io/argoproj/argocd",
            " ".join(diagnostic["condition"].split()),
        )
        self.assertNotIn("exceptions", diagnostic)
        self.assertEqual(3, sum(r.get("priority") == "WARNING" for r in rules))
        docs = list(yaml.safe_load_all((ROOT / "falco/sidekick.yaml").read_text()))
        config = yaml.safe_load(
            next(d for d in docs if d["kind"] == "ConfigMap")["data"]["config.yaml"]
        )
        self.assertEqual("warning", config["alertmanager"]["minimumpriority"])
        self.assertEqual("notice", config["loki"]["minimumpriority"])

    def test_go_preexec_exclusions_preserve_unreviewed_connections(self):
        """Verify go preexec exclusions preserve unreviewed connections."""
        values = yaml.safe_load((ROOT / "falco/values.yaml").read_text())
        rules = yaml.safe_load(values["customRules"]["runtime-safe-output.yaml"])
        macros = {r["macro"]: r["condition"] for r in rules if "macro" in r}
        self.assertEqual(
            {
                "reviewed_go_preexec_stdin_setup",
                "argocd_reviewed_preexec_redirect",
                "metallb_reviewed_preexec_stdin",
                "longhorn_reviewed_preexec_stdin",
            },
            set(macros),
        )
        common = {
            "evt.type": "dup3",
            "evt.rawres": 0,
            "fd.num": 0,
            "fd.type": "ipv4",
            "fd.l4proto": "tcp",
            "proc.exepath": "",
            "proc.duration": 90000,
        }
        argo = dict(
            common,
            **{
                "k8s.ns.name": "argocd",
                "k8s.pod.name": "argocd-repo-server-fixture",
                "container.image.repository": "quay.io/argoproj/argocd",
                "container.image.tag": "v3.6.3",
                "user.uid": 999,
                "proc.name": "argocd-repo-ser",
            },
        )
        frr = dict(
            common,
            **{
                "k8s.ns.name": "metallb-system",
                "k8s.pod.name": "metallb-frr-k8s-fixture",
                "container.image.repository": "quay.io/frrouting/frr",
                "container.image.tag": "10.6.2",
                "user.uid": 100,
                "proc.name": "frr-metrics",
                "evt.rawarg.oldfd": 11,
                "fd.is_server": False,
                "fd.sport": 9141,
            },
        )
        cases = [
            dict(
                argo,
                **{
                    "fd.is_server": role,
                    "fd.cip": client,
                    "fd.sip": server,
                    "fd.sport": port,
                },
            )
            for role, client, server, port in [
                (True, "10.42.1.220", "10.42.0.193", 8081),
                (True, "127.0.0.1", "127.0.0.1", 8081),
                (False, "10.42.0.193", "140.82.121.4", 443),
            ]
        ]
        cases.append(dict(argo, **{
            "evt.rawres": 1, "fd.num": 1,
            "fd.is_server": False, "fd.cip": "10.42.1.220",
            "fd.sip": "10.42.0.193", "fd.sport": 8081,
        }))
        cases += [
            dict(frr, **{"fd.cip": address, "fd.sip": address})
            for address in ("192.168.30.100", "192.168.30.209", "192.168.30.242")
        ]

        cases.append(
            dict(
                frr,
                **{
                    "evt.rawarg.oldfd": 10,
                    "fd.cip": "192.168.30.209",
                    "fd.sip": "192.168.30.209",
                },
            )
        )

        cases.append(dict(frr, **{"evt.rawarg.oldfd": 10, "fd.cip": "192.168.30.100", "fd.sip": "192.168.30.100"}))

        def excluded(event):
            return any(
                reviewed_macro_matches(macros, name, event)
                for name in ("argocd_reviewed_preexec_redirect", "metallb_reviewed_preexec_stdin")
            )

        for event in cases:
            self.assertTrue(excluded(event), event)
            mutations = {
                "k8s.ns.name": "other",
                "k8s.pod.name": "other-pod",
                "container.image.repository": "other/image",
                "container.image.tag": "next",
                "user.uid": 0,
                "proc.name": "sh",
                "proc.exepath": "/bin/sh",
                "evt.type": "dup2",
                "evt.rawres": 2,
                "fd.num": 2,
                "fd.type": "ipv6",
                "fd.l4proto": "udp",
                "fd.is_server": not event["fd.is_server"],
                "fd.cip": "203.0.113.9",
                "fd.sip": "203.0.113.10",
                "fd.sport": 4444,
            }
            if "evt.rawarg.oldfd" in event:
                mutations["evt.rawarg.oldfd"] = 99
            else:
                for oldfd in (16, 17, 18, 20, 42, 4096):
                    self.assertTrue(excluded(dict(event, **{"evt.rawarg.oldfd": oldfd})))
            for field, value in mutations.items():
                with self.subTest(scope=event["k8s.ns.name"], field=field):
                    self.assertFalse(excluded(dict(event, **{field: value})))
            for age in (0, 1000000, 1000001, None):
                self.assertFalse(excluded(dict(event, **{"proc.duration": age})))
            for field in event:
                incomplete = event.copy()
                incomplete.pop(field)
                self.assertFalse(excluded(incomplete), field)
        self.assertFalse(excluded(dict(cases[-1], **{"fd.cip": "192.168.30.209"})))
        for address in ("192.168.30.242",):
            self.assertFalse(excluded(dict(cases[-1], **{"fd.cip": address, "fd.sip": address})))
        self.assertFalse(excluded(dict(cases[2], **{"fd.sip": "140.82.121.5"})))
        self.assertFalse(excluded(dict(cases[2], **{"proc.exepath": "/usr/bin/git"})))

    def test_frr_context_keeps_reviewed_events_in_loki_only(self):
        """Verify frr context keeps reviewed events in loki only."""
        values = yaml.safe_load((ROOT / "falco/values.yaml").read_text())
        rules = yaml.safe_load(values["customRules"]["runtime-safe-output.yaml"])
        rule = next(r for r in rules if r.get("rule") == "FRR metrics safe process lifecycle")
        self.assertEqual("NOTICE", rule["priority"])
        self.assertEqual(
            "evt.type in (clone, clone3, fork, vfork, dup, dup2, dup3, execve, execveat, procexit) "
            "and k8s.ns.name = metallb-system and k8s.pod.name startswith metallb-frr-k8s- "
            "and container.image.repository = quay.io/frrouting/frr "
            "and (proc.name = frr-metrics or proc.name = vtysh)",
            " ".join(rule["condition"].split()),
        )
        self.assertNotIn("reviewed_go_preexec_stdin_setup", rule["condition"])
        self.assertIn("%evt.rawarg.oldfd", rule["output"])
        self.assertIn("%proc.exepath", rule["output"])

    def test_longhorn_preexec_exception_preserves_unreviewed_redirects(self):
        values = yaml.safe_load((ROOT / "falco/values.yaml").read_text())
        rules = yaml.safe_load(values["customRules"]["runtime-safe-output.yaml"])
        macros = {r["macro"]: r["condition"] for r in rules if "macro" in r}
        # Network-labelled recurrence captured on 2026-11-30: this exact child
        # subsequently exec'd umount and checked kubelet-detect-safe-umount.
        event = {
            "evt.type": "dup3", "evt.rawres": 0, "evt.rawarg.oldfd": 33,
            "fd.num": 0, "fd.type": "ipv4", "fd.l4proto": "tcp",
            "fd.is_server": True, "fd.cip": "10.42.1.14",
            "fd.sip": "10.42.1.240", "fd.sport": 8501,
            "k8s.ns.name": "longhorn-system",
            "k8s.pod.name": "instance-manager-8e7770903fa89374fe9364ff07c7111b",
            "container.name": "instance-manager",
            "container.image.repository": "docker.io/longhornio/longhorn-instance-manager",
            "container.image.tag": "v1.13.0", "user.uid": 0,
            "proc.name": "longhorn-instan", "proc.pname": "longhorn-instan",
            "proc.exepath": "/usr/local/bin/longhorn-instance-manager",
            "proc.duration": 75421,
        }
        def excluded(candidate):
            return any(reviewed_macro_matches(macros, name, candidate) for name in (
                "argocd_reviewed_preexec_redirect", "metallb_reviewed_preexec_stdin",
                "longhorn_reviewed_preexec_stdin"))
        self.assertTrue(excluded(event))
        for field, original in event.items():
            changed = (not original if isinstance(original, bool) else
                       original + 1 if isinstance(original, int) else "other")
            if field == "proc.duration":
                changed = 1000000
            with self.subTest(field=field):
                self.assertFalse(excluded(dict(event, **{field: changed})))
                incomplete = event.copy()
                incomplete.pop(field)
                self.assertFalse(excluded(incomplete))
        for field, candidates in {
            "fd.num": [1, 2], "evt.type": ["dup", "dup2"],
            "evt.rawarg.oldfd": [61, 144],
            "proc.exepath": ["/bin/sh", "/usr/bin/umount", ""],
            "proc.duration": [0, 1000000, 1000001],
        }.items():
            for value in candidates:
                self.assertFalse(excluded(dict(event, **{field: value})))

    def test_longhorn_context_preserves_alert_and_limits_sensitive_output(self):
        """Verify longhorn context preserves alert and limits sensitive output."""
        values = yaml.safe_load((ROOT / "falco/values.yaml").read_text())
        rules = yaml.safe_load(values["customRules"]["runtime-longhorn-fd-context.yaml"])
        (rule,) = rules
        self.assertEqual("NOTICE", rule["priority"])
        self.assertNotIn("exceptions", rule)
        self.assertNotIn("override", rule)
        for guard in (
            "k8s.ns.name = longhorn-system",
            "k8s.pod.name = instance-manager-8e7770903fa89374fe9364ff07c7111b",
            "container.image.repository = docker.io/longhornio/longhorn-instance-manager",
            "container.image.tag = v1.13.0",
            "user.uid = 0",
            "proc.pname = longhorn-instan and proc.duration < 1000000000",
        ):
            self.assertIn(guard, rule["condition"])
        for field in (
            "proc.exepath",
            "proc.pid",
            "proc.ppid",
            "container.id",
            "evt.rawarg.oldfd",
            "evt.rawarg.newfd",
            "evt.rawarg.fd1",
            "evt.rawarg.fd2",
            "fd.ino",
        ):
            self.assertIn("%" + field, rule["output"])
        for field in ("proc.cmdline", "proc.args", "proc.env", "evt.args", "evt.buffer"):
            self.assertNotIn(field, rule["output"])
        self.assertIn("execve", rule["condition"])
        self.assertIn("close", rule["condition"])
        self.assertIn("evt.rawres >= 0 or evt.type in (procexit, connect)", rule["condition"])
        self.assertIn("evt.arg.cmd in (F_DUPFD, F_DUPFD_CLOEXEC)", rule["condition"])

    def test_backup_ssh_exception_is_limited_to_reviewed_inbound_socket(self):
        """Verify backup ssh exception is limited to reviewed inbound socket."""
        values = yaml.safe_load((ROOT / "falco/values.yaml").read_text())
        rules = yaml.safe_load(values["customRules"]["runtime-safe-output.yaml"])
        redirect = next(r for r in rules if r.get("rule", "").startswith("Redirect STDOUT"))
        self.assertEqual("append", redirect["override"]["exceptions"])
        self.assertEqual(1, len(redirect["exceptions"]))
        exception = redirect["exceptions"][0]
        self.assertEqual(
            ["=", "startswith"] + ["="] * (len(exception["fields"]) - 2), exception["comps"]
        )
        self.assertEqual(4, len(exception["values"]))
        processes = set()
        descriptors = set()
        for row in exception["values"]:
            self.assertEqual(len(exception["fields"]), len(row))
            scope = dict(zip(exception["fields"], row))
            descriptors.add(scope.pop("fd.num"))
            processes.add(
                (scope.pop("proc.name"), scope.pop("proc.exepath"), scope.pop("proc.pname"))
            )
            self.assertEqual(
                {
                    "k8s.ns.name": "backup-rsync",
                    "k8s.pod.name": "backup-rsync-",
                    "container.image.repository": "harbor.andreybondarenko.com/quay/panubo/sshd",
                    "container.image.tag": "1.10.0",
                    "user.uid": 0,
                    "evt.type": "dup2",
                    "fd.type": "ipv4",
                    "fd.l4proto": "tcp",
                    "fd.is_server": "true",
                    "fd.cip": "192.168.30.79",
                    "fd.sport": 22,
                },
                scope,
            )
        self.assertEqual({0, 1}, descriptors)
        self.assertEqual(
            {
                ("sshd", "/usr/sbin/sshd", "sshd"),
                ("sshd-session", "/usr/lib/ssh/sshd-session", "sshd-session"),
            },
            processes,
        )
        for rule in rules:
            if rule is not redirect:
                self.assertNotIn("exceptions", rule)

    def test_no_kubernetes_credentials_or_host_mounts_in_forwarder(self):
        """Verify no kubernetes credentials or host mounts in forwarder."""
        for account in yaml.safe_load_all((ROOT / "falco/service-accounts.yaml").read_text()):
            self.assertFalse(account["automountServiceAccountToken"])
        docs = list(yaml.safe_load_all((ROOT / "falco/sidekick.yaml").read_text()))
        spec = next(d for d in docs if d["kind"] == "Deployment")["spec"]["template"]["spec"]
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertTrue(spec["securityContext"]["runAsNonRoot"])
        self.assertFalse(any("hostPath" in v for v in spec["volumes"]))
        config = yaml.safe_load(
            next(d for d in docs if d["kind"] == "ConfigMap")["data"]["config.yaml"]
        )
        self.assertEqual("/api/v2/alerts", config["alertmanager"]["endpoint"])
        self.assertEqual("warning", config["alertmanager"]["extralabels"]["priority"])
        self.assertEqual("falco", config["alertmanager"]["extralabels"]["job"])

    def test_delivery_policy_is_actually_in_argocd_inventory(self):
        """Verify delivery policy is actually in argocd inventory."""
        app = yaml.safe_load(
            (ROOT / "argocd/application-monitoring-network-policy.yaml").read_text()
        )
        self.assertIn(
            "network-policy-monitoring-falco.yaml", app["spec"]["source"]["directory"]["include"]
        )
        policies = list(
            yaml.safe_load_all((ROOT / "metrics/network-policy-monitoring-falco.yaml").read_text())
        )
        receiver = next(
            p for p in policies if p["metadata"]["name"] == "alertmanager-allow-falcosidekick"
        )
        source = receiver["spec"]["ingress"][0]["from"][0]
        self.assertEqual(
            "kube-system", source["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]
        )
        self.assertEqual({"app": "falcosidekick"}, source["podSelector"]["matchLabels"])
        self.assertEqual(
            [{"port": 9093, "protocol": "TCP"}], receiver["spec"]["ingress"][0]["ports"]
        )


@unittest.skipUnless(
    os.environ.get("FALCOSIDEKICK_BINARY"),
    "set FALCOSIDEKICK_BINARY for the native forwarding test",
)
class FalcosidekickGroupingTest(unittest.TestCase):
    """Exercise the deployed version against loopback sinks, never real receivers."""

    def test_time_does_not_split_alerts_but_different_executables_do(self):
        """Verify time does not split alerts but different executables do."""
        # One live fixture validates event ordering, delivery and redaction together.
        # pylint: disable=too-many-locals,too-many-statements,too-many-branches
        received = []

        class Sink(http.server.BaseHTTPRequestHandler):
            """Exercise Sink behavior."""

            def do_POST(self):  # noqa: N802  # pylint: disable=invalid-name
                # BaseHTTPRequestHandler requires this exact dispatch name.
                """Record synthetic output delivered to this loopback sink."""
                received.append(
                    (self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                )
                self.send_response(200 if self.path == "/api/v2/alerts" else 204)
                self.end_headers()

            def log_message(self, *args):
                pass

        sink = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Sink)
        self.addCleanup(sink.server_close)
        self.addCleanup(sink.shutdown)
        threading.Thread(target=sink.serve_forever, daemon=True).start()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        docs = list(yaml.safe_load_all((ROOT / "falco/sidekick.yaml").read_text()))
        config = yaml.safe_load(
            next(d for d in docs if d["kind"] == "ConfigMap")["data"]["config.yaml"]
        )
        config.update(listenaddress="127.0.0.1", listenport=port)
        for output in ["alertmanager", "loki"]:
            config[output]["hostport"] = f"http://127.0.0.1:{sink.server_port}"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text(yaml.safe_dump(config))
            with (Path(directory) / "sidekick.log").open("w+") as log:
                with subprocess.Popen(  # nosec B603
                    # Absolute operator-selected binary; fixed argv and no shell.
                    [fixture_binary("FALCOSIDEKICK_BINARY"), "-c", str(path)],
                    stdout=log,
                    stderr=log,
                ) as process:
                    try:
                        wait_for_ready(process, log, f"http://127.0.0.1:{port}/ping", timeout=10)
                        for index, executable in enumerate(
                            # Synthetic event text; this path is never created or executed.
                            ["/bin/sh", "/bin/sh", "/tmp/new-probe"] * 2  # nosec B108
                        ):
                            timestamp = datetime.datetime.now(
                                datetime.timezone.utc
                            ) + datetime.timedelta(seconds=index)
                            payload = {
                                "rule": (
                                    "Terminal shell in container"
                                    if index < 3
                                    else "Redirect STDOUT/STDIN to Network Connection in Container"
                                ),
                                "priority": "Warning",
                                "source": "syscall",
                                "time": timestamp.isoformat(),
                                "hostname": "fixture-node",
                                "output": "fixture-event-" + str(index),
                                "tags": ["container"],
                                "output_fields": {
                                    "evt.time": int(timestamp.timestamp() * 1e9),
                                    "proc.exepath": executable,
                                    "proc.name": executable.rsplit("/", 1)[-1],
                                    "proc.pname": "fixture-parent",
                                    "container.id": "fixture-container",
                                    "k8s.ns.name": "fixture",
                                    "k8s.pod.name": "fixture-pod",
                                    "user.uid": 65534,
                                },
                            }
                            if index >= 3:
                                number = index - 3
                                payload["output_fields"].update(
                                    {
                                        "proc.pid": 1000 + number,
                                        "thread.tid": 2000 + number,
                                        "proc.ppid": 900 + number,
                                        "proc.vpid": 100 + number,
                                        "thread.vtid": 200 + number,
                                        "proc.duration": 10000 + number,
                                        "evt.rawarg.oldfd": 16 + number,
                                        "evt.type": "dup3",
                                        "evt.rawres": number,
                                        "fd.num": 30 + number,
                                        "fd.type": "ipv4",
                                        "fd.name": f"127.0.0.1:{40000 + number}->127.0.0.1:9000",
                                    }
                                )
                                payload["output"] += (
                                    " | pid="
                                    f"{1000 + number}"
                                    " tid="
                                    f"{2000 + number}"
                                    " syscall=dup3 result="
                                    f"{number}"
                                    " fd="
                                    f"{30 + number}"
                                    " fd_type=ipv4 connection=127.0.0.1:"
                                    f"{40000 + number}"
                                    "->127.0.0.1:9000 ppid="
                                    f"{900 + number}"
                                    " oldfd="
                                    f"{16 + number}"
                                )
                            request = urllib.request.Request(
                                f"http://127.0.0.1:{port}/",
                                data=json.dumps(payload).encode(),
                                headers={"Content-Type": "application/json"},
                            )
                            # Fixture URL is constructed only from 127.0.0.1 and an owned local
                            # port.
                            with urllib.request.urlopen(  # nosec B310
                                request, timeout=5
                            ) as response:
                                self.assertEqual(200, response.status)
                        context = json.loads(json.dumps(payload))
                        context.update(
                            rule="Argo repo-server safe process lifecycle",
                            priority="Notice",
                            output="fixture-lifecycle | pid=1002 oldfd=18 executable=/usr/bin/git",
                        )
                        request = urllib.request.Request(
                            f"http://127.0.0.1:{port}/",
                            data=json.dumps(context).encode(),
                            headers={"Content-Type": "application/json"},
                        )
                        # Fixture URL is constructed only from 127.0.0.1 and an owned local port.
                        with urllib.request.urlopen(  # nosec B310
                            request, timeout=5
                        ) as response:
                            self.assertEqual(200, response.status)
                        for _ in range(100):
                            alerts = [
                                a for url, body in received if url == "/api/v2/alerts" for a in body
                            ]
                            records = [
                                entry
                                for url, body in received
                                if url == "/loki/api/v1/push"
                                for stream in body["streams"]
                                for entry in stream["values"]
                            ]
                            if len(alerts) == 6 and len(records) == 7:
                                break
                            time.sleep(0.1)
                        self.assertEqual(6, len(alerts))
                        self.assertEqual(
                            7, len(records), "Warning and Notice context must reach Loki"
                        )
                        self.assertFalse(
                            any(a["labels"].get("rule") == context["rule"] for a in alerts)
                        )
                        self.assertEqual(
                            1,
                            sum(json.loads(line)["rule"] == context["rule"] for _, line in records),
                        )
                        by_event = {
                            a["annotations"]["description"].split(" | ")[0]: a for a in alerts
                        }
                        self.assertEqual(
                            by_event["fixture-event-0"]["labels"],
                            by_event["fixture-event-1"]["labels"],
                        )
                        self.assertNotEqual(
                            by_event["fixture-event-0"]["labels"],
                            by_event["fixture-event-2"]["labels"],
                        )
                        self.assertEqual("", by_event["fixture-event-0"]["labels"]["evt_time"])
                        self.assertIn("evt.time", json.dumps(records))
                        self.assertEqual(
                            by_event["fixture-event-3"]["labels"],
                            by_event["fixture-event-4"]["labels"],
                        )
                        self.assertNotEqual(
                            by_event["fixture-event-3"]["labels"],
                            by_event["fixture-event-5"]["labels"],
                        )
                        self.assertIn(
                            "pid=1000 tid=2000 syscall=dup3",
                            by_event["fixture-event-3"]["annotations"]["description"],
                        )
                        self.assertIn(
                            "connection=127.0.0.1:40000->127.0.0.1:9000",
                            by_event["fixture-event-3"]["annotations"]["description"],
                        )
                        self.assertIn(
                            "ppid=900 oldfd=16",
                            by_event["fixture-event-3"]["annotations"]["description"],
                        )
                        events = [
                            json.loads(line)
                            for _, line in records
                            if json.loads(line)["rule"]
                            == "Redirect STDOUT/STDIN to Network Connection in Container"
                        ]
                        self.assertEqual(
                            {1000, 1001, 1002}, {e["output_fields"]["proc.pid"] for e in events}
                        )
                        self.assertEqual(
                            {2000, 2001, 2002}, {e["output_fields"]["thread.tid"] for e in events}
                        )
                        self.assertEqual(
                            {16, 17, 18}, {e["output_fields"]["evt.rawarg.oldfd"] for e in events}
                        )
                        self.assertEqual(
                            {900, 901, 902}, {e["output_fields"]["proc.ppid"] for e in events}
                        )
                        self.assertEqual(3, len({e["output_fields"]["fd.name"] for e in events}))
                        self.assertTrue(
                            all(e["output_fields"]["evt.type"] == "dup3" for e in events)
                        )
                    finally:
                        process.terminate()
                        process.wait(timeout=10)
