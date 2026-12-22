"""Verify SeaweedFS container security contexts and required writable paths."""

import json
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "seaweedfs/deployment-seaweedfs-s3.yaml"


class SeaweedFSContainerSecurityTest(unittest.TestCase):
    """Require restricted containers and scoped writable storage paths."""

    @classmethod
    def setUpClass(cls):
        deployment = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
        cls.pod_spec = deployment["spec"]["template"]["spec"]
        cls.containers = {
            container["name"]: container for container in cls.pod_spec["containers"]
        }

    def test_main_containers_are_non_root_with_read_only_root_filesystems(self):
        """Verify main containers are non root with read only root filesystems."""
        self.assertFalse(self.pod_spec["automountServiceAccountToken"])
        self.assertEqual(1000, self.pod_spec["securityContext"]["fsGroup"])
        self.assertEqual(
            "RuntimeDefault",
            self.pod_spec["securityContext"]["seccompProfile"]["type"],
        )

        for name in ("master", "volume", "filer", "s3"):
            security = self.containers[name]["securityContext"]
            self.assertEqual(1000, security["runAsUser"], name)
            self.assertEqual(1000, security["runAsGroup"], name)
            self.assertTrue(security["runAsNonRoot"], name)
            self.assertTrue(security["readOnlyRootFilesystem"], name)
            self.assertFalse(security["allowPrivilegeEscalation"], name)
            self.assertEqual(["ALL"], security["capabilities"]["drop"], name)

    def test_backup_storage_can_start_without_harbor_images(self):
        """Recovery of Harbor must not require Harbor to fetch any SeaweedFS image."""
        containers = self.pod_spec["initContainers"] + self.pod_spec["containers"]
        for container in containers:
            repository = (
                "docker.io/library/busybox"
                if container["name"] in {"prepare-data-and-tmp", "migrate-metadata"}
                else "docker.io/chrislusf/seaweedfs"
            )
            with self.subTest(container=container["name"]):
                self.assertRegex(
                    container["image"],
                    "^"
                    + repository.replace(".", r"\.")
                    + r":[^@\s]+@sha256:[0-9a-f]{64}$",
                )
        self.assertEqual(
            1, len({container["image"] for container in self.containers.values()})
        )

    def test_permission_init_audit_exceptions_follow_the_reviewed_repository(self):
        """Catch a registry move before expensive CEL shards reject the real workload."""
        catalog = json.loads((ROOT / "kyverno/exception-catalog.json").read_text())
        entry = next(
            item
            for item in catalog["entries"]
            if item["namespace"] == "seaweedfs" and item["name"] == "seaweedfs-s3"
        )
        init = self.pod_spec["initContainers"][0]
        expected_repository = init["image"].split("@")[0].rsplit(":", 1)[0]
        for policy in ("require-run-as-nonroot", "require-drop-all-capabilities"):
            approved = entry["policies"][policy]["initContainers"][init["name"]]
            self.assertEqual(
                approved["image"].split("@")[0].rsplit(":", 1)[0],
                expected_repository,
                policy,
            )
        self.assertEqual(
            entry["requiredGuards"]["initContainers"][init["name"]]["capabilities"],
            init["securityContext"]["capabilities"],
        )

    def test_storage_layout(self):
        """Keep volume payloads on HDD and all active indexes on NVMe."""
        spec = yaml.safe_load(MANIFEST.read_text())["spec"]
        self.assertEqual((1, "Recreate"), (spec["replicas"], spec["strategy"]["type"]))
        volumes = {v["name"]: v.get("hostPath") for v in self.pod_spec["volumes"]}
        self.assertEqual(
            {"path": "/var/mnt/storage-new/pool/data/k8s/seaweedfs", "type": "Directory"},
            volumes["data"],
        )
        self.assertEqual("/var/lib/seaweedfs", volumes["nvme"]["path"])
        self.assertEqual({"path": "/var/lib/seaweedfs/live"}, volumes["metadata"])
        self.assertEqual({"path": "/var/lib/seaweedfs/live/idx"}, volumes["indexes"])
        init = self.pod_spec["initContainers"][-1]
        self.assertIn({"name": "nvme", "mountPath": "/nvme"}, init["volumeMounts"])
        self.assertEqual("migrate-metadata", init["name"])
        self.assertTrue(init["securityContext"]["runAsNonRoot"])
        self.assertIn("-dir.idx=/idx", self.containers["volume"]["args"])
        self.assertIn("-dir=/data", self.containers["volume"]["args"])
        for name, expected in {
            "master": {"/data": ("metadata", None)},
            "filer": {"/data": ("metadata", None)},
            "volume": {"/data": ("data", None), "/idx": ("indexes", None)},
            "s3": {},
        }.items():
            mounts = {
                m["mountPath"]: (m["name"], m.get("subPath"))
                for m in self.containers[name]["volumeMounts"]
                if volumes[m["name"]]
            }
            self.assertEqual(expected, mounts, name)


if __name__ == "__main__":
    unittest.main()
