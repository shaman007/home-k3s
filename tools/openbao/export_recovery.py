#!/usr/bin/env python3
"""Export all KV versions plus a complete Raft snapshot as owner-only JSON text.

Run with bao-desktop admin -- python3 ... --output /absolute/recovery/file.json.
The owner encrypts this file with GPG. Raft restore additionally requires the
matching independent unseal keys; these are not recoverable through the API.
"""

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess  # nosec B404
import sys


def command(*args):
    """Use the installed CLI; keep every response and error out of terminal logs."""
    executable = shutil.which("vault", path="/usr/local/bin:/usr/bin:/bin")
    if not executable:
        raise RuntimeError("vault CLI unavailable")
    result = subprocess.run(  # nosec B603
        [executable, *args], capture_output=True, check=False, timeout=180, shell=False
    )
    if result.returncode:
        raise RuntimeError("OpenBao export request failed; output withheld")
    return result.stdout


def document(*args):
    """Decode one successful logical API response without logging its contents."""
    split = 2 if args[0] == "secrets" else 1
    return json.loads(command(*args[:split], "-format=json", *args[split:]))


def kv_export(mount, version):
    """Include available historical versions and deleted-version metadata."""
    entries = {}
    pending = [""]
    while pending:
        prefix = pending.pop()
        listing = mount + ("metadata/" if version == "2" else "") + prefix
        # Listing an empty mount returns 404; use CLI output to distinguish it
        # from denied access, so permission failures never produce a partial dump.
        executable = shutil.which("vault", path="/usr/local/bin:/usr/bin:/bin")
        result = subprocess.run(  # nosec B603
            [executable, "list", "-format=json", listing],
            capture_output=True, check=False, timeout=30, shell=False,
        )
        if result.returncode:
            if result.returncode == 2 and b"No value found at" in result.stderr:
                continue
            raise RuntimeError("KV traversal failed; output withheld")
        for key in json.loads(result.stdout):
            relative = prefix + key
            if key.endswith("/"):
                pending.append(relative)
            elif version == "2":
                metadata = document("read", mount + "metadata/" + relative)["data"]
                versions = {}
                for number, state in metadata.get("versions", {}).items():
                    if not state.get("destroyed") and not state.get("deletion_time"):
                        versions[number] = document(
                            "read", mount + "data/" + relative, "version=" + number
                        )["data"]
                entries[relative] = {"metadata": metadata, "versions": versions}
            else:
                entries[relative] = document("read", mount + relative)["data"]
    return entries


def collect():
    """A complete Raft snapshot preserves non-KV engines, policies and auth state."""
    mounts = document("secrets", "list", "-detailed")
    kv = {}
    for mount, config in mounts.items():
        if config["type"] == "kv":
            version = config.get("options", {}).get("version", "1")
            kv[mount] = {"version": version, "entries": kv_export(mount, version)}
    # /dev/stdout keeps the binary snapshot in this process's captured pipe.
    snapshot = command("operator", "raft", "snapshot", "save", "/dev/stdout")
    if not snapshot.startswith(b"\x1f\x8b"):
        raise RuntimeError("Unexpected Raft snapshot format")
    return {
        "format": "openbao-recovery-v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "restore_notes": [
            "KV is readable JSON, including all available non-deleted versions.",
            "Raft snapshot is base64 text; it includes full persisted server state.",
            "KV traversal and Raft snapshot are separate reads, not one atomic view.",
            "Raft restore requires matching independent unseal keys and server configuration.",
            "This file contains plaintext secrets; owner must GPG-encrypt before Git publication.",
        ],
        "mounts": mounts,
        "kv": kv,
        "raft_snapshot_sha256": hashlib.sha256(snapshot).hexdigest(),
        "raft_snapshot_base64": base64.b64encode(snapshot).decode("ascii"),
    }


def save(path, data):
    """Refuse existing paths, write privately, then verify every byte by read-back."""
    path = Path(path)
    if not path.is_absolute():
        raise ValueError("An absolute output path is required")
    if path.resolve().is_relative_to(Path(__file__).resolve().parents[2]):
        raise ValueError("Export must stay outside home-k3s")
    payload = (json.dumps(data, indent=2, sort_keys=True) + "\n").encode()
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    if path.read_bytes() != payload:
        raise RuntimeError("Export read-back failed")
    snapshot = base64.b64decode(json.loads(payload)["raft_snapshot_base64"], validate=True)
    if hashlib.sha256(snapshot).hexdigest() != data["raft_snapshot_sha256"]:
        raise RuntimeError("Snapshot checksum mismatch")


def main():
    """Collect and verify the recovery archive without printing its contents."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    try:
        data = collect()
        save(args.output, data)
    except (RuntimeError, ValueError, OSError, KeyError, subprocess.SubprocessError):
        print("OpenBao export failed; sensitive output withheld", file=sys.stderr)
        return 1
    print("Complete Raft snapshot and KV text export saved mode 0600; read-back verified")
    return 0


if __name__ == "__main__":
    sys.exit(main())
