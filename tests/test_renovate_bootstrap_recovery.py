"""Keep a managed image's runtime and offline recovery identities synchronized."""

import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
LOCK = "docs/bootstrap-images/images.lock.json"
IMAGE = "docker.io/chrislusf/seaweedfs"


def regex_manager(description):
    """Read the actual manager configuration rather than a copied extraction regex."""
    config = json.loads((ROOT / "renovate.json").read_text())
    return next(m for m in config["customManagers"] if description in m.get("description", ""))


def expression(manager):
    """Translate only named capture spelling shared by Python and Renovate RE2."""
    return re.compile(re.sub(r"\(\?<([A-Za-z]+)>", r"(?P<\1>", manager["matchStrings"][0]))


class BootstrapRecoveryRenovateTests(unittest.TestCase):
    """Reject updates that leave an obsolete verification digest in the recovery lock."""

    def test_reference_and_verification_digest_are_replaced_atomically(self):
        """Exercise the real replacement template with a new version and a new digest."""
        manager = regex_manager("SeaweedFS bootstrap reference")
        source = (ROOT / LOCK).read_text()
        matches = list(expression(manager).finditer(source))
        self.assertEqual(1, len(matches))
        original = json.loads(source)
        row = next(i for i in original["images"] if i["reference"].startswith(IMAGE + ":"))
        self.assertEqual(row["digest"], matches[0]["currentDigest"])
        digest = "sha256:" + "a" * 64
        replacement = manager["autoReplaceStringTemplate"]
        for key, value in {"newValue": "4.99", "newDigest": digest}.items():
            replacement = replacement.replace("{{" + key + "}}", value)
        changed = json.loads(expression(manager).sub(lambda _match: replacement, source))
        updated = next(i for i in changed["images"] if i["reference"].startswith(IMAGE + ":"))
        self.assertEqual(IMAGE + ":4.99@" + digest, updated["reference"])
        self.assertEqual(digest, updated["digest"])
        self.assertEqual(row["consumers"], updated["consumers"])
        self.assertEqual(original["images"][1:], changed["images"][1:])

    def test_runtime_and_recovery_updates_share_one_group(self):
        """The custom lock manager must join the native Kubernetes image update."""
        config = json.loads((ROOT / "renovate.json").read_text())
        rule = next(
            r for r in config["packageRules"] if r.get("groupSlug") == "seaweedfs-image-recovery"
        )
        self.assertEqual([IMAGE], rule["matchDepNames"])
        self.assertEqual(
            {LOCK, "seaweedfs/deployment-seaweedfs-s3.yaml"}, set(rule["matchFileNames"])
        )
        self.assertTrue(rule["pinDigests"])
        self.assertNotIn("matchManagers", rule)

    def test_backup_generator_digest_remains_extractable(self):
        """Formatting source must not silently split a Renovate-managed image literal."""
        manager = regex_manager("backup retention generator")
        source = (ROOT / "tools/generate_backup_retention.py").read_text()
        matches = list(expression(manager).finditer(source))
        self.assertEqual(1, len(matches))
        self.assertRegex(matches[0]["currentDigest"], r"^sha256:[a-f0-9]{64}$")
        self.assertIn('"', manager["matchStrings"][0])
        self.assertIn("'", manager["matchStrings"][0])
