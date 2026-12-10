#!/usr/bin/env python3
"""Create an application volume key once and export it for owner-managed GPG recovery.

Run with bao-desktop admin -- python3 ... . Credentials stay in the existing
OpenBao token helper. No secret is passed in argv or printed, including errors.
"""

import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess  # nosec B404

KV_PATH = "kv/mail-storage"
KV_PATHS = {"mail": KV_PATH, "nextcloud": "kv/nextcloud-storage"}


def vault(*args, payload=None):
    """Use a trusted CLI and capture all potentially sensitive output."""
    executable = shutil.which("vault", path="/usr/local/bin:/usr/bin:/bin")
    if not executable:
        raise RuntimeError("Install the vault CLI first")
    result = subprocess.run(  # nosec B603
        [executable, *args], input=payload, capture_output=True,
        check=False, timeout=30, shell=False,
    )
    return result


def read_key(kv_path=KV_PATH):
    """Distinguish a missing key from denied access; never replace an existing key."""
    result = vault("kv", "get", "-format=json", kv_path)
    if result.returncode:
        if result.returncode == 2 and b"No value found at" in result.stderr:
            return None
        raise RuntimeError("Cannot read application storage key; CLI output withheld")
    data = json.loads(result.stdout)["data"]["data"]
    if set(data) != {"passphrase"} or not isinstance(data["passphrase"], str):
        raise RuntimeError("Unexpected application storage key schema")
    if len(data["passphrase"]) < 64:
        raise RuntimeError("Application storage passphrase is unexpectedly short")
    return data


def export_new(path, data):
    """Write owner-only plaintext only to an explicitly chosen recovery location."""
    path = Path(path)
    if not path.is_absolute():
        raise ValueError("Export path must be absolute")
    root = Path(__file__).resolve().parents[2]
    if path.resolve().is_relative_to(root):
        raise ValueError("Recovery exports must stay outside home-k3s")
    # O_EXCL refuses existing files and symlinks. No implicit parent creation.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    if json.loads(path.read_text(encoding="utf-8")) != data:
        raise RuntimeError("Recovery export read-back failed")


def prepare(path, create=False, kv_path=KV_PATH):
    """Preserve the recoverable key before CAS-protected initialization."""
    data = read_key(kv_path)
    new = data is None
    if new and not create:
        raise RuntimeError("Key does not exist; initialization requires --create")
    if new:
        data = {"passphrase": secrets.token_hex(64)}
    export_new(path, data)
    if new:
        result = vault("kv", "put", "-cas=0", "-format=json", kv_path, "-",
                       payload=json.dumps(data).encode())
        if result.returncode:
            raise RuntimeError("Key creation failed; export retained; do not use it until reconciled")
    if read_key(kv_path) != data:
        raise RuntimeError("OpenBao read-back mismatch; export retained for investigation")
    print("Application storage key and owner-only recovery export verified; no secret printed")


def main():
    """Require an explicit path and separate initialization intent."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--application", choices=tuple(KV_PATHS), default="mail")
    parser.add_argument("--export", required=True, help="Absolute new plaintext JSON recovery file")
    parser.add_argument("--create", action="store_true", help="Initialize only if the KV path never existed")
    args = parser.parse_args()
    try:
        prepare(args.export, args.create, KV_PATHS[args.application])
    except (RuntimeError, ValueError, OSError, KeyError, subprocess.SubprocessError):
        parser.exit(1, "Storage key operation failed; details withheld. Check auth, path and existing KV metadata.\n")


if __name__ == "__main__":
    main()
