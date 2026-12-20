"""Regression tests for the Immich ML init container's ONNX provider selection."""

import runpy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import yaml

MANIFEST = (
    Path(__file__).resolve().parents[1]
    / "immich/deployment-immich-machine-learning.yaml"
)
FACTORY = """
def model_task(self):
    return self.identity[1]

def make(self):
    return OrtSession(self.model_path, self.shape_policy, threads=self.threads)
"""


class ImmichProvidersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = yaml.safe_load(MANIFEST.read_text())["spec"]["template"]["spec"]
        cls.init = next(
            c for c in spec["initContainers"] if c["name"] == "prepare-tensorrt"
        )
        cls.ml = spec["containers"][0]
        cls.volumes = spec["volumes"]
        script = cls.init["command"][-1]
        cls.patch_code = script.split("<<'PYTHON'\n", 1)[1].split("\nPYTHON", 1)[0]

    def test_patch_is_pod_local_and_read_only_at_runtime(self):
        self.assertEqual(self.init["image"], self.ml["image"])
        self.assertIn({"name": "ml-models", "emptyDir": {}}, self.volumes)
        self.assertIn(
            {"name": "ml-models", "mountPath": "/models"}, self.init["volumeMounts"]
        )
        self.assertIn(
            {
                "name": "ml-models",
                "mountPath": "/usr/src/immich_ml/models",
                "readOnly": True,
            },
            self.ml["volumeMounts"],
        )
        self.assertEqual(1, self.ml["resources"]["limits"]["nvidia.com/gpu"])

    def render(self, source, namespace=None):
        """Run the tracked init code against a disposable model factory."""
        with tempfile.TemporaryDirectory() as directory:
            model = Path(directory) / "base.py"
            model.write_text(source)
            script = Path(directory) / "prepare.py"
            script.write_text(
                self.patch_code.replace('Path("base.py")', f"Path({str(model)!r})")
            )
            runpy.run_path(str(script))
            return runpy.run_path(str(model), init_globals=namespace)

    def test_only_ocr_overrides_default_providers(self):
        tasks = SimpleNamespace(OCR="ocr")
        session = Mock()
        namespace = self.render(FACTORY, {"ModelTask": tasks, "OrtSession": session})
        for task in ("ocr", "facial-recognition", "search"):
            with self.subTest(task=task):
                model = SimpleNamespace(
                    model_task=task,
                    model_path="model",
                    shape_policy="policy",
                    threads=2,
                )
                namespace["make"](model)
                providers = ["CPUExecutionProvider"] if task == "ocr" else None
                session.assert_called_with(
                    "model", "policy", providers=providers, threads=2
                )

    def test_unrecognized_factory_stops_initialization(self):
        for source in (
            FACTORY.replace("OrtSession", "OtherSession"),
            FACTORY * 2,
            FACTORY.replace("model_task", "task"),
        ):
            with self.assertRaisesRegex(SystemExit, "session factory changed"):
                self.render(source)
