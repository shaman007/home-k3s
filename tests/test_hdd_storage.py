"""Check mount safeguards without opening any real devices."""
import runpy
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

MODULE = Path(__file__).resolve().parents[1] / "hdd-storage" / "mount.py"


class StorageTest(unittest.TestCase):
    def setUp(self):
        self.service = runpy.run_path(str(MODULE))["mount"].__globals__

    def test_refuse_foreign_or_incomplete_pool(self):
        fs = self.service["FS"]
        for uuid, count in (("foreign", 2), (fs, 1), (fs, 3)):
            with self.subTest(uuid=uuid, count=count):
                host = Mock(return_value=f"fsid {uuid}\nnum_devices {count}\ndev_item.devid 1\n")
                with patch.dict(self.service, host=host), self.assertRaises(RuntimeError):
                    self.service["verified_fs"](self.service["MEMBERS"][0], Path("/dev/dm-1"))

    def test_expected_member_ids_and_scoped_scan(self):
        members = self.service["MEMBERS"]
        devices = [Path("/host/dev/dm-5"), Path("/host/dev/dm-8")]
        pool = Mock()
        pool.is_symlink.return_value = False
        pool.iterdir.return_value = iter([])
        supers = [f"fsid {self.service['FS']}\nnum_devices 2\ndev_item.devid {i}\n" for i in (1, 2)]
        host = Mock(side_effect=supers)
        run = Mock()
        with patch.dict(self.service, POOL=pool, mounted=Mock(side_effect=[False, True]),
                        host=host, run=run):
            self.service["mount"](devices)
        self.assertEqual(host.call_count, 2)
        run.assert_called_once()
        self.assertIn("device=/host/dev/dm-8", run.call_args.args[4])
        self.assertNotIn("degraded", run.call_args.args[4])
        self.assertEqual(run.call_args.args[5], "/host/dev/dm-5")
        with patch.dict(self.service, host=Mock(return_value=supers[0])):
            with self.assertRaisesRegex(RuntimeError, "wrong Btrfs device ID"):
                self.service["verified_fs"](members[1], devices[1])

    def test_never_cover_host_files(self):
        pool = Mock()
        pool.is_symlink.return_value = False
        pool.iterdir.return_value = iter(["data"])
        run = Mock()
        with patch.dict(self.service, POOL=pool, mounted=lambda _: False, run=run):
            with self.assertRaisesRegex(RuntimeError, "target not empty"):
                self.service["mount"]([Path("/dev/dm-1"), Path("/dev/dm-2")])
        run.assert_not_called()

    def test_wrong_luks_uuid_never_requests_key(self):
        key = Mock()
        with patch.dict(self.service, partition=lambda _: "/dev/test1",
                        crypt=lambda *_: "foreign", key=key):
            with self.assertRaisesRegex(RuntimeError, "unexpected LUKS UUID"):
                self.service["mapper"](self.service["MEMBERS"][1])
        key.assert_not_called()

class ConsumerMountTest(unittest.TestCase):
    def test_consumers_use_encrypted_data_directories(self):
        root = MODULE.parents[1]
        base = "/var/mnt/storage-new/pool/data/"
        for app, deploy, expected in (
            ("immich", "immich-server", {"library": "k8s/immich", "stash-data": "k8s/stash-data"}),
            ("seaweedfs", "seaweedfs-s3", {"data": "k8s/seaweedfs"}),
            ("backup-rsync", "backup-rsync", {"plex": "k8s/plex", "pictures": "Pictures",
                                              "stash-data": "k8s/stash-data", "immich": "k8s/immich"}),
            ("plex", "plex", {}),
        ):
            doc = yaml.safe_load((root / app / f"deployment-{deploy}.yaml").read_text())
            volumes = {v["name"]: v for v in doc["spec"]["template"]["spec"]["volumes"]}
            for name, suffix in expected.items():
                self.assertEqual(volumes[name]["hostPath"], {"type": "Directory", "path": base + suffix})
            if app == "plex":
                claim = volumes["plex-lib"]["persistentVolumeClaim"]["claimName"]
                self.assertEqual(claim, "plex-lib-btrfs")
                pvc = yaml.safe_load((root / app / f"persistent-volume-claim-{claim}.yaml").read_text())
                pv = yaml.safe_load((root / app / ("persistent-volume-" + pvc["spec"]["volumeName"] + ".yaml")).read_text())
                self.assertEqual(pv["spec"]["local"]["path"], base + "k8s/plex")
                self.assertEqual(pv["spec"]["claimRef"], {"name": claim, "namespace": app})
