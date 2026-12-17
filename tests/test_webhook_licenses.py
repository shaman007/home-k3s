"""Regression tests for the GoDaddy webhook license exclusions."""

import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

import yaml

from tools.ci.check_webhook_licenses import CRYPTO, TEXT, check

ROOT = Path(__file__).resolve().parents[1]


class WebhookBuildInputsTest(unittest.TestCase):
    """Keep the license review aligned with the actual container build."""

    def test_build_scope(self):
        """Match the license scan platform and inputs to the production image."""
        workflow = yaml.safe_load(
            (ROOT / ".github/workflows/validate-k8s.yml").read_text(encoding="utf-8")
        )
        steps = workflow["jobs"]["validate-inputs"]["steps"]
        step = next(s for s in steps if "check_webhook_licenses.py" in s.get("run", ""))
        self.assertEqual(step["working-directory"], "tools/godaddy-webhook")
        for key, value in {"GOOS": "linux", "GOARCH": "amd64", "CGO_ENABLED": "0"}.items():
            self.assertEqual(step["env"][key], value)
        dockerfile = (ROOT / step["working-directory"] / "Dockerfile").read_text(encoding="utf-8")
        builder, runtime = dockerfile.split("FROM scratch\n")
        self.assertEqual(
            [line for line in builder.splitlines() if line.startswith("COPY ")],
            ["COPY go.mod go.sum ./", "COPY main.go ./"],
        )
        self.assertIn(
            "RUN CGO_ENABLED=0 go build -trimpath -ldflags='-s -w' -o /godaddy-webhook .",
            builder.splitlines(),
        )
        self.assertEqual(
            [line for line in runtime.splitlines() if line.startswith(("COPY ", "ADD "))],
            [
                "COPY --from=build /etc/ssl/certs/ca-certificates.crt "
                "/etc/ssl/certs/ca-certificates.crt",
                "COPY --from=build /godaddy-webhook /godaddy-webhook",
            ],
        )


@contextmanager
def source_directory():
    """Provide one safe Go source file and remove all test inputs on exit."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "safe.go").write_text("package safe", encoding="utf-8")
        yield root


class WebhookLicenseTests(unittest.TestCase):
    """Check which module files require a new license review."""

    def setUp(self):
        self.root = self.enterContext(source_directory())
        self.packages = [
            {
                "Dir": str(self.root),
                "ImportPath": name + "/example",
                "GoFiles": ["safe.go"],
                "Module": {"Path": name, "Version": "v0.99.0"},
            }
            for name in (TEXT, CRYPTO)
        ]

    def test_excluded_files_are_not_build_inputs(self):
        """Ignore test and architecture-specific files excluded by Go."""
        self.packages[0]["TestGoFiles"] = ["normalize_test.go"]
        self.packages[1]["IgnoredOtherFiles"] = ["chacha_ppc64x.s"]
        check(self.packages)

    def test_selected_matches_require_review(self):
        """Flag license markers and excluded assembly when selected for the build."""
        for index, field, filename, content in (
            (0, "GoFiles", "new.go", "// https://creativecommons.org/licenses/by-sa/3.0/"),
            (0, "EmbedFiles", "fixture", "CC-BY-SA-2.5"),
            (1, "SFiles", "chacha_ppc64x.s", ""),
            (1, "SFiles", "new_amd64.s", "// CRYPTOGAMS"),
            (1, "GoFiles", "new.go", "// OpenSSL / SSLeay"),
        ):
            with self.subTest(field=field, filename=filename):
                (self.root / filename).write_text(content, encoding="utf-8")
                package = {**self.packages[index], field: [filename]}
                with self.assertRaisesRegex(ValueError, "Review FOSSA"):
                    check([package, self.packages[1 - index]])

    def test_missing_replaced_or_test_package_requires_review(self):
        """Reject incomplete dependency graphs, replacements and test fixtures."""
        with self.assertRaisesRegex(ValueError, "No build inputs"):
            check(self.packages[1:])
        self.packages[0]["ImportPath"] = TEXT + "/internal/testtext"
        with self.assertRaisesRegex(ValueError, "Test fixture"):
            check(self.packages)
        self.packages[0]["Module"]["Replace"] = {"Path": "../local"}
        with self.assertRaisesRegex(ValueError, "replacement"):
            check(self.packages)
