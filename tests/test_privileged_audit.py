"""Evaluate reviewed audit markers with the real Kubernetes CEL engine in Kyverno."""

import copy
import json
from pathlib import Path
import shutil

# local Kyverno CLI, no cluster access
import subprocess  # nosec B404
import tempfile
import unittest

import yaml
from tools.monitoring.generate_privileged_audit_exceptions import (
    CATALOG,
    OUTPUT,
    documents,
    render_alloy,
    START,
    END,
    ROOT,
)

KYVERNO = shutil.which("kyverno", path=f"{Path.home()}/.local/bin:/usr/local/bin:/usr/bin:/bin")

ENTRIES = json.loads(CATALOG.read_text())["entries"]


def cel_dynamic(value):
    """Keep heterogeneous fixture maps dynamic, like API admission oldObject."""
    if isinstance(value, dict):
        return (
            "{"
            + ",".join(json.dumps(k) + ":dyn(" + cel_dynamic(v) + ")" for k, v in value.items())
            + "}"
        )
    if isinstance(value, list):
        return "[" + ",".join("dyn(" + cel_dynamic(v) + ")" for v in value) + "]"
    return json.dumps(value)


def pod(entry, case="positive"):
    """Build a synthetic controller-owned Pod from a reviewed entry."""
    labels = {entry.get("appLabel", "app"): entry["app"]}
    owner = dict(entry["owner"], controller=True)
    prefix = entry["podPrefix"]
    if entry.get("jobNamePattern"):
        owner.update(name="podman-builder-29933429", uid="fixture-job-uid")
        labels["batch.kubernetes.io/job-name"] = owner["name"]
        labels["batch.kubernetes.io/controller-uid"] = owner["uid"]
        prefix = owner["name"] + "-"
    if entry.get("revisionHash"):
        labels["controller-revision-hash"] = entry["revisionHash"]
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": prefix + case,
            "namespace": entry["namespace"],
            "labels": labels,
            "ownerReferences": [owner],
        },
        "spec": copy.deepcopy(entry["spec"]),
    }


class PrivilegedAuditGenerationTests(unittest.TestCase):
    """Exercise PrivilegedAuditGeneration behavior."""

    def test_generated_policy_matches_reviewed_catalog(self):
        """Verify generated policy matches reviewed catalog."""
        self.assertEqual(documents(ENTRIES), list(yaml.safe_load_all(OUTPUT.read_text())))
        text = (ROOT / "kubernetes-audit/config-map-audit-alloy.yaml").read_text()
        self.assertEqual(
            render_alloy(ENTRIES), text[text.index(START) : text.index(END) + len(END)]
        )
        policy, binding = documents(ENTRIES)
        self.assertEqual("Ignore", policy["spec"]["failurePolicy"])
        self.assertEqual([{"expression": "true"}], policy["spec"]["validations"])
        self.assertEqual(["Audit"], binding["spec"]["validationActions"])
        self.assertEqual(8, len(ENTRIES))
        for entry in ENTRIES:
            self.assertNotIn("*", entry["createActor"])
            if entry.get("jobNamePattern"):
                self.assertEqual("Job", entry["owner"]["kind"])
                self.assertEqual("image-builder", entry["namespace"])
            else:
                self.assertTrue(entry["owner"]["uid"])
            if entry["owner"]["kind"] == "DaemonSet":
                self.assertTrue(entry["revisionHash"])


