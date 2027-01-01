"""Check Traefik high-availability configuration and its supporting resources."""

from pathlib import Path
import unittest
import yaml

ROOT = Path(__file__).resolve().parents[1]


class TraefikHATest(unittest.TestCase):
    """Verify unique resource identities and consistent high-availability values."""
    def test_extra_objects_have_unique_resource_identities(self):
        """Verify extra objects have unique resource identities."""
        app = yaml.safe_load((ROOT / "argocd/application-traefik.yaml").read_text())
        sources = {
            "application": yaml.safe_load(app["spec"]["source"]["helm"]["values"]),
            "standalone": yaml.safe_load((ROOT / "traefik/values.yaml").read_text()),
        }
        for source, values in sources.items():
            with self.subTest(source=source):
                identities = [
                    (
                        obj["apiVersion"].split("/")[0] if "/" in obj["apiVersion"] else "",
                        obj["kind"],
                        obj["metadata"].get("namespace", "traefik"),
                        obj["metadata"]["name"],
                    )
                    for obj in values["extraObjects"]
                ]
                self.assertEqual(len(identities), len(set(identities)))

    def test_both_value_sources_preserve_storage_and_enforce_ha(self):
        """Verify both value sources preserve storage and enforce ha."""
        app = yaml.safe_load((ROOT / "argocd/application-traefik.yaml").read_text())
        for values in [
            yaml.safe_load(app["spec"]["source"]["helm"]["values"]),
            yaml.safe_load((ROOT / "traefik/values.yaml").read_text()),
        ]:
            self.assertEqual(2, values["deployment"]["replicas"])
            self.assertEqual("RollingUpdate", values["updateStrategy"]["type"])
            self.assertEqual(0, values["updateStrategy"]["rollingUpdate"]["maxUnavailable"])
            self.assertEqual(1, values["podDisruptionBudget"]["minAvailable"])
            anti = values["affinity"]["podAntiAffinity"][
                "requiredDuringSchedulingIgnoredDuringExecution"
            ][0]
            self.assertEqual("kubernetes.io/hostname", anti["topologyKey"])
            self.assertEqual(
                "traefik-traefik",
                anti["labelSelector"]["matchLabels"]["app.kubernetes.io/instance"],
            )
            claims = {
                o["metadata"]["name"]: o
                for o in values["extraObjects"]
                if o.get("kind") == "PersistentVolumeClaim"
            }
            self.assertEqual("traefik-geoip-rwx", values["persistence"]["existingClaim"])
            self.assertEqual(["ReadWriteMany"], claims["traefik-geoip-rwx"]["spec"]["accessModes"])
            self.assertNotIn("traefik", claims)
            init = values["deployment"]["initContainers"]
            self.assertEqual(["download-geoip-country-db"], [c["name"] for c in init])
            script = init[0]["command"][-1]
            self.assertIn('gunzip -c "$db_archive" > "$db_staged"', script)
            self.assertIn('mv -f "$db_staged" "$db_file"', script)
            self.assertNotIn('gunzip -c "$db_archive" > "$db_file"', script)
            self.assertIn('if page="$(wget ', script)
            self.assertIn('if test -n "$db_url" && refresh_db; then', script)
            self.assertIn('if ! test -s "$db_file"; then', script)
