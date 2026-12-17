#!/usr/bin/env python3
"""Enable persistent LUKS discards and verify trim on the selected application PVCs.

Default mode only inspects. --enable performs online header/mapping refresh and
trim; it requires authorization. The existing CSI Secret supplies the passphrase
only through bounded stdin; keys never enter argv, the global environment, files
or diagnostic output.
"""

import argparse
import base64
import json
import os
from pathlib import Path
import pwd
import re
import subprocess  # nosec B404

CLAIMS = ("mail-encrypted", "queue-encrypted", "rspamd-encrypted", "valkey-mail-encrypted")
PROFILES = {
    "mail": {
        "namespace": "mail",
        "claims": CLAIMS,
        "csi_resource": "mail-storage-encryption",
        "kv_path": "kv/mail-storage",
    },
    "nextcloud": {
        "namespace": "nextcloud",
        "claims": (
            "nextcloud-encrypted",
            "mariadb-nextcloud-encrypted",
            "valkey-nextcloud-encrypted",
        ),
        "csi_resource": "nextcloud-storage-encryption",
        "kv_path": "kv/nextcloud-storage",
    },
}
HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)


def trusted_client(name):
    """Select an installed client without consulting the caller's HOME or PATH."""
    if name == "kubectl":
        paths = (
            HOME / "bin/kubectl",
            HOME / ".local/bin/kubectl",
            Path("/usr/bin/kubectl"),
            Path("/bin/kubectl"),
        )
    elif name == "vault":
        paths = (Path("/usr/local/bin/vault"), Path("/usr/bin/vault"), Path("/bin/vault"))
    else:
        raise ValueError("Unsupported storage client")
    for path in paths:
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    raise RuntimeError(f"{name} CLI is required")


