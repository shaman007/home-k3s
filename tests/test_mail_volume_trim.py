"""Fail closed before an online encrypted-volume change can target other data."""

import copy
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "mail_volume_trim", Path(__file__).resolve().parents[1] / "tools/mail/enable_volume_trim.py"
)
TRIM = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TRIM)


class MailVolumeTrimTests(unittest.TestCase):
    """Check claim ownership and backup identity before enabling discards."""

    def setUp(self):
        self.pvc = {
            "metadata": {"namespace": "mail", "name": "mail-encrypted"},
            "spec": {"volumeName": "synthetic-volume"},
        }
        self.volume = {
            "metadata": {"name": "synthetic-volume"},
            "spec": {"encrypted": True},
            "status": {
                "state": "attached",
                "robustness": "healthy",
                "lastBackup": "backup-fixture",
            },
        }
        self.backup = {
            "metadata": {
                "name": "backup-fixture",
                "labels": {"backup-volume": "synthetic-volume"},
            },
            "status": {"state": "Completed"},
        }

    def test_refuses_unrelated_or_inconsistent_volume(self):
        """Reject unrelated claims and inconsistent volume identities."""
        for field, value in (("namespace", "other"), ("name", "mail-lh")):
            pvc = copy.deepcopy(self.pvc)
            pvc["metadata"][field] = value
            with self.assertRaises(ValueError):
                TRIM.validate(pvc, self.volume, self.backup)
        volume = copy.deepcopy(self.volume)
        volume["metadata"]["name"] = "different-volume"
        with self.assertRaises(ValueError):
            TRIM.validate(self.pvc, volume, self.backup)

    def test_nextcloud_profile_cannot_change_mail_or_an_unrelated_namespace(self):
        """Keep Nextcloud and mail claims in separate authorization scopes."""
        pvc = copy.deepcopy(self.pvc)
        pvc["metadata"] = {"name": "nextcloud-encrypted", "namespace": "nextcloud"}
        TRIM.validate(pvc, self.volume, self.backup, "nextcloud")
        with self.assertRaises(ValueError):
            TRIM.validate(pvc, self.volume, self.backup, "mail")
        with self.assertRaises(ValueError):
            TRIM.validate(self.pvc, self.volume, self.backup, "nextcloud")

    def test_refuses_unhealthy_unencrypted_or_unbacked_data(self):
        """Require healthy encrypted volumes with matching completed backups."""
        for section, field, value in (
            ("spec", "encrypted", False),
            ("status", "state", "detached"),
            ("status", "robustness", "degraded"),
        ):
            volume = copy.deepcopy(self.volume)
            volume[section][field] = value
            with self.assertRaises(ValueError):
                TRIM.validate(self.pvc, volume, self.backup)
        for state in ("InProgress", "Error"):
            backup = copy.deepcopy(self.backup)
            backup["status"]["state"] = state
            with self.assertRaises(ValueError):
                TRIM.validate(self.pvc, self.volume, backup)
        backup = copy.deepcopy(self.backup)
        backup["metadata"]["labels"]["backup-volume"] = "unrelated"
        with self.assertRaises(ValueError):
            TRIM.validate(self.pvc, self.volume, backup)

    def test_refresh_uses_matching_namespaces_and_bounded_secret_stdin(self):
        """Send the key through bounded stdin in the host mount and IPC namespaces."""
        with patch.object(TRIM, "run", return_value=b"") as run:
            TRIM.crypto(
                "fixture-pod", "refresh", "fixture-volume", "--key-file", "-", key=b"fixture"
            )
            args = run.call_args.args
            self.assertIn("--mount=/host/proc/1/ns/mnt", args)
            self.assertIn("--ipc=/host/proc/1/ns/ipc", args)
            self.assertIn("-i", args)
            self.assertIn("--keyfile-size", args)
            self.assertIn("7", args)
            self.assertNotIn(b"fixture", args)
            self.assertEqual(run.call_args.kwargs, {"payload": b"fixture"})

    def test_cli_selects_only_known_trim_profiles(self):
        """Use the same approved profile for validation and key retrieval."""
        for name in ("mail", "nextcloud"):
            with (
                self.subTest(application=name),
                patch("sys.argv", ["trim", "--enable", "--application", name]),
                patch.object(TRIM, "validated_targets", return_value=[]) as targets,
                patch.object(TRIM, "passphrase") as fetch,
            ):
                TRIM.main()
                targets.assert_called_once_with(name)
                fetch.assert_called_once_with(TRIM.PROFILES[name], "kubernetes")
        with (
            patch("sys.argv", ["trim", "--application", "other"]),
            patch("sys.stderr"),
            patch.object(TRIM, "validated_targets") as targets,
            self.assertRaises(SystemExit) as error,
        ):
            TRIM.main()
        self.assertEqual(error.exception.code, 2)
        targets.assert_not_called()

    def test_unknown_clients_and_paths_never_start_a_process(self):
        """Refuse unexpected commands and KV paths before calling the CLI."""
        with patch.object(TRIM.subprocess, "run") as command:
            with self.assertRaises(ValueError):
                TRIM.trusted_client("other")
            with self.assertRaises(ValueError):
                TRIM.passphrase({"kv_path": "kv/other"}, "openbao")
            command.assert_not_called()

    def test_openbao_source_uses_only_selected_kv_path(self):
        """Read only the selected storage key from OpenBao."""
        payload = b'{"data":{"data":{"passphrase":"' + b"a" * 128 + b'"}}}'
        with (
            patch.object(TRIM, "get", side_effect=AssertionError("No Kubernetes Secret read")),
            patch.object(TRIM, "trusted_client", return_value="/usr/bin/vault"),
            patch.object(
                TRIM.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=0, stdout=payload),
            ) as command,
        ):
            key = TRIM.passphrase(TRIM.PROFILES["nextcloud"], "openbao")
            self.assertEqual(key, b"a" * 128)
            self.assertIn("kv/nextcloud-storage", command.call_args.args[0])
            self.assertNotIn("kv/mail-storage", command.call_args.args[0])
            self.assertNotIn(key, command.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
