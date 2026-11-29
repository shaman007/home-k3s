#!/usr/bin/env python3
"""Render the pinned-image compatibility wrapper and its rollout checksum."""
import hashlib
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
source = (ROOT / "tools/ollama/bastioncam_enricher.py").read_text()
digest = hashlib.sha256(source.encode()).hexdigest()
body = "\n".join("    " + line if line else "" for line in source.splitlines())
(ROOT / "bastioncam/config-map-enricher-startup.yaml").write_text(
    "apiVersion: v1\nkind: ConfigMap\nmetadata:\n"
    "  name: bastioncam-enricher-startup\n  namespace: bastioncam\ndata:\n  startup.py: |\n" + body + "\n")
path = ROOT / "bastioncam/deployment-bastioncam.yaml"
path.write_text(re.sub(r"(checksum/enricher-startup: )\S+", r"\g<1>" + digest, path.read_text()))
print("Bastioncam enricher rendered:", digest)
