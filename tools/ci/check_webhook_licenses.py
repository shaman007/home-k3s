"""Check the GoDaddy webhook's FOSSA exclusions against go list -deps output."""

import json
import re
import sys
from pathlib import Path

TEXT = "golang.org/x/text"
CRYPTO = "golang.org/x/crypto"
MARKERS = {
    TEXT: re.compile(
        rb"creativecommons\.org/licenses/by-sa|cc[- ]by[- ]sa|attribution[- ]share[- ]?alike",
        re.IGNORECASE,
    ),
    CRYPTO: re.compile(rb"openssl|ssleay|cryptogams", re.IGNORECASE),
}
# go list separates build inputs from TestGoFiles, IgnoredOtherFiles, etc.
INPUTS = (
    "GoFiles",
    "CgoFiles",
    "CFiles",
    "CXXFiles",
    "MFiles",
    "HFiles",
    "FFiles",
    "SFiles",
    "SwigFiles",
    "SwigCXXFiles",
    "SysoFiles",
    "EmbedFiles",
)


def check(packages):
    """Fail closed if a reviewed module disappears or a match enters the build."""
    versions = {}
    counts = {TEXT: 0, CRYPTO: 0}
    for package in packages:
        path = package["ImportPath"]
        module = package.get("Module", {})
        name = module.get("Path")
        if name not in MARKERS:
            continue
        if module.get("Replace") or not module.get("Version"):
            raise ValueError(f"Review replacement or unversioned module {name}")
        versions[name] = module["Version"]
        if path == TEXT + "/internal/testtext":
            raise ValueError(f"Test fixture package selected: {path}")
        for field in INPUTS:
            for filename in package.get(field, []):
                source = Path(package["Dir"]) / filename
                if source.name == "chacha_ppc64x.s" or MARKERS[name].search(source.read_bytes()):
                    raise ValueError(f"Review FOSSA exclusion: {path}/{filename} ({field})")
                counts[name] += 1
    for name, count in counts.items():
        if not count:
            raise ValueError(f"No build inputs for {name}, review the dependency graph")
        print(f"{name} {versions[name]}: checked {count} build inputs")


if __name__ == "__main__":
    check(json.loads(line) for line in sys.stdin)
