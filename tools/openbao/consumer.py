"""Scoped recovery consumers: encrypted archives and memory-only credentials."""

import argparse
import base64
import contextlib
import json
import os
import pathlib
import pwd
import re
import select
import shutil
import ssl
import subprocess  # nosec B404
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from recovery import RecoveryError, recover_kv, supplemental_secrets

ROOT = pathlib.Path(__file__).resolve().parents[2]
RECOVERY = pathlib.Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local/state/openbao-recovery"
KEYS = pathlib.Path(pwd.getpwuid(os.getuid()).pw_dir) / ".config/talos-backup"
IDENTITY = KEYS / "age-mlkem-20270101.key"
RECIPIENT = KEYS / "age-mlkem-20270101.recipient"
LEGACY = KEYS / "age-key.txt"
INITIAL = RECOVERY / "openbao-new-initialization-2026-11-16.json.age"
MIRROR = RECOVERY / "kubernetes-secrets-2026-11-16.age"
CA = RECOVERY / "openbao-backend-ca.crt"


def trusted_executable(name):
    """Resolve only the recovery tool allowlist in trusted user and system directories."""
    if name not in {"age", "kubectl", "vault", "tofu"}:
        raise RecoveryError("Unexpected recovery executable")
    paths = [
        str(pathlib.Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local/bin"),
        str(pathlib.Path(pwd.getpwuid(os.getuid()).pw_dir) / "bin"),
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    executable = shutil.which(name, path=os.pathsep.join(paths))
    if not executable:
        raise RecoveryError("Required recovery executable is unavailable")
    return executable


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never forward recovery credentials to a redirect destination."""

    def redirect_request(self, *_args, **_kwargs):
        """Reject redirect responses instead of forwarding the request."""
        return None


def https_open(request, *, timeout):
    """Require HTTPS and verified TLS for every credential-bearing recovery request."""
    url = urllib.parse.urlsplit(request.full_url)
    if url.scheme != "https" or not url.hostname or url.username or url.password:
        raise RecoveryError("Recovery HTTP requests require an HTTPS service URL")
    return urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout)


def command(args, *, data=None, env=None, allowed=(0,)):
    """Capture output; never forward secret-bearing CLI stdout or stderr."""
    executable = trusted_executable(args[0])
    # Allowlisted executable, explicit argv, no shell and a finite deadline.
    # nosemgrep: subprocess-injection
    result = subprocess.run(  # nosec B603
        # Callers supply explicit argv; credentials use stdin or the consumer environment.
        [executable, *args[1:]],
        input=data,
        capture_output=True,
        env=env,
        check=False,
        timeout=300,
        shell=False,
    )
    if result.returncode not in allowed:
        raise RecoveryError(
            f"{args[0]} operation failed (exit {result.returncode}); output withheld"
        )
    return result


def decrypt(path):
    """Decode an explicitly authorized encrypted archive only in memory."""
    migrated = path.parent / "hybrid" / path.name
    if migrated.is_file():
        path = migrated
    with path.open("rb") as stream:
        legacy = stream.read(64).startswith(b"age-encryption.org/v1\n-> X25519 ")
    identity = LEGACY if legacy and path != migrated else IDENTITY
    return json.loads(command(["age", "-d", "-i", str(identity), str(path)]).stdout)


def encrypt_bytes(path, data):
    """Require one hybrid recipient and verify before exclusive creation."""
    recipient = RECIPIENT.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"age1pq1[a-z0-9]+", recipient):
        raise RecoveryError("Expected one hybrid age recipient")
    ciphertext = command(["age", "-r", recipient], data=data).stdout
    if command(["age", "-d", "-i", str(IDENTITY)], data=ciphertext).stdout != data:
        raise RecoveryError("Encrypted archive verification failed")
    with path.open("xb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(ciphertext)


def encrypt_new(path, document):
    """Never overwrite original recovery material or create plaintext files."""
    if path.exists():
        raise RecoveryError("Refusing to overwrite the initialization archive")
    encrypt_bytes(path, json.dumps(document).encode())


def kube(resource, namespace, name):
    """Read one selected resource into the authorized consumer."""
    return json.loads(
        command(["kubectl", "get", resource, name, "-n", namespace, "-o", "json"]).stdout
    )


def public_ca_certificate(encoded_ca):
    """Accept only public PEM certificates, excluding private keys and other bundle data."""
    try:
        certificate = base64.b64decode(encoded_ca, validate=True)
        text = certificate.decode("ascii")
        if not re.fullmatch(
            r"(?:-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\s]+"
            r"-----END CERTIFICATE-----\s*)+",
            text,
        ):
            raise ValueError("Not a public certificate chain")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cadata=text)
    except (ValueError, UnicodeError, ssl.SSLError):
        raise RecoveryError("CA field must contain public PEM certificates only") from None
    return certificate


@contextlib.contextmanager
def pod_connection(pod):
    """Verify ownership of a random pod-specific forward before sending a key."""
    if not re.fullmatch(r"openbao-20261116-[0-2]", pod):
        raise RecoveryError("Unexpected recovery pod identity")
    # Only the public CA certificate is persisted for TLS validation, never tls.key.
    tls_bundle = kube("secret", "openbao", "openbao-server-letsencrypt-tls")
    public_certificate = public_ca_certificate(tls_bundle["data"]["ca.crt"])
    # Reviewed CodeQL exception: public trust anchor, not a credential or private key.
    CA.write_bytes(public_certificate)
    CA.chmod(0o600)
    # Fixed port-forward argv with a generation-scoped pod name and a trusted executable.
    forward = subprocess.Popen(  # nosec B603
        # Fixed port-forward argv and an executable resolved outside environment PATH.
        # nosemgrep: dangerous-subprocess-use-tainted-env-args
        [
            trusted_executable("kubectl"),
            "port-forward",
            "-n",
            "openbao",
            "pod/" + pod,
            ":8200",
            "--address",
            "127.0.0.1",
        ],
        shell=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        if not select.select([forward.stdout], [], [], 20)[0]:
            raise RecoveryError("Owned port-forward did not start")
        line = forward.stdout.readline()
        match = re.fullmatch(r"Forwarding from 127\.0\.0\.1:(\d+) -> 8200\n", line)
        if not match or forward.poll() is not None:
            raise RecoveryError("Could not verify ownership of pod forwarding")
        # Drain routine connection messages so a long apply cannot fill the pipe.
        threading.Thread(target=lambda: list(forward.stdout), daemon=True).start()
        env = os.environ.copy()
        for key in list(env):
            if key.startswith(("VAULT_", "BAO_", "TF_VAR_", "TF_LOG")):
                env.pop(key, None)
        env.update(
            {
                "VAULT_ADDR": "https://127.0.0.1:" + match.group(1),
                "VAULT_CACERT": str(CA),
                "VAULT_TLS_SERVER_NAME": "openbao-api.int.andreybondarenko.com",
                # deliberately clear inherited authentication
                "VAULT_TOKEN": "",  # nosec B105
            }
        )
        yield env
    finally:
        forward.terminate()
        try:
            forward.wait(timeout=5)
        except subprocess.TimeoutExpired:
            forward.kill()
            forward.wait()


def vault(env, verb, path, data=None):
    """Use the installed CLI with JSON stdin, never secret values in argv."""
    args = ["vault", verb, "-format=json", path]
    if data is not None:
        args.append("-")
    result = command(args, data=json.dumps(data).encode() if data is not None else None, env=env)
    return json.loads(result.stdout) if result.stdout.strip() else {}


def keycloak_client():
    """Read the surviving OIDC client with scoped Keycloak admin credentials."""
    secret = kube("secret", "keycloak", "keycloak-admin")["data"]
    credentials = {key: base64.b64decode(secret[key]).decode() for key in ("username", "password")}
    base = "https://sso.andreybondarenko.com"
    body = urllib.parse.urlencode(
        {"client_id": "admin-cli", "grant_type": "password", **credentials}
    ).encode()
    request = urllib.request.Request(
        base + "/realms/master/protocol/openid-connect/token", data=body
    )
    with https_open(request, timeout=20) as response:
        token = json.load(response)["access_token"]

    def read(path):
        request = urllib.request.Request(
            base + "/admin/realms/master/" + path, headers={"Authorization": "Bearer " + token}
        )
        with https_open(request, timeout=20) as response:
            return json.load(response)

    clients = read("clients?clientId=openbao")
    if len(clients) != 1 or not clients[0].get("enabled"):
        raise RecoveryError("Expected one enabled existing OpenBao OIDC client")
    client = clients[0]
    client_secret = read("clients/" + client["id"] + "/client-secret")["value"]
    contract = {
        key: client.get(key)
        for key in (
            "clientId",
            "redirectUris",
            "protocolMappers",
            "publicClient",
            "standardFlowEnabled",
            "directAccessGrantsEnabled",
        )
    }
    return contract, client_secret


def await_unsealed(env):
    """Raft join/unseal can complete asynchronously after the write response."""
    for _ in range(30):
        result = command(["vault", "status", "-format=json"], env=env, allowed=(0, 2))
        if json.loads(result.stdout).get("sealed") is False:
            return True
        time.sleep(1)
    return False


def initialize(pod):
    """Initialize only a verified new, previously uninitialized recovery server."""
    if (
        not pod.startswith("openbao-20261116-")
        or INITIAL.exists()
        or (RECOVERY / "hybrid" / INITIAL.name).exists()
    ):
        raise RecoveryError("Initialization requires a new recovery pod and absent archive")
    with pod_connection(pod) as env:
        result = command(["vault", "status", "-format=json"], env=env, allowed=(0, 2))
        if json.loads(result.stdout)["initialized"]:
            raise RecoveryError("Refusing to initialize an existing server")
        material = json.loads(
            command(
                ["vault", "operator", "init", "-format=json", "-key-shares=1", "-key-threshold=1"],
                env=env,
            ).stdout
        )
        encrypt_new(INITIAL, material)
        vault(env, "write", "sys/unseal", {"key": material["unseal_keys_b64"][0]})
        if not await_unsealed(env):
            raise RecoveryError("New server did not unseal with its verified archived key")
        print(
            json.dumps(
                {
                    "pod": pod,
                    "initialized": True,
                    "unsealed": True,
                    "encrypted_archive_verified": True,
                }
            )
        )


def unseal(pods):
    """Use only the new generation's matching encrypted unseal material."""
    material = decrypt(INITIAL)
    for pod in pods:
        if not pod.startswith("openbao-20261116-"):
            raise RecoveryError("Unseal restricted to the new recovery generation")
        with pod_connection(pod) as env:
            vault(env, "write", "sys/unseal", {"key": material["unseal_keys_b64"][0]})
            if not await_unsealed(env):
                raise RecoveryError("New replica unseal did not complete")
            print(json.dumps({"pod": pod, "unsealed": True}), flush=True)


def configure(pod):
    """Apply reviewed IaC with an ephemeral/write-only OIDC client secret."""
    material = decrypt(INITIAL)
    contract, oidc_secret = keycloak_client()
    (ROOT / "terraform/openbao/keycloak-client.json").write_text(
        json.dumps(contract, indent=2) + "\n"
    )
    with pod_connection(pod) as env:
        env.update(
            {
                "VAULT_TOKEN": material["root_token"],
                "TF_VAR_openbao_address": env["VAULT_ADDR"],
                "TF_VAR_openbao_ca_cert_file": str(CA),
                "TF_VAR_openbao_tls_server_name": env["VAULT_TLS_SERVER_NAME"],
                "TF_VAR_oidc_client_secret": oidc_secret,
            }
        )
        directory = RECOVERY / "tofu"
        directory.mkdir(mode=0o700, exist_ok=True)
        state, plan = directory / "terraform.tfstate", directory / "rebuild.tfplan"
        command(
            [
                "tofu",
                "-chdir=" + str(ROOT / "terraform/openbao"),
                "init",
                "-input=false",
                "-reconfigure",
                "-backend-config=path=" + str(state),
            ],
            env=env,
        )
        result = command(
            [
                "tofu",
                "-chdir=" + str(ROOT / "terraform/openbao"),
                "plan",
                "-input=false",
                "-no-color",
                "-state=" + str(state),
                "-out=" + str(plan),
            ],
            env=env,
        )
        (directory / "plan-summary.txt").write_bytes(result.stdout)
        document = json.loads(
            command(
                ["tofu", "-chdir=" + str(ROOT / "terraform/openbao"), "show", "-json", str(plan)],
                env=env,
            ).stdout
        )
        changes = document.get("resource_changes", [])
        if any("delete" in item["change"]["actions"] for item in changes):
            raise RecoveryError("Refusing a recovery plan containing destruction")
        if oidc_secret.encode() in plan.read_bytes() or oidc_secret in json.dumps(document):
            raise RecoveryError("OIDC secret detected in plan; application refused")
        command(
            [
                "tofu",
                "-chdir=" + str(ROOT / "terraform/openbao"),
                "apply",
                "-input=false",
                "-no-color",
                str(plan),
            ],
            env=env,
        )
        for path in (state, pathlib.Path(str(state) + ".backup")):
            if path.exists():
                path.chmod(0o600)
                if oidc_secret in path.read_text(encoding="utf-8") or material[
                    "root_token"
                ] in path.read_text(encoding="utf-8"):
                    raise RecoveryError("Credential detected in state")
        vault(
            env,
            "write",
            "kv/data/openbao/oidc",
            {
                "data": {
                    "client_id": "openbao",
                    "client_secret": oidc_secret,
                    "discovery_url": "https://sso.andreybondarenko.com/realms/master",
                }
            },
        )
        print(
            json.dumps(
                {
                    "iac_applied": True,
                    "resources_planned": len(changes),
                    # value-free verification flag
                    "secret_free_plan_and_state": True,  # nosec B105
                }
            )
        )


def restore_kv(pod):
    """Restore known fields, then compare exact read-back only in memory."""
    material = decrypt(INITIAL)
    values, _report = recover_kv(decrypt(MIRROR))
    with pod_connection(pod) as env:
        env["VAULT_TOKEN"] = material["root_token"]
        for path, fields in sorted(values.items()):
            quoted = urllib.parse.quote(path, safe="/")
            vault(env, "write", "kv/data/" + quoted, {"data": fields})
            if vault(env, "read", "kv/data/" + quoted)["data"]["data"] != fields:
                raise RecoveryError("KV read-back mismatch; values withheld")
        # Emit a literal outcome, never data derived from recovered Secret fields.
        print("KV restore and exact read-back completed")


def restore_supplemental(pod):
    """Preserve known unmapped application material without inventing old paths."""
    material = decrypt(INITIAL)
    values = supplemental_secrets(decrypt(MIRROR))
    with pod_connection(pod) as env:
        env["VAULT_TOKEN"] = material["root_token"]
        for path, fields in sorted(values.items()):
            vault(env, "write", "kv/data/" + path, {"data": fields})
            if vault(env, "read", "kv/data/" + path)["data"]["data"] != fields:
                raise RecoveryError("Supplemental read-back mismatch; values withheld")
    print(json.dumps({"supplemental_secrets_preserved_and_verified": len(values)}))


def snapshot(pod):
    """Encrypt a live Raft snapshot in memory, without a plaintext temp file."""
    material = decrypt(INITIAL)
    output = RECOVERY / "openbao-rebuilt-2026-11-16.snap.age"
    if output.exists():
        raise RecoveryError("Refusing to overwrite the rebuilt snapshot")
    with pod_connection(pod):
        # Connect using the validated public service name for TLS verification.
        request = urllib.request.Request(
            "https://openbao.int.andreybondarenko.com/v1/sys/storage/raft/snapshot",
            headers={"X-Vault-Token": material["root_token"]},
        )
        with https_open(request, timeout=60) as response:
            content = response.read()
        encrypt_bytes(output, content)
    print(
        json.dumps(
            {"rebuilt_raft_snapshot_encrypted_and_verified": True, "plaintext_persisted": False}
        )
    )


def main():
    """Run one explicitly selected recovery phase."""
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "phase",
        choices=(
            "keycloak-contract",
            "initialize",
            "unseal",
            "configure",
            "restore-kv",
            "restore-supplemental",
            "snapshot",
        ),
    )
    parser.add_argument("--pod", default="openbao-20261116-0")
    parser.add_argument("--pods", nargs="+")
    args = parser.parse_args()
    try:
        if args.phase == "keycloak-contract":
            contract, _ = keycloak_client()
            print(json.dumps(contract, indent=2))
        elif args.phase == "initialize":
            initialize(args.pod)
        elif args.phase == "unseal":
            unseal(args.pods or [args.pod])
        elif args.phase == "configure":
            configure(args.pod)
        elif args.phase == "restore-kv":
            restore_kv(args.pod)
        elif args.phase == "restore-supplemental":
            restore_supplemental(args.pod)
        elif args.phase == "snapshot":
            snapshot(args.pod)
    except (RecoveryError, urllib.error.URLError, KeyError):
        # Even a wrapped error must not forward secret-derived diagnostic text.
        print("Recovery consumer failed; secret-bearing details withheld", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
