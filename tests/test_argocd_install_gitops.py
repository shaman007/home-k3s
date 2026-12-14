"""Check that Argo CD installation resources remain managed through GitOps."""

import json
from pathlib import Path
import re
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
KUSTOMIZATION = ROOT / "argocd-install" / "kustomization.yaml"
APPLICATION = ROOT / "argocd" / "application-argocd-install.yaml"
RENOVATE = ROOT / "renovate.json"


class ArgoCdInstallGitopsTest(unittest.TestCase):
    """Require pinned Argo CD installation sources and their GitOps integration."""
    def test_upstream_install_is_version_pinned(self):
        """Verify upstream install is version pinned."""
        manifest = yaml.safe_load(KUSTOMIZATION.read_text(encoding="utf-8"))

        self.assertEqual(manifest["namespace"], "argocd")
        prefix = "https://raw.githubusercontent.com/argoproj/argo-cd/"
        bundles = [url for url in manifest["resources"] if url.startswith(prefix)]
        self.assertEqual(len(bundles), 1)
        self.assertRegex(bundles[0], re.escape(prefix) + r"v\d+\.\d+\.\d+/manifests/install\.yaml$")

    def test_renovate_tracks_install_bundle(self):
        """Check that Renovate extracts exactly the release tag from the installation."""
        config = json.loads(RENOVATE.read_text(encoding="utf-8"))
        managers = [
            manager for manager in config["customManagers"]
            if manager.get("depNameTemplate") == "argoproj/argo-cd"
        ]
        self.assertEqual(len(managers), 1)
        manager = managers[0]
        self.assertEqual(manager["datasourceTemplate"], "github-releases")
        self.assertTrue(any(
            re.search(pattern[1:-1], KUSTOMIZATION.relative_to(ROOT).as_posix())
            for pattern in manager["managerFilePatterns"]
        ))
        pattern = manager["matchStrings"][0].replace("(?<currentValue>", "(?P<currentValue>")
        source = KUSTOMIZATION.read_text(encoding="utf-8")
        tags = re.findall(pattern, source)
        self.assertEqual(len(tags), 1)
        self.assertIn(f"/{tags[0]}/manifests/install.yaml", source)

    def test_install_is_managed_by_argocd(self):
        """Verify install is managed by Argo CD."""
        application = yaml.safe_load(APPLICATION.read_text(encoding="utf-8"))

        self.assertEqual(application["spec"]["source"]["path"], "argocd-install")
        self.assertEqual(application["spec"]["project"], "platform")
        self.assertTrue(application["spec"]["syncPolicy"]["automated"]["prune"])
        self.assertTrue(application["spec"]["syncPolicy"]["automated"]["selfHeal"])
        self.assertIn(
            "ServerSideApply=true",
            application["spec"]["syncPolicy"]["syncOptions"],
        )

    def test_renovate_requires_review_for_non_patch_upgrades(self):
        """Verify Renovate requires review for non patch upgrades."""
        config = json.loads(RENOVATE.read_text(encoding="utf-8"))
        rules = [
            rule
            for rule in config["packageRules"]
            if "argocd-install/kustomization.yaml" in rule.get("matchFileNames", [])
        ]

        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]["matchManagers"], ["custom.regex"])
        self.assertEqual(rules[0]["matchUpdateTypes"], ["minor", "major"])
        self.assertFalse(rules[0]["automerge"])

    def test_renovate_scans_mastodon_helm_values(self):
        """Verify Renovate scans Mastodon Helm values."""
        config = json.loads(RENOVATE.read_text(encoding="utf-8"))

        self.assertIn(
            "/^mastodon\\/mastodon-values\\.ya?ml$/",
            config["helm-values"]["managerFilePatterns"],
        )
        mastodon_custom_managers = [
            manager
            for manager in config["customManagers"]
            if "/^mastodon\\/mastodon-values\\.ya?ml$/" in manager["managerFilePatterns"]
        ]
        self.assertEqual(len(mastodon_custom_managers), 1)
        self.assertEqual(mastodon_custom_managers[0]["datasourceTemplate"], "docker")

    def test_renovate_ignores_deprecated_manifests(self):
        """Verify Renovate ignores deprecated manifests."""
        config = json.loads(RENOVATE.read_text(encoding="utf-8"))

        self.assertIn("DEPRECATED/**", config["ignorePaths"])


if __name__ == "__main__":
    unittest.main()
