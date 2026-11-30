"""Exercise security boundaries changed while remediating scanner findings."""

import contextlib
import importlib.util
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import urllib.request

from tools.openbao import recovery
from tools.ops import monitoring_api
from tests.runtime_binary import fixture_binary, wait_for_ready

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "recovery_consumer", ROOT / "tools/openbao/consumer.py"
)
CONSUMER = importlib.util.module_from_spec(SPEC)
with patch.dict(sys.modules, {"recovery": recovery}):
    SPEC.loader.exec_module(CONSUMER)


class ScanRemediationBoundaryTests(unittest.TestCase):
    """Keep credential diagnostics private and process/HTTP targets explicit."""

    def test_recovery_errors_never_print_secret_derived_exception_text(self):
        """A future recovery exception must not become an accidental logging channel."""
        output = io.StringIO()
        with (
            patch.object(sys, "argv", ["consumer", "snapshot"]),
            patch.object(CONSUMER.os, "umask"),
            patch.object(
                CONSUMER, "snapshot", side_effect=recovery.RecoveryError("fixture-private-value")
            ),
            contextlib.redirect_stderr(output),
            self.assertRaises(SystemExit) as raised,
        ):
            CONSUMER.main()
        self.assertEqual(1, raised.exception.code)
        self.assertNotIn("fixture-private-value", output.getvalue())
        self.assertIn("details withheld", output.getvalue())

    def test_recovery_rejects_non_https_before_opening_a_connection(self):
        """Unsupported schemes and URL credentials cannot reach the transport."""
        for url in (
            "http://example.invalid/",
            "file:///fixture",
            "https://user:pass@example.invalid/",
        ):
            with (
                self.subTest(url=url),
                patch.object(CONSUMER.urllib.request, "build_opener") as opener,
            ):
                with self.assertRaises(recovery.RecoveryError):
                    CONSUMER.https_open(urllib.request.Request(url), timeout=1)
                opener.assert_not_called()
        self.assertIsNone(CONSUMER.NoRedirect().redirect_request(None))

    def test_recovery_executables_ignore_the_ambient_path(self):
        """Only the recovery allowlist can resolve in trusted installation directories."""
        with self.assertRaises(recovery.RecoveryError):
            CONSUMER.trusted_executable("./untrusted-fixture")
        with patch.object(CONSUMER.shutil, "which", return_value="/usr/bin/age") as lookup:
            self.assertEqual("/usr/bin/age", CONSUMER.trusted_executable("age"))
        self.assertIn("/usr/bin", lookup.call_args.kwargs["path"].split(":"))
        self.assertNotIn(".", lookup.call_args.kwargs["path"].split(":"))

    def test_cli_resolution_does_not_trust_home_environment(self):
        """A hostile HOME cannot redirect privileged consumers to alternate executables."""
        with (
            patch.dict("os.environ", {"HOME": "/untrusted-home"}),
            patch.object(CONSUMER.shutil, "which", return_value="/usr/bin/age") as lookup,
        ):
            CONSUMER.trusted_executable("age")
        self.assertNotIn("/untrusted-home", lookup.call_args.kwargs["path"])

    def test_recovery_rejects_unreviewed_pods_before_secret_access(self):
        """Malformed names cannot reach Kubernetes or create a port-forward process."""
        with patch.object(CONSUMER, "kube") as kube:
            with self.assertRaises(recovery.RecoveryError):
                with CONSUMER.pod_connection("unreviewed-pod"):
                    self.fail("Unreviewed pod was accepted")
        kube.assert_not_called()

    def test_monitoring_cli_ignores_ambient_path_and_has_a_deadline(self):
        """Route validation and trusted command resolution both precede execution."""
        with (
            patch.object(monitoring_api.shutil, "which", return_value="/usr/bin/kubectl"),
            patch.object(monitoring_api.subprocess, "run") as run,
        ):
            run.return_value.stdout = "{}"
            monitoring_api.kube_get(
                "/api/v1/namespaces/monitoring/pods?labelSelector=app%3Dalertmanager"
            )
        self.assertEqual("/usr/bin/kubectl", run.call_args.args[0][0])
        self.assertEqual(15, run.call_args.kwargs["timeout"])

    def test_fixture_helpers_reject_relative_binaries_and_non_loopback_urls(self):
        """Misconfigured optional integration fixtures fail before executing or connecting."""
        with patch.dict("os.environ", {"FIXTURE_BINARY": "relative-program"}):
            with self.assertRaises(ValueError):
                fixture_binary("FIXTURE_BINARY")
        with self.assertRaises(ValueError):
            wait_for_ready(None, None, "https://example.invalid/", timeout=1)