def run(*args, payload=None):
    """Use explicit CLI arguments, suppressing potentially sensitive error output."""
    result = subprocess.run(  # nosec B603
        [trusted_client("kubectl"), *args],
        input=payload,
        capture_output=True,
        timeout=120,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(
            f"CLI operation {args[0]} failed with exit {result.returncode}; output withheld"
        )
    return result.stdout


def get(kind, name, namespace):
    """Read a single scoped Kubernetes object into the consumer."""
    return json.loads(run("get", kind, name, "-n", namespace, "-o", "json"))


def validate(pvc, volume, backup, profile="mail"):
    """Fail closed before using a key or changing a mapper outside the exact scope."""
    scope = PROFILES[profile]
    meta = pvc["metadata"]
    if meta.get("namespace") != scope["namespace"] or meta["name"] not in scope["claims"]:
        raise ValueError("Not an authorized encrypted application claim")
    if pvc["spec"]["volumeName"] != volume["metadata"]["name"]:
        raise ValueError("PVC and Longhorn volume disagree")
    if not volume["spec"].get("encrypted"):
        raise ValueError("Refusing an unencrypted volume")
    status = volume["status"]
    if status.get("state") != "attached" or status.get("robustness") != "healthy":
        raise ValueError("Volume must be attached and healthy")
    if backup["metadata"]["name"] != status.get("lastBackup"):
        raise ValueError("Unexpected backup identity")
    if backup["status"].get("state") != "Completed" or backup["status"].get("error"):
        raise ValueError("A completed backup is required")
    if backup["metadata"].get("labels", {}).get("backup-volume") != volume["metadata"]["name"]:
        raise ValueError("Backup belongs to another volume")


def crypto(pod, *args, key=None):
    """Use matching host mount/IPC namespaces and bounded key input when needed."""
    cli = ["exec"]
    if key is not None:
        cli.append("-i")
        args = (*args, "--keyfile-size", str(len(key)))
    cli += [
        pod,
        "-n",
        "longhorn-system",
        "-c",
        "longhorn-csi-plugin",
        "--",
        "nsenter",
        "--mount=/host/proc/1/ns/mnt",
        "--ipc=/host/proc/1/ns/ipc",
        "--",
        "/sbin/cryptsetup",
        *args,
    ]
    return run(*cli, payload=key)


def trim(volume):
    """Use the owning manager's self-PodIP API, without weakening NetworkPolicies."""
    node = get("volumes.longhorn.io", volume, "longhorn-system")["spec"]["nodeID"]
    managers = json.loads(
        run(
            "get",
            "pods",
            "-n",
            "longhorn-system",
            "-l",
            "app=longhorn-manager",
            "--field-selector",
            "spec.nodeName=" + node,
            "-o",
            "json",
        )
    )
    if len(managers["items"]) != 1:
        raise RuntimeError("Cannot identify exactly one owning Longhorn manager")
    manager = managers["items"][0]
    pod = manager["metadata"]["name"]
    address = manager["status"]["podIP"]
    if ":" in address:
        address = "[" + address + "]"
    run(
        "exec",
        pod,
        "-n",
        "longhorn-system",
        "-c",
        "longhorn-manager",
        "--",
        "/usr/bin/curl",
        "--fail",
        "--silent",
        "--show-error",
        "--max-time",
        "60",
        "--request",
        "POST",
        "--header",
        "Content-Type: application/json",
        "--data",
        "{}",
        "http://" + address + ":9500/v1/volumes/" + volume + "?action=trimFilesystem",
    )


def passphrase(scope, source):
    """Fetch only for this consumer; OpenBao mode avoids administrative K8s Secret reads."""
    if source == "kubernetes":
        secret = get("secret", scope["csi_resource"], scope["namespace"])
        return base64.b64decode(secret["data"]["CRYPTO_KEY_VALUE"], validate=True)
    if source != "openbao":
        raise ValueError("Unsupported key source")
    if scope["kv_path"] not in {profile["kv_path"] for profile in PROFILES.values()}:
        raise ValueError("Unsupported storage path")
    result = subprocess.run(  # nosec B603
        [trusted_client("vault"), "kv", "get", "-format=json", scope["kv_path"]],
        capture_output=True,
        check=False,
        timeout=30,
    )
    if result.returncode:
        raise RuntimeError("OpenBao read failed; verify the scoped administrative session")
    key = json.loads(result.stdout)["data"]["data"]["passphrase"]
    if not isinstance(key, str) or len(key) < 64:
        raise ValueError("Unexpected storage passphrase format")
    return key.encode()


def validated_targets(application):
    """Validate all volumes before reading any key or changing a mapper."""
    plugins = json.loads(
        run(
            "get",
            "pods",
            "-n",
            "longhorn-system",
            "-l",
            "app=longhorn-csi-plugin",
            "-o",
            "json",
        )
    )
    nodes = {p["spec"]["nodeName"]: p["metadata"]["name"] for p in plugins["items"]}
    scope = PROFILES[application]
    targets = []
    for name in scope["claims"]:
        pvc = get("pvc", name, scope["namespace"])
        volume = get("volumes.longhorn.io", pvc["spec"]["volumeName"], "longhorn-system")
        backup = get("backups.longhorn.io", volume["status"]["lastBackup"], "longhorn-system")
        validate(pvc, volume, backup, application)
        targets.append((name, volume["metadata"]["name"], nodes[volume["spec"]["nodeID"]]))
    return targets


def main():
    """Inspect validated claims and change discard flags only on explicit request."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--application", choices=tuple(PROFILES), default="mail")
    parser.add_argument("--key-source", choices=("kubernetes", "openbao"), default="kubernetes")
    parser.add_argument("--enable", action="store_true")
    args = parser.parse_args()
    # Select a trusted profile before constructing any Kubernetes or Vault arguments.
    application = next(name for name in PROFILES if name == args.application)
    scope = PROFILES[application]
    targets = validated_targets(application)
    key = None
    if args.enable:
        key = passphrase(scope, args.key_source)
    for claim, volume, pod in targets:
        status = crypto(pod, "status", volume).decode()
        device = re.search(r"^\s*device:\s+(/dev/\S+)$", status, re.MULTILINE)
        if not device:
            raise RuntimeError("Cannot identify the active encrypted device")
        if args.enable:
            crypto(
                pod,
                "--allow-discards",
                "--persistent",
                "refresh",
                volume,
                "--key-file",
                "-",
                key=key,
            )
            status = crypto(pod, "status", volume).decode()
        metadata = json.loads(crypto(pod, "luksDump", "--dump-json-metadata", device.group(1)))
        persistent = "allow-discards" in metadata.get("config", {}).get("flags", [])
        active = bool(re.search(r"^\s*flags:.*\bdiscards\b", status, re.MULTILINE))
        if args.enable:
            if not (persistent and active):
                raise RuntimeError("Discard flags were not persisted and activated")
            trim(volume)
        print(
            json.dumps(
                {
                    "claim": claim,
                    "active_discards": active,
                    "persistent_discards": persistent,
                    "trim_performed": args.enable,
                    "trim_succeeded": True if args.enable else None,
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
    except Exception:
        raise SystemExit(
            "Application trim operation failed; sensitive output withheld"
        ) from None
