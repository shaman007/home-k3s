"""Verify OpenBao migration manifests and dependent secret-store configuration."""

from pathlib import Path
import base64
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


def load_yaml(path: str):
    """Read a repository manifest with the safe YAML loader."""
    return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))


class OpenBaoMigrationTest(unittest.TestCase):
    """Verify OpenBao internal trust, public ingress, and migration integration."""

    def test_openbao_release_is_pinned_and_ha_configured(self):
        """Verify OpenBao release is pinned and ha configured."""
        application = load_yaml("argocd/application-openbao.yaml")
        source = application["spec"]["source"]
        values = yaml.safe_load(source["helm"]["values"])

        self.assertEqual("ghcr.io/openbao/charts", source["repoURL"])
        self.assertEqual("openbao", source["chart"])
        self.assertRegex(source["targetRevision"], r"^\d+\.\d+\.\d+$")
        self.assertEqual("openbao", application["spec"]["destination"]["namespace"])
        self.assertEqual(3, values["server"]["ha"]["replicas"])
        self.assertIn(
            {
                "key": "node-role.kubernetes.io/control-plane",
                "operator": "Exists",
                "effect": "NoSchedule",
            },
            values["server"]["tolerations"],
        )
        self.assertTrue(values["server"]["ha"]["raft"]["enabled"])
        self.assertTrue(values["server"]["ha"]["raft"]["setNodeId"])
        self.assertEqual(
            "https://openbao-api.int.andreybondarenko.com:8200",
            values["server"]["ha"]["apiAddr"],
        )
        self.assertIn(
            'leader_api_addr = "https://openbao-active.openbao.svc.cluster.local:8200"',
            values["server"]["ha"]["raft"]["config"],
        )
        self.assertNotIn(
            'leader_api_addr = "https://openbao-0.',
            values["server"]["ha"]["raft"]["config"],
        )
        self.assertEqual(
            {"whenDeleted": "Retain", "whenScaled": "Retain"},
            values["server"]["persistentVolumeClaimRetentionPolicy"],
        )
        self.assertFalse(values["snapshotAgent"]["enabled"])

    def test_backend_uses_independent_ca_with_hot_reload(self):
        """Backend issuance must not depend on ACME or secrets inside OpenBao."""
        values = yaml.safe_load(
            load_yaml("argocd/application-openbao.yaml")["spec"]["source"]["helm"]["values"]
        )
        server = values["server"]
        self.assertEqual(
            "/openbao/userconfig/openbao-server-letsencrypt-tls/ca.crt",
            server["extraEnvironmentVars"]["BAO_CACERT"],
        )
        self.assertEqual(
            "openbao-api.int.andreybondarenko.com",
            server["extraEnvironmentVars"]["BAO_TLS_SERVER_NAME"],
        )
        self.assertEqual(
            [{"type": "secret", "name": "openbao-server-letsencrypt-tls"}], server["extraVolumes"]
        )
        config = server["ha"]["raft"]["config"]
        self.assertIn(
            'leader_ca_cert_file = "/openbao/userconfig/openbao-server-letsencrypt-tls/ca.crt"',
            config,
        )
        self.assertNotIn("/openbao-server-tls/", config)
        self.assertEqual(2, config.count("tls_auto_reload = true"))
        self.assertIn('cluster_address = "[::]:8201"', config)
        transport = load_yaml("openbao/servers-transport-openbao-server.yaml")["spec"]
        self.assertEqual("openbao-api.int.andreybondarenko.com", transport["serverName"])
        self.assertEqual(["openbao-backend-trust"], transport["rootCAsSecrets"])
        self.assertNotIn("insecureSkipVerify", transport)
        trust = load_yaml("openbao/secret-openbao-backend-trust.yaml")
        self.assertNotIn("data", trust)
        self.assertEqual({"ca.crt"}, set(trust["stringData"]))
        self.assertEqual(
            (ROOT / "docs/migrations/openbao-internal-tls/dual-trust.pem").read_text(),
            trust["stringData"]["ca.crt"],
        )
        self.assertNotIn("PRIVATE KEY", trust["stringData"]["ca.crt"])
        certificate = load_yaml("openbao/certificate-openbao-server-letsencrypt-tls.yaml")
        self.assertEqual(
            {"kind": "Issuer", "name": "openbao-mldsa-ca"}, certificate["spec"]["issuerRef"]
        )
        self.assertEqual("openbao-server-letsencrypt-tls", certificate["spec"]["secretName"])
        self.assertEqual(
            {"algorithm": "MLDSA", "size": 65, "encoding": "PKCS8", "rotationPolicy": "Always"},
            certificate["spec"]["privateKey"],
        )
        root_v2, issuer_v2, staging = yaml.safe_load_all(
            (ROOT / "openbao/internal-pki-mldsa.yaml").read_text()
        )
        self.assertTrue(root_v2["spec"]["isCA"])
        self.assertEqual("openbao-root-bootstrap", root_v2["spec"]["issuerRef"]["name"])
        self.assertEqual(root_v2["spec"]["secretName"], issuer_v2["spec"]["ca"]["secretName"])
        self.assertEqual(issuer_v2["metadata"]["name"], certificate["spec"]["issuerRef"]["name"])
        self.assertEqual(
            dict(certificate["spec"]["privateKey"], rotationPolicy="Never"),
            root_v2["spec"]["privateKey"],
        )
        self.assertEqual(
            dict(staging["spec"], secretName="openbao-server-letsencrypt-tls"),
            certificate["spec"],
        )
        flags = yaml.safe_load(
            load_yaml("argocd/application-cert-manager.yaml")["spec"]["sources"][0]["helm"]["values"]
        )
        for component in (flags, flags["webhook"]):
            self.assertIn("MLDSAPrivateKeys=true", component["featureGates"])
        self.assertIn("openbao-active.openbao.svc.cluster.local", certificate["spec"]["dnsNames"])
        self.assertIn("openbao-api.int.andreybondarenko.com", certificate["spec"]["dnsNames"])
        pki = list(yaml.safe_load_all((ROOT / "openbao/internal-pki.yaml").read_text()))
        ca = next(
            x
            for x in pki
            if x["kind"] == "Issuer" and x["metadata"]["name"] == "openbao-internal-ca"
        )
        self.assertEqual({"secretName": "openbao-internal-root-ca"}, ca["spec"]["ca"])
        root = next(x for x in pki if x["kind"] == "Certificate" and x["spec"].get("isCA"))
        self.assertEqual("openbao-root-bootstrap", root["spec"]["issuerRef"]["name"])

    def test_ingress_bridge_uses_public_sni_transport(self):
        """Verify ingress bridge uses public SNI transport."""
        bridge = load_yaml("openbao/service-openbao-public-tls.yaml")
        self.assertEqual(
            "openbao-openbao-server@kubernetescrd",
            bridge["metadata"]["annotations"][
                "traefik.ingress.kubernetes.io/service.serverstransport"
            ],
        )
        self.assertEqual(
            "https",
            bridge["metadata"]["annotations"][
                "traefik.ingress.kubernetes.io/service.serversscheme"
            ],
        )
        self.assertEqual("true", bridge["spec"]["selector"]["openbao-active"])
        self.assertEqual(8202, bridge["spec"]["ports"][0]["targetPort"])
        for filename in ("openbao/ingress-openbao-ingress-letsencrypt.yaml",):
            ingress = load_yaml(filename)
            self.assertEqual(
                "openbao-public-tls",
                ingress["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]["name"],
            )

    def test_openbao_tls_data_is_runtime_managed(self):
        """Verify OpenBao TLS data is runtime managed."""
        application = load_yaml("argocd/application-openbao-custom.yaml")
        ignored = application["spec"]["ignoreDifferences"]
        self.assertIn(
            {
                "group": "",
                "kind": "Secret",
                "name": "openbao-server-tls",
                "jsonPointers": ["/data"],
            },
            ignored,
        )
        secret = load_yaml("openbao/secret-openbao-server-tls.yaml")
        self.assertEqual({}, secret["data"])
        self.assertEqual("Opaque", secret["type"])

    def test_retired_backend_issuer_cannot_be_recreated_by_bootstrap(self):
        """Verify retired backend issuer cannot be recreated by bootstrap."""
        script = (ROOT / "vault/configure-pki-acme.sh").read_text(encoding="utf-8")
        policy = (ROOT / "vault/policy-vault-pki-renewer.hcl").read_text(encoding="utf-8")
        self.assertNotIn("vault write pki-root/roles/openbao-server", script)
        self.assertNotIn('path "pki-root/issue/openbao-server"', policy)
        for folder in ROOT.iterdir():
            if folder.is_dir() and folder.name not in ("docs", ".git", "tests"):
                for manifest in folder.glob("*.yaml"):
                    with self.subTest(manifest=manifest):
                        self.assertNotIn("vault-pki-renewer", manifest.read_text())
        self.assertNotIn("vault write", script)

    def test_tls_certificate_and_ingress_share_sync_wave(self):
        """Keep certificate and ingress in the expected sync wave."""
        certificate = load_yaml("openbao/certificate-openbao-ingress-letsencrypt-internal-tls.yaml")
        ingress = load_yaml("openbao/ingress-openbao-ingress-letsencrypt.yaml")
        self.assertEqual(
            "0",
            certificate["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"],
        )
        self.assertEqual(
            "0",
            ingress["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"],
        )

    def test_server_can_reach_kubernetes_service_registration_api(self):
        """Verify server can reach kubernetes service registration API."""
        policies = list(
            yaml.safe_load_all(
                (
                    ROOT / "openbao/network-policy-openbao-allow-egress-kube-api-cilium.yaml"
                ).read_text(encoding="utf-8")
            )
        )
        self.assertEqual(1, len(policies))
        for policy in policies:
            self.assertEqual("CiliumNetworkPolicy", policy["kind"])
            self.assertEqual(["kube-apiserver"], policy["spec"]["egress"][0]["toEntities"])
            service = policy["spec"]["egress"][1]["toServices"][0]["k8sService"]
            self.assertEqual({"namespace": "default", "serviceName": "kubernetes"}, service)

    def test_traefik_can_reach_acme_solver_and_openbao(self):
        """Verify Traefik can reach ACME solver and OpenBao."""
        solver_policy = load_yaml("openbao/network-policy-allow-cert-manager-http01-solver.yaml")
        self.assertEqual(
            {"acme.cert-manager.io/http01-solver": "true"},
            solver_policy["spec"]["podSelector"]["matchLabels"],
        )
        self.assertEqual(8089, solver_policy["spec"]["ingress"][0]["ports"][0]["port"])

        traefik_policy = load_yaml(
            "traefik/network-policy-traefik-allow-egress-ingress-namespaces.yaml"
        )
        namespaces = {
            selector["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"]
            for selector in traefik_policy["spec"]["egress"][0]["to"]
        }
        self.assertIn("openbao", namespaces)

    def test_openbao_can_reach_external_keycloak_discovery(self):
        """Verify OpenBao can reach external Keycloak discovery."""
        policies = list(
            yaml.safe_load_all(
                (ROOT / "openbao/network-policy-openbao.yaml").read_text(encoding="utf-8")
            )
        )
        egress = next(
            policy for policy in policies if policy["metadata"]["name"] == "openbao-allow-egress"
        )
        cidrs = {
            target["ipBlock"]["cidr"]
            for rule in egress["spec"]["egress"]
            for target in rule.get("to", [])
            if "ipBlock" in target
        }
        self.assertIn("81.19.4.105/32", cidrs)

    def test_production_consumers_use_openbao_after_cutover(self):
        """Verify production consumers use OpenBao after cutover."""
        secret_stores = [
            path
            for path in ROOT.rglob("*secret-store*.yaml")
            if "DEPRECATED" not in path.parts and "openbao" not in path.parts
        ]
        self.assertTrue(secret_stores)
        for path in secret_stores:
            source = path.read_text(encoding="utf-8")
            if "provider:" in source and "vault:" in source:
                with self.subTest(path=path.relative_to(ROOT)):
                    self.assertIn("https://openbao-active.openbao.svc.cluster.local:8200", source)
                    self.assertIn("caBundle:", source)
                    for obj in yaml.safe_load_all(source):
                        if not isinstance(obj, dict) or obj.get("kind") not in (
                            "SecretStore",
                            "ClusterSecretStore",
                        ):
                            continue
                        vault = obj["spec"]["provider"]["vault"]
                        bundle = base64.b64decode(vault["caBundle"]).decode()
                        root_ca = (
                            ROOT / "docs/migrations/openbao-internal-tls/root-ca.pem"
                        ).read_text()
                        self.assertIn(root_ca.strip(), bundle)
                        self.assertNotIn("PRIVATE KEY", bundle)
                    self.assertNotIn("caProvider:", source)
                    self.assertNotIn("https://vault.vault.svc:8200", source)


if __name__ == "__main__":
    unittest.main()
