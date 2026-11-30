"""Verify infrastructure guard identity checks, preflight rejection, and guarded backfill."""

import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
s = importlib.util.spec_from_file_location(
    "infra_backfill", ROOT / "tools/security/infra_guard_backfill.py"
)
b = importlib.util.module_from_spec(s)
s.loader.exec_module(b)
s = importlib.util.spec_from_file_location(
    "infra_generate", ROOT / "tools/security/generate_infra_guards.py"
)
g = importlib.util.module_from_spec(s)
s.loader.exec_module(g)


class InfrastructureGuardTests(unittest.TestCase):
    """Exercise exact workload scope, preflight failures, and guarded infrastructure backfill."""

    def setUp(self):
        """Create isolated fixtures for each test."""
        self.catalog = json.loads((ROOT / "infra-guards/catalog.json").read_text())
        self.entries = self.catalog["entries"]

    def healthy(self, e):
        """Build healthy workload state for the backfill preflight."""
        doc = copy.deepcopy(e["fixture"])
        doc["metadata"].update(generation=1, resourceVersion="fixture")
        if e["kind"] == "Deployment":
            n = doc["spec"].get("replicas", 1)
            doc["status"] = {
                "observedGeneration": 1,
                **{
                    k: n
                    for k in ["replicas", "updatedReplicas", "readyReplicas", "availableReplicas"]
                },
            }
        else:
            doc["status"] = {
                "observedGeneration": 1,
                **{
                    k: 3
                    for k in [
                        "desiredNumberScheduled",
                        "updatedNumberScheduled",
                        "numberReady",
                        "numberAvailable",
                    ]
                },
            }
        return doc

    def test_exact_reviewed_scope(self):
        """Verify exact reviewed scope."""
        self.assertEqual(
            {(e["namespace"], e["name"]) for e in self.entries},
            {
                ("gpu-operator", "gpu-operator"),
                ("metallb-system", "metallb-frr-k8s"),
                ("metallb-system", "metallb-frr-k8s-statuscleaner"),
                ("longhorn-system", "longhorn-driver-deployer"),
                ("gpu-operator", "gpu-feature-discovery"),
                ("gpu-operator", "nvidia-device-plugin-daemonset"),
            },
        )
        self.assertEqual(
            {t["name"] for e in self.entries for t in e["targets"]},
            {
                "gpu-operator",
                "longhorn-driver-deployer",
                "wait-longhorn-manager",
                "config-manager-init",
                "frr-k8s-statuscleaner",
                "controller",
                "frr",
                "reloader",
                "frr-metrics",
                "frr-status",
                "cp-frr-files",
                "cp-reloader",
                "cp-metrics",
                "cp-frr-status",
            },
        )
        self.assertEqual(sum(len(e["targets"]) for e in self.entries), 15)
        docs = g.generate(self.catalog)
        for role in [d for d in docs if d["kind"] == "Role"]:
            for rule in role["rules"]:
                if rule["apiGroups"] == ["longhorn.io"]:
                    self.assertEqual(role["metadata"]["namespace"], "longhorn-system")
                    self.assertEqual(rule["verbs"], ["list"])
                    self.assertEqual(rule["resources"], ["volumes", "nodes"])
                else:
                    self.assertEqual(rule["verbs"], ["get", "patch"])
                    self.assertEqual(rule["apiGroups"], ["apps"])
                    self.assertTrue(rule["resourceNames"])
                    self.assertNotIn("*", rule["resourceNames"])
        self.assertEqual(
            next(d for d in docs if d["kind"] == "MutatingAdmissionPolicy")["spec"][
                "failurePolicy"
            ],
            "Ignore",
        )

    def test_only_selected_contexts_change(self):
        """Verify only selected contexts change."""
        for e in self.entries:
            doc = self.healthy(e)
            b.reviewed(doc, e)
            after = b.expected_spec(doc, e)
            for section in ["containers", "initContainers"]:
                selected = {t["index"] for t in e["targets"] if t["section"] == section}
                for i, c in enumerate(after["template"]["spec"][section]):
                    if i not in selected:
                        self.assertEqual(c, doc["spec"]["template"]["spec"][section][i])
                    else:
                        target = next(
                            t for t in e["targets"] if t["section"] == section and t["index"] == i
                        )
                        for key, value in target["guards"].items():
                            self.assertEqual(c["securityContext"][key], value)
            # Native patch is idempotent even when unrelated context fields exist.
            doc["spec"] = after
            self.assertEqual(b.expected_spec(doc, e), after)

    def test_deployer_identity_has_no_persistent_volume_ownership_change(self):
        """Verify deployer identity has no persistent volume ownership change."""
        e = next(e for e in self.entries if e["name"] == "longhorn-driver-deployer")
        self.assertEqual(e["podGuards"]["fsGroup"], 1000)
        self.assertEqual(e["fixture"]["spec"]["template"]["spec"]["volumes"], [])
        self.assertTrue(
            all(
                not c["volumeMounts"]
                for section in ["containers", "initContainers"]
                for c in e["fixture"]["spec"]["template"]["spec"][section]
            )
        )
        self.assertTrue(all(t["guards"]["runAsUser"] == 1000 for t in e["targets"]))

    def test_incomplete_rollout_not_ready(self):
        """Verify incomplete rollout not ready."""
        for e in self.entries:
            doc = self.healthy(e)
            self.assertTrue(b.ready(doc))
            doc["status"]["observedGeneration"] = 0
            self.assertFalse(b.ready(doc))
            doc = self.healthy(e)
            doc["status"][
                "availableReplicas" if e["kind"] == "Deployment" else "numberAvailable"
            ] = 0
            self.assertFalse(b.ready(doc))

    def test_failed_admission_preview_never_writes(self):
        """Verify failed admission preview never writes."""
        e = self.entries[0]
        calls = []
        outer = self

        class Response:
            """Provide a context-managed synthetic response for isolated API-client tests."""

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self):
                """Encode the simulated API response as JSON bytes."""
                return json.dumps(outer.healthy(e)).encode()

        def open_request(req, **_kwargs):
            """Record the request and return the simulated API response."""
            calls.append((req.get_method(), req.full_url))
            return Response()

        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)
            (p / "catalog.json").write_text(json.dumps({"entries": [e]}))
            (p / "token").write_text("synthetic-test-only")
            with (
                patch.object(b.ssl, "create_default_context"),
                patch.object(
                    b.urllib.request,
                    "build_opener",
                    return_value=SimpleNamespace(open=open_request),
                ),
                patch.dict(
                    b.os.environ,
                    {"KUBERNETES_SERVICE_HOST": "mock.invalid", "KUBERNETES_SERVICE_PORT": "443"},
                ),
                patch.object(b.time, "sleep"),
            ):
                with self.assertRaises(AssertionError):
                    b.main(p, p)
        self.assertTrue(all("dryRun=All" in url for method, url in calls if method == "PATCH"))

    def test_rollout_failure_stops_later_targets(self):
        """Verify rollout failure stops later targets."""
        entries = [e for e in self.entries if e["namespace"] != "longhorn-system"][:2]
        written = []
        outer = self

        class Response:
            """Provide a context-managed synthetic response for isolated API-client tests."""

            def __init__(self, doc):
                self.doc = doc

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self):
                """Encode the simulated API response as JSON bytes."""
                return json.dumps(self.doc).encode()

        def open_request(req, **_kwargs):
            """Record the request and return the simulated API response."""
            e = next((e for e in entries if req.full_url.split("?")[0].endswith("/" + e["name"])))
            doc = outer.healthy(e)
            if req.get_method() == "PATCH":
                doc["spec"] = b.expected_spec(doc, e)
                if "dryRun=All" not in req.full_url:
                    written.append(e["name"])
            if e["name"] in written:
                doc["spec"] = b.expected_spec(doc, e)
                doc["metadata"]["generation"] = 2
            return Response(doc)

        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)
            (p / "catalog.json").write_text(json.dumps({"entries": entries}))
            (p / "token").write_text("synthetic-test-only")
            with (
                patch.object(b.ssl, "create_default_context"),
                patch.object(
                    b.urllib.request,
                    "build_opener",
                    return_value=SimpleNamespace(open=open_request),
                ),
                patch.dict(
                    b.os.environ,
                    {"KUBERNETES_SERVICE_HOST": "mock.invalid", "KUBERNETES_SERVICE_PORT": "443"},
                ),
                patch.object(b.time, "sleep"),
                patch.object(b.time, "monotonic", side_effect=[0, 301]),
            ):
                with self.assertRaises(RuntimeError):
                    b.main(p, p)
        self.assertEqual(written, [entries[0]["name"]])

    def test_unhealthy_storage_prevents_any_rollout_write(self):
        """Verify unhealthy storage prevents any rollout write."""
        e = next(e for e in self.entries if e["namespace"] == "longhorn-system")
        calls = []
        spec = importlib.util.spec_from_file_location(
            "storage_guard", ROOT / "tools/longhorn/backfill_component_security.py"
        )
        storage = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(storage)

        class Response:
            """Provide a context-managed synthetic response for isolated API-client tests."""

            def __init__(self, doc):
                self.doc = doc

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self):
                """Encode the simulated API response as JSON bytes."""
                return json.dumps(self.doc).encode()

        def open_request(req, **_kwargs):
            """Record the request and return the simulated API response."""
            calls.append(req.get_method())
            if req.full_url.endswith("/volumes"):
                return Response(
                    {
                        "items": [
                            {
                                "status": {
                                    "state": "attached",
                                    "robustness": "degraded",
                                    "restoreRequired": False,
                                }
                            }
                        ]
                    }
                )
            return Response({"items": [{"status": {}}]})

        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)
            (p / "catalog.json").write_text(json.dumps({"entries": [e]}))
            (p / "token").write_text("synthetic-test-only")
            with (
                patch.object(b.ssl, "create_default_context"),
                patch.object(
                    b.urllib.request,
                    "build_opener",
                    return_value=SimpleNamespace(open=open_request),
                ),
                patch.dict(
                    b.os.environ,
                    {"KUBERNETES_SERVICE_HOST": "mock.invalid", "KUBERNETES_SERVICE_PORT": "443"},
                ),
                patch.object(b.time, "sleep"),
                patch.dict("sys.modules", {"storage_guard": storage}),
            ):
                with self.assertRaisesRegex(AssertionError, "not stable and healthy"):
                    b.main(p, p)
        self.assertTrue(calls)
        self.assertEqual(set(calls), {"GET"})

    def test_new_helpers_preserve_required_privilege_boundaries(self):
        """Verify new helpers preserve required privilege boundaries."""
        frr = next(e for e in self.entries if e["name"] == "metallb-frr-k8s")
        targets = {t["name"]: t["guards"] for t in frr["targets"]}
        for name in ("frr-metrics", "frr-status"):
            self.assertEqual(targets[name]["runAsUser"], 100)
            self.assertEqual(targets[name]["runAsGroup"], 102)
            self.assertEqual(targets[name]["capabilities"], {"drop": ["ALL"]})
        self.assertEqual(
            targets["reloader"]["capabilities"], {"drop": ["ALL"], "add": ["DAC_OVERRIDE"]}
        )
        self.assertEqual(
            targets["frr"]["capabilities"],
            {"add": ["NET_ADMIN", "NET_RAW", "SYS_ADMIN", "NET_BIND_SERVICE"]},
        )
        self.assertEqual(
            frr["fixture"]["spec"]["updateStrategy"]["rollingUpdate"]["maxUnavailable"], 1
        )
        gpu = [
            e
            for e in self.entries
            if e["name"] in ["gpu-feature-discovery", "nvidia-device-plugin-daemonset"]
        ]
        self.assertEqual(len(gpu), 2)
        for e in gpu:
            self.assertEqual(len(e["targets"]), 1)
            t = e["targets"][0]
            self.assertEqual(t["name"], "config-manager-init")
            self.assertEqual(t["section"], "initContainers")
            self.assertEqual(t["guards"]["runAsUser"], 1000)
            self.assertTrue(t["guards"]["runAsNonRoot"])
            self.assertEqual(t["guards"]["capabilities"], {"drop": ["ALL"]})
            self.assertEqual(t["requiredEnv"]["ONESHOT"], "true")
            self.assertEqual(t["requiredEnv"]["SEND_SIGNAL"], "false")

    def test_gpu_health_permission_and_capacity_gate(self):
        """Verify gpu health permission and capacity gate."""
        docs = g.generate(self.catalog)
        role = next(d for d in docs if d["kind"] == "ClusterRole")
        self.assertEqual(
            role["rules"],
            [
                {
                    "apiGroups": [""],
                    "resources": ["nodes"],
                    "resourceNames": ["talos-d4h-k5m"],
                    "verbs": ["get"],
                }
            ],
        )
        review = self.catalog["gpuResourceReview"]
        good = {
            "metadata": {"name": review["node"]},
            "status": {
                "conditions": [{"type": "Ready", "status": "True"}],
                "capacity": {"nvidia.com/gpu": "8"},
                "allocatable": {"nvidia.com/gpu": "8"},
            },
        }
        b.gpu_healthy(good, review)
        for field in ["capacity", "allocatable", "conditions"]:
            bad = copy.deepcopy(good)
            bad["status"][field] = [] if field == "conditions" else {"nvidia.com/gpu": "0"}
            with self.subTest(field=field), self.assertRaises(AssertionError):
                b.gpu_healthy(bad, review)

    def test_lost_gpu_resources_prevent_rollout_writes(self):
        """Verify lost gpu resources prevent rollout writes."""
        e = next(e for e in self.entries if e["name"] == "gpu-operator")
        review = self.catalog["gpuResourceReview"]
        calls = []

        class Response:
            """Provide a context-managed synthetic response for isolated API-client tests."""

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self):
                """Encode the simulated API response as JSON bytes."""
                return json.dumps(
                    {
                        "metadata": {"name": review["node"]},
                        "status": {
                            "conditions": [{"type": "Ready", "status": "True"}],
                            "capacity": {"nvidia.com/gpu": "0"},
                            "allocatable": {"nvidia.com/gpu": "0"},
                        },
                    }
                ).encode()

        def open_request(req, **_kwargs):
            """Record the request and return the simulated API response."""
            calls.append(req.get_method())
            return Response()

        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)
            (p / "catalog.json").write_text(
                json.dumps({"entries": [e], "gpuResourceReview": review})
            )
            (p / "token").write_text("synthetic-test-only")
            with (
                patch.object(b.ssl, "create_default_context"),
                patch.object(
                    b.urllib.request,
                    "build_opener",
                    return_value=SimpleNamespace(open=open_request),
                ),
                patch.dict(
                    b.os.environ,
                    {"KUBERNETES_SERVICE_HOST": "mock.invalid", "KUBERNETES_SERVICE_PORT": "443"},
                ),
                patch.object(b.time, "sleep"),
            ):
                with self.assertRaisesRegex(AssertionError, "GPU resource count changed"):
                    b.main(p, p)
        self.assertTrue(calls)
        self.assertEqual(set(calls), {"GET"})

    def test_rollout_spec_drift_stops_before_later_targets(self):
        """A changed first target cannot allow subsequent workloads to be touched."""
        first = self.entries[0]
        original = self.healthy(first)
        expected = b.expected_spec(original, first)
        calls = []
        reads = 0

        def request(entry, changes=None, dry=False):
            nonlocal reads
            calls.append((entry["name"], changes is not None, dry))
            document = copy.deepcopy(original)
            if changes is not None:
                document["spec"] = copy.deepcopy(expected)
            else:
                reads += 1
                if reads > 1:
                    document["spec"]["unexpected-fixture-field"] = True
            return document

        with patch.object(b.time, "monotonic", return_value=0):
            with self.assertRaisesRegex(AssertionError, "unexpected spec change"):
                b.rollout(self.entries, request, lambda: None)
        self.assertEqual({name for name, _, _ in calls}, {first["name"]})
        self.assertEqual(sum(changed and not dry for _, changed, dry in calls), 1)
        self.assertEqual(sum(changed and dry for _, changed, dry in calls), 1)

    def test_lost_readiness_blocks_rollout_write(self):
        """Readiness lost after preflight must prevent a real mutation."""
        entry = self.entries[0]
        document = self.healthy(entry)
        field = "availableReplicas" if entry["kind"] == "Deployment" else "numberAvailable"
        document["status"][field] = 0
        calls = []

        def request(_entry, changes=None, dry=False):
            calls.append((changes, dry))
            return document

        with self.assertRaisesRegex(AssertionError, "readiness changed"):
            b.rollout([entry], request, lambda: None)
        self.assertEqual(calls, [(None, False)])

    def test_readiness_loss_resets_stable_observation_window(self):
        """Require fifteen continuous ready seconds after readiness resumes."""
        entry = self.entries[0]
        healthy = self.healthy(entry)
        unhealthy = copy.deepcopy(healthy)
        field = "availableReplicas" if entry["kind"] == "Deployment" else "numberAvailable"
        unhealthy["status"][field] = 0
        documents = iter([healthy, unhealthy, healthy, healthy])
        reads = []

        def request(actual):
            self.assertEqual(actual, entry)
            reads.append(actual["name"])
            return next(documents)

        with (
            patch.object(b.time, "monotonic", side_effect=[0, 1, 2, 3, 10, 21, 22, 23, 37]),
            patch.object(b.time, "sleep") as sleep,
        ):
            b.wait_for_rollout(entry, request, healthy["spec"])
        self.assertEqual(len(reads), 4)
        self.assertEqual(sleep.call_count, 3)


if __name__ == "__main__":
    unittest.main()
