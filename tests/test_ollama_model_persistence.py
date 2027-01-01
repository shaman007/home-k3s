"""Verify persistent model storage and related Ollama deployment configuration."""

from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]


def load_yaml(path: str) -> dict:
    """Read a repository manifest with the safe YAML loader."""
    return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))


class OllamaModelPersistenceTest(unittest.TestCase):
    """Require persistent model reuse and the reviewed GPU deployment configuration."""
    def test_both_deployments_use_the_discovered_nvidia_gpu(self):
        """Verify both deployments use the discovered nvidia GPU."""
        for path in (
            "ollama/deployment-ollama.yaml",
            "ollama-small/deployment-ollama-small.yaml",
        ):
            deployment = load_yaml(path)
            pod_spec = deployment["spec"]["template"]["spec"]
            ollama = next(
                container for container in pod_spec["containers"] if container["name"] == "ollama"
            )

            self.assertNotIn("runtimeClassName", pod_spec, path)
            self.assertEqual({"nvidia.com/gpu.present": "true"}, pod_spec["nodeSelector"], path)
            self.assertEqual(1, ollama["resources"]["limits"]["nvidia.com/gpu"], path)

    def test_gpu_operator_provides_cdi_on_talos(self):
        """Check the toolkit and device injection used by the Ollama pods."""
        app = load_yaml("argocd/application-gpu-operator.yaml")
        values = yaml.safe_load(app["spec"]["source"]["helm"]["values"])
        self.assertTrue(values["toolkit"]["enabled"])
        self.assertEqual("/var/lib/nvidia", values["toolkit"]["installDir"])
        self.assertTrue(values["cdi"]["enabled"])
        self.assertTrue(values["cdi"]["nriPluginEnabled"])
        config = yaml.safe_load(values["devicePlugin"]["config"]["data"]["default"])
        self.assertEqual("cdi-cri", config["flags"]["plugin"]["deviceListStrategy"])

    def test_model_pullers_reuse_models_from_persistent_storage(self):
        """Verify model pullers reuse models from persistent storage."""
        deployments = (
            ("ollama/deployment-ollama.yaml", "ollama-data-lh", "gpt-oss:20b"),
            (
                "ollama-small/deployment-ollama-small.yaml",
                "ollama-small-data",
                "qwen2.5:1.5b",
            ),
        )

        for path, claim_name, model in deployments:
            deployment = load_yaml(path)
            pod_spec = deployment["spec"]["template"]["spec"]
            containers = {container["name"]: container for container in pod_spec["containers"]}
            puller = containers["model-puller"]
            ollama = containers["ollama"]
            command = puller["command"][2]

            self.assertIn(f"ollama show {model}", command, path)
            self.assertIn(f"ollama pull {model}", command, path)
            self.assertLess(command.index("ollama show"), command.index("ollama pull"))
            data_mount = next(
                mount for mount in ollama["volumeMounts"] if mount["mountPath"] == "/ollama"
            )
            self.assertIn(
                {
                    "name": data_mount["name"],
                    "persistentVolumeClaim": {"claimName": claim_name},
                },
                pod_spec["volumes"],
            )
            self.assertNotIn(
                data_mount["name"],
                [mount["name"] for mount in puller["volumeMounts"]],
            )
            self.assertEqual(
                "/ollama",
                next(env["value"] for env in ollama["env"] if env["name"] == "HOME"),
            )
            self.assertEqual(
                "http://127.0.0.1:11434",
                next(env["value"] for env in puller["env"] if env["name"] == "OLLAMA_HOST"),
            )


if __name__ == "__main__":
    unittest.main()
