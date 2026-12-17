"""Exercise full recovery export without using real credentials or secret data."""

import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "export_recovery", Path(__file__).resolve().parents[1] / "tools/openbao/export_recovery.py"
)
EXPORT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(EXPORT)


class OpenBaoExportTests(unittest.TestCase):
    """Check OpenBao snapshot integrity and recovery file handling."""
    def test_snapshot_and_plaintext_roundtrip_is_private_and_never_overwrites(self):
        """Verify private snapshot and plaintext exports and refuse overwrites."""
        snapshot = b"synthetic snapshot"
        data = {"kv": {"synthetic": "fixture"},
                "raft_snapshot_base64": base64.b64encode(snapshot).decode(),
                "raft_snapshot_sha256": hashlib.sha256(snapshot).hexdigest()}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "backup.json"
            EXPORT.save(path, data)
            self.assertEqual(json.loads(path.read_text()), data)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            with self.assertRaises(FileExistsError):
                EXPORT.save(path, data)

    def test_cli_flags_precede_api_path(self):
        """Place CLI options before the logical API path."""
        with patch.object(EXPORT, "command", return_value=b"{}") as command:
            EXPORT.document("read", "kv/data/fixture", "version=2")
            command.assert_called_once_with("read", "-format=json", "kv/data/fixture", "version=2")

    def test_snapshot_failure_aborts_collection(self):
        """Stop collection if the Raft snapshot fails."""
        with patch.object(EXPORT, "document", return_value={}), \
             patch.object(EXPORT, "command", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                EXPORT.collect()

    def test_all_kv_mounts_are_exported(self):
        """Include every KV mount in the recovery archive."""
        mounts = {"one/": {"type": "kv", "options": {"version": "2"}},
                  "two/": {"type": "kv", "options": {}},
                  "pki/": {"type": "pki"}}
        with patch.object(EXPORT, "document", return_value=mounts), \
             patch.object(EXPORT, "kv_export", return_value={}) as kv, \
             patch.object(EXPORT, "command", return_value=b"\x1f\x8bsynthetic"):
            data = EXPORT.collect()
            self.assertEqual(set(data["kv"]), {"one/", "two/"})
            self.assertEqual(kv.call_count, 2)


if __name__ == "__main__":
    unittest.main()
