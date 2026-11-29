#!/usr/bin/env python3
"""Render an explicitly run, disposable Job; never contact or mutate the cluster."""

import argparse
import base64
import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "tools/ollama"
PYTHON = "harbor.andreybondarenko.com/dockerhub/library/python:3.15-alpine"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--name", default="ollama-application-canary")
    parser.add_argument("--only", choices=("all", "logs", "fallback"), default="all")
    args = parser.parse_args()
    security = {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                "capabilities": {"drop": ["ALL"]}}

    def container(name, image, command, env=None):
        return {"name": name, "image": image, "command": command,
                "securityContext": security,
                "env": [{"name": k, "value": v} for k, v in (env or {}).items()],
                "resources": {"requests": {"cpu": "100m", "memory": "128Mi"},
                              "limits": {"memory": "1Gi"}},
                "volumeMounts": [{"name": "tmp", "mountPath": "/tmp"}]}

    adapter = base64.b64encode((SOURCE / "automation_adapter.py").read_bytes()).decode()
    command = ["python3", "-B", "-c", f"import base64; exec(compile(base64.b64decode('{adapter}'), 'adapter.py', 'exec'))"]
    proxy = container("automation-adapter", PYTHON, command,
                      {"OLLAMA_UPSTREAM": "http://ollama.ollama.svc.cluster.local:11434"})
    proxy["restartPolicy"] = "Always"
    proxy["startupProbe"] = {"httpGet": {"path": "/healthz", "port": 11435},
                             "periodSeconds": 2, "failureThreshold": 30}
    fault_proxy = container("fallback-adapter", PYTHON, command,
                            {"OLLAMA_UPSTREAM": "http://ollama.ollama.svc.cluster.local:11434",
                             "PRIMARY_MODEL": "canary-missing-model", "PORT": "11436"})
    fault_proxy["restartPolicy"] = "Always"
    fault_proxy["startupProbe"] = {"httpGet": {"path": "/healthz", "port": 11436},
                                   "periodSeconds": 2, "failureThreshold": 30}
    bastion_image = yaml.safe_load((ROOT / "bastioncam/deployment-bastioncam.yaml").read_text())["spec"]["template"]["spec"]["containers"][0]["image"]
    bastion = container("bastioncam", bastion_image,
                        ["python", "-B", "-c", (SOURCE / "canary_bastioncam.py").read_text()])
    karakeep_image = yaml.safe_load((ROOT / "karakeep/deployment-karakeep.yaml").read_text())["spec"]["template"]["spec"]["containers"][0]["image"]
    env = yaml.safe_load((ROOT / "karakeep/config-map-karakeep-env.yaml").read_text())["data"]
    keys = {k: str(v) for k, v in env.items() if k.startswith(("INFERENCE_", "EMBEDDING_", "OLLAMA_"))}
    # Use a generated synthetic fixture supplied by the caller; never production assets.
    parser_image = ROOT / "tools/ollama/canary-vision.png"
    keys.update(DATA_DIR="/tmp/karakeep", OLLAMA_BASE_URL="http://127.0.0.1:11435",
                CANARY_IMAGE=base64.b64encode(parser_image.read_bytes()).decode())
    karakeep = container("karakeep", karakeep_image,
                         ["node", "--input-type=module", "-e", (SOURCE / "canary_karakeep.mjs").read_text()], keys)
    karakeep["workingDir"] = "/app/apps/workers"
    script = yaml.safe_load((ROOT / "metrics/config-map-logs-check-scripts.yaml").read_text())["data"]["logs-check.py"]
    logs = container("logs-check", PYTHON,
                     ["python3", "-B", "-c", (SOURCE / "canary_logs_check.py").read_text()],
                     {"LOGS_CHECK_SOURCE": script, "OLLAMA_BASE_URL": "http://127.0.0.1:11435",
                      "OLLAMA_MODEL": "qwen3.5:4b", "OLLAMA_BATCH_MODEL": "qwen3.5:4b"})
    fallback = container("fallback-check", PYTHON, ["python3", "-B", "-c", '''
import json, urllib.request
payload = {"model":"canary-missing-model", "prompt":"Return JSON with summary: The canary verified fallback after a missing model.", "format":{"type":"object","properties":{"summary":{"type":"string"}},"required":["summary"]}, "stream":False, "options":{"num_ctx":8192,"num_predict":400}, "keep_alive":0}
req = urllib.request.Request("http://127.0.0.1:11436/api/generate",data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"})
with urllib.request.urlopen(req,timeout=300) as response: data=json.load(response)
value=json.loads(data["response"])
assert data["model"]=="gpt-oss:20b" and isinstance(value["summary"],str) and value["summary"].strip()
print(json.dumps({"canary":"fallback", "ok":True, "model":data["model"], "structured":value}))
'''])
    pod = {"automountServiceAccountToken": False, "enableServiceLinks": False,
           "restartPolicy": "Never", "securityContext": {"runAsNonRoot": True,
           "runAsUser": 65532, "runAsGroup": 65532, "fsGroup": 65532,
           "seccompProfile": {"type": "RuntimeDefault"}},
           "initContainers": [proxy, fault_proxy, bastion, karakeep, logs],
           "containers": [fallback], "volumes": [{"name": "tmp", "emptyDir": {"sizeLimit": "64Mi"}}]}
    if args.only == "logs":
        pod["initContainers"] = [proxy]
        pod["containers"] = [logs]
    elif args.only == "fallback":
        pod["initContainers"] = [fault_proxy]
    job = {"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": args.name, "namespace": "monitoring"},
           "spec": {"backoffLimit": 0, "activeDeadlineSeconds": 1800, "ttlSecondsAfterFinished": 600,
                    "template": {"metadata": {"labels": {"app": "logs-check", "purpose": "model-canary"}}, "spec": pod}}}
    args.out.write_text(json.dumps(job, indent=2))
    print("Rendered isolated canary Job:", args.out)


if __name__ == "__main__":
    main()
