"""Check mount safeguards without opening any real devices."""
import runpy
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

MODULE = Path(__file__).resolve().parents[1] / "hdd-storage" / "mount.py"


class StorageTest(unittest.TestCase):
    def setUp(self):
        self.service = runpy.run_path(str(MODULE))["mount"].__globals__

    def test_refuse_foreign_or_incomplete_pool(self):
        fs = self.service["FS"]
        for uuid, count in (("foreign", 1), (fs, 2)):
            with self.subTest(uuid=uuid, count=count):
                host = Mock(return_value=f"fsid {uuid}\nnum_devices {count}\n")
                with patch.dict(self.service, host=host), self.assertRaises(RuntimeError):
                    self.service["verified_fs"](Path("/dev/dm-1"))

    def test_never_cover_host_files(self):
        pool = Mock()
        pool.is_symlink.return_value = False
        pool.iterdir.return_value = iter(["data"])
        run = Mock()
        with patch.dict(self.service, POOL=pool, mounted=lambda _: False, run=run):
            with self.assertRaisesRegex(RuntimeError, "target not empty"):
                self.service["mount"](Path("/dev/dm-1"))
        run.assert_not_called()

    def test_wrong_luks_uuid_never_requests_key(self):
        key = Mock()
        with patch.dict(self.service, partition=lambda: "/dev/test1",
                        crypt=lambda *_: "foreign", key=key):
            with self.assertRaisesRegex(RuntimeError, "unexpected LUKS UUID"):
                self.service["mapper"]()
        key.assert_not_called()
