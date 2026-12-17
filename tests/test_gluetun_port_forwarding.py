"""Exercise the gateway shell against private, unprivileged command fixtures."""

import json
from pathlib import Path
import subprocess  # nosec B404 -- fixed shell script and isolated command fixtures
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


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
