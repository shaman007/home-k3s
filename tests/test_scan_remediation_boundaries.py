"""Exercise security boundaries changed while remediating scanner findings."""

import contextlib
import base64
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.request

from tools.openbao import recovery
from tools.security.probe_commands import fixture_certificate_args, run_command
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

    def test_recovery_prefers_hybrid_and_keeps_legacy_reads(self):
        """Prefer the sibling copy and never retry a broken one with the old key."""
        with tempfile.TemporaryDirectory() as tmp, patch.object(CONSUMER, "command") as run:
            source = Path(tmp) / "fixture.age"
            source.write_bytes(b"age-encryption.org/v1\n-> X25519 fixture")
            run.return_value.stdout = b"{}"
            CONSUMER.decrypt(source)
            self.assertIn(str(CONSUMER.LEGACY), run.call_args.args[0])
            copy = source.parent / "hybrid" / source.name
            copy.parent.mkdir()
            copy.write_bytes(b"fixture")
            run.reset_mock()
            run.side_effect = recovery.RecoveryError("fixture")
            with self.assertRaises(recovery.RecoveryError):
                CONSUMER.decrypt(source)
            run.assert_called_once_with(["age", "-d", "-i", str(CONSUMER.IDENTITY), str(copy)])

    def test_recovery_rejects_classical_recipient_and_mismatched_roundtrip(self):
        """Only verified hybrid archives should reach disk."""
        with tempfile.TemporaryDirectory() as tmp, patch.object(CONSUMER, "command") as run:
            path = Path(tmp) / "fixture.age"
            recipient = Path(tmp) / "recipient"
            with patch.object(CONSUMER, "RECIPIENT", recipient):
                recipient.write_text("age1classic")
                with self.assertRaises(recovery.RecoveryError):
                    CONSUMER.encrypt_bytes(path, b"example")
                run.assert_not_called()
                recipient.write_text("age1pq1fixture")
                run.return_value.stdout = b"mismatch"
                with self.assertRaises(recovery.RecoveryError):
                    CONSUMER.encrypt_bytes(path, b"example")
                self.assertFalse(path.exists())

    def test_ca_exception_accepts_only_public_certificates(self):
        """A private key or mixed PEM bundle must fail before any certificate persistence."""
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            run_command(
                fixture_certificate_args(
                    directory, "/CN=fixture.invalid", "subjectAltName=IP:127.0.0.1"
                ),
                check=True,
                capture_output=True,
            )
            certificate = (directory / "tls.crt").read_bytes()
            key = (directory / "tls.key").read_bytes()
            self.assertEqual(
                certificate, CONSUMER.public_ca_certificate(base64.b64encode(certificate))
            )
            for material in (key, certificate + key, b"not a certificate"):
                with self.subTest(kind=material[:20]), self.assertRaises(recovery.RecoveryError):
                    CONSUMER.public_ca_certificate(base64.b64encode(material))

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
