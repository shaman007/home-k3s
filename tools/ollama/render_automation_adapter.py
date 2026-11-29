#!/usr/bin/env python3
"""Render the adapter ConfigMap and update its Deployment checksum."""

import hashlib
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
source = (ROOT / "tools/ollama/automation_adapter.py").read_text()
digest = hashlib.sha256(source.encode()).hexdigest()
body = "\n".join("    " + line if line else "" for line in source.splitlines())
(ROOT / "ollama/config-map-automation.yaml").write_text(
    "apiVersion: v1\nkind: ConfigMap\nmetadata:\n"
    "  name: ollama-automation\n  namespace: ollama\ndata:\n  adapter.py: |\n" + body + "\n"
)
path = ROOT / "ollama/deployment-ollama.yaml"
path.write_text(re.sub(r"(checksum/automation-adapter: )[a-f0-9]+", r"\g<1>" + digest, path.read_text()))
print("Adapter rendered:", digest)
