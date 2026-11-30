"""Keep operator diagnostics read-only and outside sensitive audit operations."""

from pathlib import Path
import unittest
from unittest.mock import patch

import yaml
from tools.ops import monitoring_api as api

ROOT = Path(__file__).resolve().parents[1]


class MonitoringApiTests(unittest.TestCase):
    """Guard credential boundaries and the API-only diagnostic path."""

    def test_grafana_rejects_external_urls_and_traversal(self):
        """Verify grafana rejects external urls and traversal."""
        for path in [
            "https://example.com/api/user",
            "//example.com/api/user",
            "/api/%2e%2e/admin",
            "/login",
        ]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                api.grafana_get(path)
        self.assertIsNone(
            api.NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.com")
        )

    def test_only_consumer_environment_supplies_grafana_token(self):
        """Verify only consumer environment supplies grafana token."""
        with patch.dict(api.os.environ, {}, clear=True), self.assertRaises(ValueError):
            api.grafana_get("/api/health")

    def test_alertmanager_uses_get_proxy_on_every_replica(self):
        """Verify alertmanager uses get proxy on every replica."""
        calls = []

        def get(path):
            calls.append(path)
            if "labelSelector" in path:
                return {
                    "items": [
                        {"metadata": {"name": n}, "status": {"phase": "Running"}}
                        for n in ["am-a", "am-b", "am-c"]
                    ]
                }
            return []

        with patch.object(api, "kube_get", side_effect=get):
            result = api.alertmanager_get()
        self.assertEqual(3, len(result))
        self.assertEqual(4, len(calls))
        self.assertTrue(all("/proxy/api/v2/alerts" in path for path in calls[1:]))
        with self.assertRaises(ValueError):
            api.alertmanager_get("/api/v2/silences")

    def test_kubectl_never_execs_or_reads_secrets(self):
        """Verify kubectl never execs or reads secrets."""
        with patch.object(api.subprocess, "run") as run:
            run.return_value.stdout = "{}"
            api.kube_get("/api/v1/namespaces/monitoring/pods?labelSelector=app%3Dalertmanager")
        command = run.call_args.args[0]
        self.assertTrue(Path(command[0]).is_absolute())
        self.assertEqual("kubectl", Path(command[0]).name)
        self.assertEqual(["--request-timeout=10s", "get", "--raw"], command[1:4])
        with self.assertRaises(ValueError):
            api.kube_get("/api/v1/namespaces/monitoring/secrets")
        self.assertNotIn("exec", command)
        self.assertNotIn("secrets", " ".join(command))

    def test_network_access_is_limited_to_alertmanager_port(self):
        """Verify network access is limited to alertmanager port."""
        policy = yaml.safe_load(
            (
                ROOT / "metrics/cilium-network-policy-monitoring-allow-alertmanager-api.yaml"
            ).read_text()
        )["spec"]
        self.assertEqual({"app": "alertmanager"}, policy["endpointSelector"]["matchLabels"])
        ingress = policy["ingress"][0]
        self.assertEqual({"kube-apiserver", "host", "remote-node"}, set(ingress["fromEntities"]))
        self.assertEqual([{"port": "9093", "protocol": "TCP"}], ingress["toPorts"][0]["ports"])
