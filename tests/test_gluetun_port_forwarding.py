"""Exercise the gateway shell against private, unprivileged command fixtures."""

import json
from pathlib import Path
import subprocess  # nosec B404 -- fixed shell script and isolated command fixtures
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


class GatewaySecurityTests(unittest.TestCase):
    """Keep the VPN and gateway non-root without sharing their private keys."""

    def setUp(self):
        deployment = yaml.safe_load((ROOT / "gluetun/deployment-gluetun.yaml").read_text())
        self.pod = deployment["spec"]["template"]["spec"]

    def test_all_containers_use_the_pinned_vpn_image(self):
        """Keep the UID, launcher and network utilities consistent across containers."""
        images = {
            c["image"] for c in self.pod["containers"] + self.pod["initContainers"]
        }
        self.assertEqual(1, len(images))
        self.assertRegex(images.pop(), r"/library/gluetun-nonroot:[^@]+@sha256:[a-f0-9]{64}$")
        self.assertIn({"name": "ndots", "value": "1"}, self.pod["dnsConfig"]["options"])

    def test_network_processes_inherit_only_net_admin(self):
        """Keep the capability launcher and prevent UID or privilege overrides."""
        context = self.pod["securityContext"]
        self.assertEqual(1000, context["fsGroup"])
        for container in self.pod["containers"] + self.pod["initContainers"]:
            with self.subTest(container=container["name"]):
                effective = {**context, **container["securityContext"]}
                self.assertIs(effective["runAsNonRoot"], True)
                self.assertEqual(1000, effective["runAsUser"])
                self.assertEqual(1000, effective["runAsGroup"])
                self.assertIs(effective["allowPrivilegeEscalation"], False)
                self.assertIs(effective["readOnlyRootFilesystem"], True)
                self.assertFalse(effective.get("privileged", False))
                caps = effective["capabilities"]
                self.assertEqual(["ALL"], caps["drop"])
                if container in self.pod["containers"]:
                    self.assertEqual(["NET_ADMIN"], caps["add"])
                    self.assertNotIn("command", container)
                else:
                    self.assertFalse(caps.get("add"))

    def test_private_key_projections_are_disjoint(self):
        """Mount only the one WireGuard configuration needed by each process."""
        volumes = {v["name"]: v["secret"] for v in self.pod["volumes"] if "secret" in v}
        expected = {"gluetun": ["wg0.conf"], "wireguard-gateway": ["ingress.conf"]}
        for container in self.pod["containers"] + self.pod["initContainers"]:
            keys = []
            for mount in container["volumeMounts"]:
                if mount["name"] in volumes:
                    volume = volumes[mount["name"]]
                    self.assertIs(mount["readOnly"], True)
                    self.assertEqual(0o440, volume["defaultMode"])
                    keys.extend(item["key"] for item in volume["items"])
            self.assertEqual(expected.get(container["name"], []), keys)


class GatewayPortTests(unittest.TestCase):
    """Check gateway DNAT rules and chain cleanup with simulated commands."""

    def run_gateway(self, reply):
        """Run one gateway iteration and return the recorded firewall commands."""
        document = yaml.safe_load(
            (ROOT / "gluetun/config-map-wireguard-gateway.yaml").read_text()
        )
        script = document["data"]["gateway.sh"].replace(
            "while :; do", "for iteration in one; do"
        )
        script = script.replace("sleep 3 & wait $!", ":")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture = root / "fixture"
            fixture.write_text("""#!/usr/bin/python3
import json, os, sys
name = os.path.basename(sys.argv[0])
if name == 'curl':
    print(os.environ['PORT_REPLY'])
elif name == 'iptables-nft':
    with open(os.environ['RULE_LOG'], 'a') as log:
        log.write(json.dumps(sys.argv[1:]) + '\\n')
    if '-C' in sys.argv:
        sys.exit(1)
""")
            fixture.chmod(0o755)
            for name in ("ip", "wg", "curl", "iptables-nft"):
                (root / name).symlink_to(fixture)
            gateway = root / "gateway.sh"
            gateway.write_text(script)
            log = root / "rules.jsonl"
            # Fixed shell and repository script with isolated command fixtures.
            subprocess.run(  # nosec B603
                ["/bin/sh", str(gateway)],
                check=True,
                capture_output=True,
                timeout=10,
                env={
                    "PATH": f"{root}:/usr/bin:/bin",
                    "PORT_REPLY": reply,
                    "RULE_LOG": str(log),
                },
            )
            return [json.loads(line) for line in log.read_text().splitlines()]

    def test_external_port_is_preserved_for_tcp_and_udp(self):
        """Preserve the leased port for both TCP and UDP."""
        rules = self.run_gateway('{"port":48152,"ports":[48152]}')
        for protocol in ("tcp", "udp"):
            self.assertIn(
                [
                    "-t",
                    "nat",
                    "-A",
                    "TRVPN_DNAT",
                    "-p",
                    protocol,
                    "--dport",
                    "48152",
                    "-j",
                    "DNAT",
                    "--to-destination",
                    "10.77.240.2:48152",
                ],
                rules,
            )
            self.assertIn(
                ["-A", "TRVPN_IN", "-p", protocol, "--dport", "48152", "-j", "ACCEPT"], rules
            )
        self.assertIn(
            [
                "-I",
                "FORWARD",
                "1",
                "-i",
                "tun0",
                "-o",
                "wg-local",
                "-d",
                "10.77.240.2/32",
                "-j",
                "TRVPN_IN",
            ],
            rules,
        )

    def test_invalid_or_lost_lease_clears_our_forwarding_chains(self):
        """Clear forwarding rules when the lease disappears or is invalid."""
        for reply in (
            "",
            '{"port":0}',
            '{"port":65536}',
            '{"port":999999999999999999}',
            '{"port":"48152;exit"}',
        ):
            with self.subTest(reply=reply):
                rules = self.run_gateway(reply)
                self.assertIn(["-F", "TRVPN_IN"], rules)
                self.assertIn(["-t", "nat", "-F", "TRVPN_DNAT"], rules)
                self.assertFalse(any("DNAT" in rule for rule in rules))


if __name__ == "__main__":
    unittest.main()