@unittest.skipUnless(KYVERNO, "install Kyverno CLI for native CEL tests")
class PrivilegedAuditCELTests(unittest.TestCase):
    """Exercise PrivilegedAuditCEL behavior."""

    def evaluate(self, resources, actor, expected, update_old=None, unnamed=False):
        """Evaluate the shipped observation marker using offline CEL assertions."""
        policy, binding = documents(ENTRIES)
        if unnamed:
            # Preserve fixture names for Kyverno reports while evaluating the
            # admission object before Kubernetes assigns its generated name.
            for variable in policy["spec"]["variables"][:-1]:
                variable["expression"] = variable["expression"].replace(
                    'object.metadata.?name.orValue("")', '""'
                )
        # Production remains Audit/true. The local test exposes the very same marker
        # expression as a Deny assertion to get explicit pass/fail/error outcomes.
        policy["spec"]["failurePolicy"] = "Fail"
        policy["spec"]["validations"] = [{"expression": 'variables.reviewed != ""'}]
        binding["spec"]["validationActions"] = ["Deny"]
        if update_old is not None:
            variable = policy["spec"]["variables"][-1]
            expression = variable["expression"].replace("request.operation", '"UPDATE"')
            variable["expression"] = (
                "[dyn(" + cel_dynamic(update_old) + ")].map(oldObject, " + expression + ")[0]"
            )
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "policy.yaml").write_text(yaml.safe_dump_all([policy, binding]))
            (tmp / "pods.yaml").write_text(yaml.safe_dump_all(resources))
            (tmp / "user.yaml").write_text(yaml.safe_dump({"userInfo": {"username": actor}}))
            result = subprocess.run(  # nosec B603
                # Trusted installed Kyverno, local YAML inputs, fixed offline apply argv.
                [
                    KYVERNO,
                    "apply",
                    str(tmp / "policy.yaml"),
                    "--resource",
                    str(tmp / "pods.yaml"),
                    "--userinfo",
                    str(tmp / "user.yaml"),
                    "--policy-report",
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertIn(result.returncode, [0, 1], result.stdout + result.stderr)
            output = result.stdout
            self.assertIn("apiVersion:", output, (output + result.stderr)[-6000:])
            report = yaml.safe_load(output[output.index("apiVersion:") :])
            self.assertEqual(0, report["summary"]["error"], (output + result.stderr)[-6000:])
            actual = {r["resources"][0]["name"]: r["result"] for r in report.get("results", [])}
            self.assertEqual(expected, actual, (output + result.stderr)[-6000:])

    def test_creation_shapes_and_security_boundaries(self):
        """Verify creation shapes and security boundaries."""
        # One live fixture validates event ordering, delivery and redaction together.
        # pylint: disable=too-many-branches
        for entry in ENTRIES:
            with self.subTest(profile=entry["id"]):
                resources = [pod(entry)]
                expected = {resources[0]["metadata"]["name"]: "pass"}
                for mutation in [
                    "owner",
                    "service-account",
                    "namespace",
                    "label",
                    "image",
                    "extra-container",
                    "privileged-init",
                    "ephemeral",
                    "host-pid",
                    "share-process",
                    "hostpath",
                    "security",
                    "mount",
                    "revision",
                    "pod-name",
                    "fake-token-mount",
                    "missing-label",
                    "missing-revision",
                ]:
                    if mutation in ["revision", "missing-revision"] and not entry.get(
                        "revisionHash"
                    ):
                        continue
                    p = pod(entry, mutation)
                    s = p["spec"]
                    if mutation == "owner":
                        p["metadata"]["ownerReferences"][0]["uid"] = "other"
                    elif mutation == "service-account":
                        s["serviceAccountName"] = "other"
                    elif mutation == "namespace":
                        p["metadata"]["namespace"] = "other"
                    elif mutation == "label":
                        p["metadata"]["labels"][entry.get("appLabel", "app")] = "other"
                    elif mutation == "missing-label":
                        p["metadata"].pop("labels")
                    elif mutation == "missing-revision":
                        p["metadata"]["labels"].pop("controller-revision-hash")
                    elif mutation == "revision":
                        p["metadata"]["labels"]["controller-revision-hash"] = "other"
                    elif mutation == "image":
                        s["containers"][0]["image"] = "docker.io/other/other:1"
                    elif mutation == "extra-container":
                        s["containers"].append(
                            {
                                "name": "shell",
                                "image": "busybox",
                                "securityContext": {"privileged": True},
                            }
                        )
                    elif mutation == "privileged-init":
                        s.setdefault("initContainers", []).append(
                            {
                                "name": "shell",
                                "image": "busybox",
                                "securityContext": {"privileged": True},
                            }
                        )
                    elif mutation == "ephemeral":
                        s["ephemeralContainers"] = [
                            {
                                "name": "debug",
                                "image": "busybox",
                                "securityContext": {"privileged": True},
                            }
                        ]
                    elif mutation == "host-pid":
                        s["hostPID"] = not s.get("hostPID", False)
                    elif mutation == "share-process":
                        s["shareProcessNamespace"] = not s["shareProcessNamespace"]
                    elif mutation == "hostpath":
                        s.setdefault("volumes", []).append(
                            {"name": "host-root", "hostPath": {"path": "/"}}
                        )
                    elif mutation == "security":
                        s["containers"][0].setdefault("securityContext", {})["capabilities"] = {
                            "add": ["SYS_ADMIN"]
                        }
                    elif mutation == "pod-name":
                        p["metadata"]["name"] = "other-workload"
                        p["metadata"]["generateName"] = entry["podPrefix"]
                    elif mutation == "fake-token-mount":
                        s["containers"][0].setdefault("volumeMounts", []).append(
                            {
                                "name": "kube-api-access-fake",
                                "mountPath": "/host-root",
                                "readOnly": True,
                            }
                        )
                    elif mutation == "mount":
                        s["containers"][0].setdefault("volumeMounts", []).append(
                            {"name": "host-root", "mountPath": "/host-root"}
                        )
                    resources.append(p)
                    expected[p["metadata"]["name"]] = "fail"
                self.evaluate(resources, entry["createActor"], expected)
                p = pod(entry, "admin")
                self.evaluate([p], "admin", {p["metadata"]["name"]: "fail"})

    def test_cilium_init_and_pod_security(self):
        """Keep changed BPF privileges, images and AppArmor profiles visible."""
        entry = next(e for e in ENTRIES if e["id"] == "cilium")
        good = pod(entry, "generated")
        good["metadata"]["generateName"] = "cilium-"
        resources = [good]
        expected = {"cilium-generated": "pass"}
        for case in ["apparmor", "init-image", "init-security"]:
            changed = pod(entry, case)
            changed["metadata"]["generateName"] = "cilium-"
            spec = changed["spec"]
            bpf = next(c for c in spec["initContainers"] if c["name"] == "mount-bpf-fs")
            if case == "apparmor":
                spec["securityContext"]["appArmorProfile"]["type"] = "RuntimeDefault"
            elif case == "init-image":
                bpf["image"] = "other:1"
            else:
                bpf["securityContext"]["runAsUser"] = 0
            resources.append(changed)
            expected[changed["metadata"]["name"]] = "fail"
        self.evaluate(resources, entry["createActor"], expected, unnamed=True)

    def test_builder_job_identity_and_future_runs(self):
        """Verify builder job identity and future runs."""
        entry = next(e for e in ENTRIES if e["id"] == "podman-builder")
        resources = []
        expected = {}
        for case in ["next-run", "job-label", "uid-label", "owner-name", "manual-job"]:
            p = pod(entry, case)
            m = p["metadata"]
            owner = m["ownerReferences"][0]
            if case == "next-run":
                owner.update(name="podman-builder-29943509", uid="next-job-uid")
                m["labels"]["batch.kubernetes.io/job-name"] = owner["name"]
                m["labels"]["batch.kubernetes.io/controller-uid"] = owner["uid"]
                m["name"] = owner["name"] + "-" + case
            elif case == "job-label":
                m["labels"]["batch.kubernetes.io/job-name"] = "other-job"
            elif case == "uid-label":
                m["labels"]["batch.kubernetes.io/controller-uid"] = "other-uid"
            elif case == "owner-name":
                owner["name"] = "other-job"
            elif case == "manual-job":
                owner["name"] = "podman-builder-manual"
                m["labels"]["batch.kubernetes.io/job-name"] = owner["name"]
                m["name"] = owner["name"] + "-fixture"
            resources.append(p)
            expected[m["name"]] = "pass" if case == "next-run" else "fail"
        self.evaluate(resources, entry["createActor"], expected)
        good = pod(entry, "generated")
        good["metadata"]["generateName"] = good["metadata"]["ownerReferences"][0]["name"] + "-"
        bad = pod(entry, "wrong-generated")
        bad["metadata"]["generateName"] = entry["podPrefix"]
        self.evaluate(
            [good, bad],
            entry["createActor"],
            {good["metadata"]["name"]: "pass", bad["metadata"]["name"]: "fail"},
            unnamed=True,
        )

    def test_builder_images(self):
        """Check the deployed template and reject lookalikes and unreviewed lines."""
        entry = next(e for e in ENTRIES if e["id"] == "podman-builder")
        cron = yaml.safe_load((ROOT / "image-builder/cron-job-podman-builder.yaml").read_text())
        template = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        resources, expected = [], {}
        for case, image in {
            "current": None,
            "patch": "quay.io/podman/stable:v6.2.123",
            "minor": "quay.io/podman/stable:v6.3.0",
            "registry": "quayXio/podman/stable:v6.2.1",
            "suffix": "quay.io/podman/stable:v6.2.1-dev",
            "init": None,
        }.items():
            resource = pod(entry, case)
            resource["spec"] = copy.deepcopy(template)
            resource["spec"].setdefault("serviceAccountName", "default")
            if image:
                resource["spec"]["containers"][0]["image"] = image
            if case == "init":
                resource["spec"]["initContainers"][0]["image"] = "other:latest"
            resources.append(resource)
            expected[resource["metadata"]["name"]] = "pass" if case in ("current", "patch") else "fail"
        self.evaluate(resources, entry["createActor"], expected)

    def check_metadata_update(self, profile):
        """Verify metadata updates pass while specification changes remain visible."""
        entry = next(e for e in ENTRIES if e["id"] == profile)
        original = pod(entry)
        good = copy.deepcopy(original)
        good["metadata"]["name"] = (
            original["metadata"]["name"].removesuffix("positive") + "metadata"
        )
        good["metadata"]["labels"]["longhorn.io/test-metadata"] = "true"
        changed = copy.deepcopy(original)
        changed["metadata"]["name"] = (
            original["metadata"]["name"].removesuffix("positive") + "spec-change"
        )
        changed["spec"]["containers"][0]["resources"] = {"requests": {"memory": "64Mi"}}
        # Resource changes do not alter security-shape matching, but must still fail
        # the exact old/new Pod spec equality required for update suppression.
        self.evaluate(
            [good, changed],
            entry["metadataUpdateActor"],
            {good["metadata"]["name"]: "pass", changed["metadata"]["name"]: "fail"},
            update_old=original,
        )

    def test_longhorn_only_metadata_update_is_reviewed(self):
        """Verify longhorn only metadata update is reviewed."""
        self.check_metadata_update("longhorn-manager")

    def test_builder_only_metadata_update_is_reviewed(self):
        """Verify builder only metadata update is reviewed."""
        self.check_metadata_update("podman-builder")
