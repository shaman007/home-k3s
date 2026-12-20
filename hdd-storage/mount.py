"""Mount one existing encrypted HDD. No provisioning or automatic repair."""
import http.client
import json
import os
from pathlib import Path
import re
import ssl
import subprocess  # nosec B404
import time

WWID = "5000c50113fa0707"
PART = "41183ebc-8589-44ea-83ae-afcb19929477"
LUKS = "ab161f41-cafd-42ee-9363-151e27b369f5"
FS = "78ac8ecb-0874-4476-a89e-ea3482b90281"
NAME = "storage-0707"
ROOT = Path("/host")
POOL = Path("/target/pool")
MARKER = POOL / (".hdd-" + FS)
BAO = "openbao-api.int.andreybondarenko.com"


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def api(path, body=None, token=None):
    connection = http.client.HTTPSConnection(BAO, 8200, timeout=12,
                                             context=ssl.create_default_context(cafile="/scripts/openbao-root.cert"))
    try:
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Vault-Token"] = token
        connection.request("POST" if body else "GET", "/v1/" + path,
                           json.dumps(body) if body else None, headers)
        reply = connection.getresponse()
        require(reply.status == 200, f"OpenBao HTTP {reply.status}")
        return json.load(reply)
    finally:
        connection.close()


def key():
    login = api("auth/kubernetes/login", {"role": "hdd-storage",
                                         "jwt": Path("/auth/jwt").read_text().strip()})
    secret = api("kv/data/hdd-storage/" + WWID, token=login["auth"]["client_token"])
    data = secret["data"]["data"]["passphrase"]
    require(re.fullmatch("[0-9a-f]{128}", data), "unexpected key format")
    return data.encode("ascii")


def run(*args, payload=None):
    # No key or token in argv, logs, local files or subprocess environment.
    p = subprocess.run(args, input=payload, capture_output=True, timeout=120,
                       env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
    require(p.returncode == 0, f"{args[0]} {args[2:4]} failed ({p.returncode})")
    return p.stdout.decode()


def host(*args, payload=None):
    return run("/usr/sbin/chroot", "/host", *args, payload=payload)


def crypt(*args, payload=None):
    return host("/usr/bin/cryptsetup", *args, payload=payload).strip()


def setup():
    os.umask(0o077)
    for d in ("tmp", "run", "etc", "sys", "proc"):
        (ROOT / d).mkdir(exist_ok=True)
    for link, dest in (("lib", "usr/lib"), ("lib64", "usr/lib"),
                       ("bin", "usr/bin"), ("sbin", "usr/bin")):
        if not (ROOT / link).is_symlink():
            (ROOT / link).symlink_to(dest)
    for d in ("proc", "sys"):
        if not (ROOT / d).is_mount():
            run("/bin/mount", "-o", "bind", "/" + d, str(ROOT / d))
    require("btrfs" in Path("/proc/filesystems").read_text().split(), "missing btrfs module")


def disk():
    dev = (ROOT / "dev/disk/by-id" / ("wwn-0x" + WWID)).resolve(strict=True)
    require(dev.parent == ROOT / "dev" and dev.is_block_device(), "bad WWN link")
    sys = Path("/sys/class/block") / dev.name
    require((sys / "device/wwid").read_text().strip() == "naa." + WWID, "WWID mismatch")
    require((sys / "size").read_text().strip() == "46875541504", "size mismatch")
    return dev


def partition():
    dev = disk()
    part = (ROOT / "dev/disk/by-partuuid" / PART).resolve(strict=True)
    require(part.is_block_device() and part.parent == dev.parent, "invalid partition")
    sys = (Path("/sys/class/block") / part.name).resolve()
    require(sys.parent.name == dev.name and (sys / "partition").read_text().strip() == "1",
            "partition on wrong disk")
    return "/dev/" + part.name


def mapper():
    part = partition()
    require(crypt("luksUUID", part) == LUKS, "unexpected LUKS UUID")
    link = ROOT / "dev/mapper" / NAME
    if not link.exists():
        crypt("open", "--type", "luks2", "--key-file", "-", part, NAME, payload=key())
    device = link.resolve(strict=True)
    require(device.is_block_device() and re.fullmatch("dm-[0-9]+", device.name),
            "invalid mapper link")
    system = Path("/sys/block") / device.name
    require((system / "dm/uuid").read_text().strip() ==
            "CRYPT-LUKS2-" + LUKS.replace("-", "") + "-" + NAME, "wrong mapping")
    require([p.name for p in (system / "slaves").iterdir()] == [Path(part).name],
            "wrong backing device")
    return device


def verified_fs(device):
    info = host("/usr/local/bin/btrfs", "inspect-internal", "dump-super", "/dev/" + device.name)
    require(re.search(r"^fsid\s+" + FS + r"\s*$", info, re.M), "Btrfs UUID mismatch")
    require(re.search(r"^num_devices\s+1\s*$", info, re.M), "expected single device")


def mounted(device):
    entries = [line.split(" - ", 1)[1].split() for line in
               Path("/proc/self/mountinfo").read_text().splitlines()
               if line.split()[4] == str(POOL)]
    if not entries:
        return False
    require(len(entries) == 1 and entries[0][0] == "btrfs", "unexpected mount")
    require(Path("/sys/fs/btrfs", FS, "devices", device.name).exists(), "wrong Btrfs device")
    require(Path(entries[0][1]).name in (device.name, NAME), "unexpected mount source")
    return True


def mount(device):
    if not mounted(device):
        POOL.mkdir(mode=0o755, exist_ok=True)
        require(not POOL.is_symlink() and not any(POOL.iterdir()), "target not empty")
        verified_fs(device)
        run("/bin/mount", "-t", "btrfs", "-o",
            "rw,noatime,nodev,nosuid,noexec,space_cache=v2", str(device), str(POOL))
        require(mounted(device), "mount not visible")


def main():
    healthy = False
    while True:
        try:
            setup()
            device = mapper()
            mount(device)
            require(MARKER.read_text().strip() == FS, "missing volume marker")
            require((POOL / "data").is_dir(), "missing data directory")
            if not healthy:
                print("Verified encrypted Btrfs volume", FS, flush=True)
            healthy = True
        except Exception as exc:
            healthy = False
            print("Storage unavailable:", str(exc) if isinstance(exc, RuntimeError)
                  else type(exc).__name__, flush=True)
        time.sleep(60 if healthy else 15)


if __name__ == "__main__":
    main()
