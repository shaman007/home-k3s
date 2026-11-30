#!/usr/bin/env python3
"""Render the pinned-image compatibility wrapper and its rollout checksum."""

import hashlib
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "tools/ollama/bastioncam_enricher.py").read_text()
DIGEST = hashlib.sha256(SOURCE.encode()).hexdigest()
BODY = "\n".join("    " + line if line else "" for line in SOURCE.splitlines())
(ROOT / "bastioncam/config-map-enricher-startup.yaml").write_text(
    "apiVersion: v1\nkind: ConfigMap\nmetadata:\n"
    "  name: bastioncam-enricher-startup\n  namespace: bastioncam\ndata:\n  startup.py: |\n"
    + BODY
    + "\n"
)
PATH = ROOT / "bastioncam/deployment-bastioncam.yaml"
PATH.write_text(re.sub(r"(checksum/enricher-startup: )\S+", r"\g<1>" + DIGEST, PATH.read_text()))
print("Bastioncam enricher rendered:", DIGEST)
