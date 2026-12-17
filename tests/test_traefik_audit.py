"""Evaluate exact Traefik binding and role audit facts with native CEL offline."""

import copy
import json
from pathlib import Path
import subprocess  # nosec B404
import tempfile
import unittest
import yaml
from tests.test_privileged_audit import KYVERNO, cel_dynamic

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(KYVERNO, "install Kyverno CLI for native CEL tests")
class TraefikAuditCELTests(unittest.TestCase):
    """Check Traefik role and binding audit annotations with native CEL."""

    def evaluate(self, resource, policy_name, key, expected, old=None):
        """Evaluate the shipped audit annotation against the expected CEL result."""
        docs = list(
            yaml.safe_load_all(
                (ROOT / "kubernetes-audit/admission-audit-annotations.yaml").read_text()
            )
        )
        policy = next(
            d
            for d in docs
            if d["kind"] == "ValidatingAdmissionPolicy" and d["metadata"]["name"] == policy_name
        )
        binding = next(
            d
            for d in docs
            if d["kind"] == "ValidatingAdmissionPolicyBinding"
            and d["metadata"]["name"] == policy_name
        )
        expression = next(
            a["valueExpression"] for a in policy["spec"]["auditAnnotations"] if a["key"] == key
        )
        expression = "[dyn(" + cel_dynamic(old) + ")].map(oldObject, " + expression + ")[0]"
        policy["spec"]["auditAnnotations"] = []
        policy["spec"]["failurePolicy"] = "Fail"
        policy["spec"]["validations"] = [
            {"expression": "(" + expression + ") == " + json.dumps(expected)}
        ]
        binding["spec"]["validationActions"] = ["Deny"]
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            (tmp / "policy.yaml").write_text(yaml.safe_dump_all([policy, binding]))
            (tmp / "resource.yaml").write_text(yaml.safe_dump(resource))
            result = subprocess.run(  # nosec B603
                [
                    KYVERNO,
                    "apply",
                    str(tmp / "policy.yaml"),
                    "--resource",
                    str(tmp / "resource.yaml"),
                    "--policy-report",
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            report = yaml.safe_load(result.stdout[result.stdout.index("apiVersion:") :])
            self.assertEqual(1, report["summary"]["pass"], result.stdout)
            self.assertEqual(0, report["summary"]["error"], result.stdout)

    def test_exact_subjects_and_role_reference(self):
        """Limit the exception to the exact service account and role."""
        for name in ["traefik", "traefik-private"]:
            base = {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "RoleBinding",
                "metadata": {"name": name, "namespace": "traefik"},
                "roleRef": {
                    "apiGroup": "rbac.authorization.k8s.io",
                    "kind": "Role",
                    "name": name,
                },
                "subjects": [{"kind": "ServiceAccount", "name": name, "namespace": "traefik"}],
            }
            cases = [("expected", base)]
            for field, value in [
                ("kind", "User"),
                ("name", "other"),
                ("namespace", "other"),
                ("apiGroup", "rbac.authorization.k8s.io"),
            ]:
                obj = copy.deepcopy(base)
                obj["subjects"][0][field] = value
                cases.append(("", obj))
            for field, value in [
                ("kind", "ClusterRole"),
                ("name", "admin"),
                ("apiGroup", "other"),
            ]:
                obj = copy.deepcopy(base)
                obj["roleRef"][field] = value
                cases.append(("", obj))
            for subjects in [[], base["subjects"] * 2]:
                obj = copy.deepcopy(base)
                obj["subjects"] = subjects
                cases.append(("", obj))
            for field in ["namespace", "name"]:
                obj = copy.deepcopy(base)
                obj["metadata"][field] = "other"
                cases.append(("", obj))
            obj = copy.deepcopy(base)
            del obj["subjects"]
            cases.append(("", obj))
            for expected, obj in cases:
                with self.subTest(name=name, obj=obj):
                    self.evaluate(obj, "homelab-audit-bindings", "reviewed-traefik", expected)
            self.evaluate(base, "homelab-audit-bindings", "reviewed-traefik", "", old=base)

    def test_all_role_rule_changes_remain_visible(self):
        """Keep every change to role permissions visible in the audit stream."""
        for name in ["traefik", "traefik-private"]:
            base = {
                "apiVersion": "rbac.authorization.k8s.io/v1",
                "kind": "Role",
                "metadata": {"name": name, "namespace": "traefik"},
                "rules": [{"apiGroups": [""], "resources": ["pods"], "verbs": ["get"]}],
            }
            self.evaluate(base, "homelab-audit-roles", "reviewed-traefik-role-change", "")
            self.evaluate(
                base, "homelab-audit-roles", "reviewed-traefik-role-change", "", old=base
            )
            for rules in [
                [],
                [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"]}],
                base["rules"]
                + [{"apiGroups": [""], "resources": ["pods/exec"], "verbs": ["create"]}],
                [{"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]}],
            ]:
                obj = copy.deepcopy(base)
                obj["rules"] = rules
                for old in [None, base]:
                    self.evaluate(
                        obj,
                        "homelab-audit-roles",
                        "reviewed-traefik-role-change",
                        "rules-changed-or-unreviewed",
                        old=old,
                    )
