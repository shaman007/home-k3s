"""Recovery material must survive failures without overwriting existing keys."""

import importlib.util
import json
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "mail_storage_key",
    Path(__file__).resolve().parents[1] / "tools/mail/prepare_storage_key.py",
)
KEY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(KEY)


class MailStorageKeyTests(unittest.TestCase):
    """Verify exclusive recovery exports and compare-and-set initialization."""

    def test_cli_selects_only_known_storage_paths(self):
        """Map application names to fixed KV paths before starting recovery."""
        for name in ("mail", "nextcloud"):
            with (
                self.subTest(application=name),
                patch("sys.argv", ["key", "--application", name, "--export", "/not-used"]),
                patch.object(KEY, "prepare") as prepare,
            ):
                KEY.main()
                prepare.assert_called_once_with("/not-used", False, f"kv/{name}-storage")
        with (
            patch("sys.argv", ["key", "--application", "kv/other", "--export", "/not-used"]),
            patch("sys.stderr"),
            patch.object(KEY, "prepare") as prepare,
            self.assertRaises(SystemExit) as error,
        ):
            KEY.main()
        self.assertEqual(error.exception.code, 2)
        prepare.assert_not_called()

    def test_unknown_storage_path_is_rejected_before_export(self):
        """Refuse an unrelated KV path before reading or exporting a key."""
        with patch.object(KEY, "vault") as vault, patch.object(KEY, "export_new") as export:
            with self.assertRaises(ValueError):
                KEY.prepare("/not-used", create=True, kv_path="kv/other")
            vault.assert_not_called()
            export.assert_not_called()

    def test_nextcloud_initialization_is_scoped_to_its_own_kv_path(self):
        """Initialize Nextcloud storage without accessing the mail key."""
        data = {"passphrase": "a" * 128}
        with (
            patch.object(KEY, "read_key", side_effect=[None, data]) as read,
            patch.object(KEY.secrets, "token_hex", return_value=data["passphrase"]),
            patch.object(KEY, "export_new"),
            patch.object(KEY, "vault", return_value=SimpleNamespace(returncode=0)) as vault,
        ):
            KEY.prepare("/not-used", create=True, kv_path=KEY.KV_PATHS["nextcloud"])
            self.assertIn("kv/nextcloud-storage", vault.call_args.args)
            self.assertNotIn("kv/mail-storage", vault.call_args.args)
            self.assertEqual(read.call_args.args, ("kv/nextcloud-storage",))

    def test_existing_export_and_symlink_are_never_overwritten(self):
        """Refuse existing files and symlinks without modifying their targets."""
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "existing"
            target.write_text("keep")
            link = Path(directory) / "link"
            link.symlink_to(target)
            for path in (target, link):
                with self.assertRaises(FileExistsError):
                    KEY.export_new(path, {"passphrase": "a" * 128})
            self.assertEqual(target.read_text(), "keep")

    def test_export_is_private_and_exact(self):
        """Write only the requested data with owner-only permissions."""
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "new"
            data = {"passphrase": "a" * 128}
            KEY.export_new(target, data)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
            self.assertEqual(json.loads(target.read_text()), data)

    def test_no_kv_write_when_export_fails(self):
        """Abort key creation if the recovery copy cannot be written."""
        with (
            patch.object(KEY, "read_key", return_value=None),
            patch.object(KEY, "export_new", side_effect=OSError),
            patch.object(KEY, "vault") as vault,
        ):
            with self.assertRaises(OSError):
                KEY.prepare("/not-used", create=True)
            vault.assert_not_called()

    def test_existing_key_is_exported_without_rotation(self):
        """Preserve existing key material even when creation is allowed."""
        data = {"passphrase": "a" * 128}
        with (
            patch.object(KEY, "read_key", return_value=data),
            patch.object(KEY, "export_new") as export,
            patch.object(KEY, "vault") as vault,
        ):
            KEY.prepare("/not-used", create=True)
            export.assert_called_once_with("/not-used", data)
            vault.assert_not_called()

    def test_creation_uses_compare_and_set_and_checks_readback(self):
        """Require atomic creation followed by a matching read-back."""
        data = {"passphrase": "a" * 128}
        with (
            patch.object(KEY, "read_key", side_effect=[None, data]),
            patch.object(KEY.secrets, "token_hex", return_value=data["passphrase"]),
            patch.object(KEY, "export_new"),
            patch.object(KEY, "vault", return_value=SimpleNamespace(returncode=0)) as vault,
        ):
            KEY.prepare("/not-used", create=True)
            args = vault.call_args
            self.assertIn("-cas=0", args.args)
            self.assertEqual(json.loads(args.kwargs["payload"]), data)
            self.assertNotIn(data["passphrase"], args.args)


if __name__ == "__main__":
    unittest.main()
