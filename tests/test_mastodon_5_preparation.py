"""Validate the inactive upgrade boundary and the reused signed builder."""

import importlib.util
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "mastodon_5", ROOT / "tools/bootstrap/prepare_mastodon_5.py"
)
UPGRADE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(UPGRADE)


class Mastodon5PreparationTests(unittest.TestCase):
    def test_build_is_pinned_signed_and_only_builds_mastodon(self):
        job = UPGRADE.build_job("a" * 40)
        pod = job["spec"]["template"]["spec"]
        self.assertIn("--ref=" + "a" * 40, pod["initContainers"][0]["args"])
        build = pod["containers"][0]
        self.assertIn("exec ./build.sh mastodon", build["args"][0])
        env = {e["name"]: e.get("value") for e in build["env"]}
        self.assertEqual(env["SIGN"], "1")
        self.assertEqual(env["PLATFORMS"], "linux/amd64")
        self.assertEqual(env["PULL"], "0")
        self.assertEqual(env["TAG"], "v5.0.0-" + "a" * 12)
        self.assertFalse(pod["automountServiceAccountToken"])
        with self.assertRaises(ValueError):
            UPGRADE.build_job("main")

    def test_candidate_aligns_all_consumers_and_preserves_integrations(self):
        image = (
            "harbor.andreybondarenko.com/library/mastodon:v5.0.0-"
            + "a" * 12
            + "@sha256:"
            + "b" * 64
        )
        before = {p: p.read_bytes() for p in (ROOT / "mastodon").rglob("*.yaml")}
        docs = UPGRADE.candidate(image)
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        owners = []
        for doc in docs.values():
            if doc["kind"] != "Deployment":
                continue
            pod = doc["spec"]["template"]["spec"]
            for c in pod["containers"] + pod["initContainers"]:
                self.assertEqual(
                    c["image"],
                    UPGRADE.STREAMING if c["name"] == "mastodon-streaming" else image,
                )
                for e in c.get("env", []):
                    if e["name"] == "MASTODON_ALLOW_PENDING_MIGRATIONS":
                        self.assertEqual(e["value"], "true")
                        owners.append((doc["metadata"]["name"], c["name"]))
        self.assertEqual(owners, [("mastodon-web", "migrate-schema")])
        env = yaml.safe_load(
            (ROOT / "mastodon/native/config-map-mastodon-env.yaml").read_text()
        )
        self.assertEqual(docs["native/config-map-mastodon-env.yaml"], env)
        cron = docs["cron-job-spam-list-sync.yaml"]
        self.assertEqual(
            cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0][
                "image"
            ],
            image,
        )

    def test_unpinned_or_wrong_version_image_is_rejected(self):
        for image in [
            "mastodon:latest",
            "mastodon:v5.0.0",
            "example.invalid@sha256:" + "b" * 64,
        ]:
            with self.assertRaises(ValueError):
                UPGRADE.candidate(image)


if __name__ == "__main__":
    unittest.main()
