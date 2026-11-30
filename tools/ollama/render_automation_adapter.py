#!/usr/bin/env python3
"""Render the adapter ConfigMap and update its Deployment checksum."""

import hashlib
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "tools/ollama/automation_adapter.py").read_text()
DIGEST = hashlib.sha256(SOURCE.encode()).hexdigest()
BODY = "\n".join("    " + line if line else "" for line in SOURCE.splitlines())
(ROOT / "ollama/config-map-automation.yaml").write_text(
    "apiVersion: v1\nkind: ConfigMap\nmetadata:\n"
    "  name: ollama-automation\n  namespace: ollama\ndata:\n  adapter.py: |\n" + BODY + "\n"
)
PATH = ROOT / "ollama/deployment-ollama.yaml"
PATH.write_text(
    re.sub(r"(checksum/automation-adapter: )[a-f0-9]+", r"\g<1>" + DIGEST, PATH.read_text())
)
print("Adapter rendered:", DIGEST)
