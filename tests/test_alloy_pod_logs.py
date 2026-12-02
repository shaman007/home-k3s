"""Exercise the shipped pod-log pipeline with the real local Alloy binary."""

import json
import os
import socket
import subprocess  # nosec B404
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

import yaml

from tests.runtime_binary import fixture_binary, wait_for_ready

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    """Reserve an available loopback port for a disposable fixture."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@unittest.skipUnless(
    os.environ.get("ALLOY_BINARY"), "set ALLOY_BINARY for real pipeline"
)
class PodLogPipelineTests(unittest.TestCase):
    """Check actual truncation and its label boundary without Loki or Kubernetes."""

    def test_immich_oversize_entry_and_scope(self):
        """Keep a marked prefix while preserving ordinary and unrelated entries."""
        shipped = yaml.safe_load(
            (ROOT / "loki/alloy/config-map-alloy-config.yaml").read_text()
        )["data"]["config.alloy"]
        pipeline = shipped[
            shipped.index('loki.process "kubernetes_pods"') : shipped.index(
                'loki.source.kubernetes "kubernetes_pods"'
            )
        ].replace("loki.write.default.receiver", "loki.echo.fixture.receiver")
        source_port, http_port = free_port(), free_port()
        config = (
            'logging {\n format = "json"\n}\n'
            + pipeline
            + 'loki.echo "fixture" {}\n'
            + 'loki.source.api "fixture" {\n http {\n'
            + f' listen_address = "127.0.0.1"\n listen_port = {source_port}\n'
            + "}\n forward_to = [loki.process.kubernetes_pods.receiver]\n}\n"
        )
        huge = "IMMICH-START " + "x" * 1033801
        labels = {
            "namespace": "immich",
            "app": "immich-server",
            "container": "immich-server",
        }
        cases = [(labels, huge), (labels, "short-entry")]
        for field in labels:
            cases.append(({**labels, field: "other"}, "UNRELATED " + "x" * 262145))
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            path = directory / "config.alloy"
            path.write_text(config)
            with (directory / "log").open("w+") as log:  # noqa: SIM117
                # Keep the child process lifetime inside its log-file lifetime.
                with subprocess.Popen(  # nosec B603
                    # Explicit local fixture binary, generated config, loopback only.
                    [
                        fixture_binary("ALLOY_BINARY"),
                        "run",
                        str(path),
                        "--storage.path=" + str(directory / "state"),
                        f"--server.http.listen-addr=127.0.0.1:{http_port}",
                    ],
                    stdout=log,
                    stderr=log,
                ) as process:
                    try:
                        wait_for_ready(
                            process,
                            log,
                            f"http://127.0.0.1:{http_port}/-/ready",
                            timeout=10,
                        )
                        payload = {
                            "streams": [
                                {
                                    "stream": scope,
                                    "values": [[str(time.time_ns() + i), line]],
                                }
                                for i, (scope, line) in enumerate(cases)
                            ]
                        }
                        request = urllib.request.Request(
                            f"http://127.0.0.1:{source_port}/loki/api/v1/push",
                            data=json.dumps(payload).encode(),
                            headers={"Content-Type": "application/json"},
                        )
                        with urllib.request.urlopen(request, timeout=5) as response:
                            self.assertEqual(204, response.status)
                        deadline = time.monotonic() + 5
                        while time.monotonic() < deadline:
                            log.seek(0)
                            entries = [
                                json.loads(line)["entry"]
                                for line in log
                                if '"msg":"received log entry"' in line
                            ]
                            if len(entries) == len(cases):
                                break
                            time.sleep(0.05)
                        self.assertEqual(len(cases), len(entries))
                        trimmed = next(
                            line for line in entries if line.startswith("IMMICH-START")
                        )
                        self.assertEqual(240 * 1024, len(trimmed.encode()))
                        self.assertTrue(trimmed.endswith("... [truncated by alloy]"))
                        self.assertIn("short-entry", entries)
                        self.assertEqual(3, entries.count("UNRELATED " + "x" * 262145))
                    finally:
                        process.terminate()
                        process.wait(timeout=10)
