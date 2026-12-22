"""Mount an existing two-device encrypted Btrfs filesystem. No provisioning or automatic repair."""
import http.client
import json
import os
from pathlib import Path
from typing import NamedTuple
import re
import ssl
import subprocess  # nosec B404
import time


class Member(NamedTuple):
    wwid: str
    part: str
    luks: str
    name: str
    devid: int


MEMBERS = (
    Member("5000c50113fa0707", "41183ebc-8589-44ea-83ae-afcb19929477",
           "ab161f41-cafd-42ee-9363-151e27b369f5", "storage-0707", 1),
    Member("5000c500facac61c", "fa91e0ce-b499-43e7-9181-f302d4b4f9c4",
           "e6b29bec-1ca2-4a5a-82d4-34e6727f8ce8", "storage-c61c", 2),
)
FS = "78ac8ecb-0874-4476-a89e-ea3482b90281"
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


def key(member):
    login = api("auth/kubernetes/login", {"role": "hdd-storage",
                                         "jwt": Path("/auth/jwt").read_text().strip()})
    secret = api("kv/data/hdd-storage/" + member.wwid, token=login["auth"]["client_token"])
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
    # Btrfs records /host/dev/dm-* from the mount namespace. Resolve those
    # paths inside the tools chroot as well, without mounting the host root.
    (ROOT / "host").mkdir(exist_ok=True)
    if not (ROOT / "host/dev").is_symlink():
        (ROOT / "host/dev").symlink_to("../dev")
    for d in ("proc", "sys"):
        if not (ROOT / d).is_mount():
            run("/bin/mount", "-o", "bind", "/" + d, str(ROOT / d))
    require("btrfs" in Path("/proc/filesystems").read_text().split(), "missing btrfs module")


def disk(member):
    dev = (ROOT / "dev/disk/by-id" / ("wwn-0x" + member.wwid)).resolve(strict=True)
    require(dev.parent == ROOT / "dev" and dev.is_block_device(), "bad WWN link")
    sys = Path("/sys/class/block") / dev.name
    require((sys / "device/wwid").read_text().strip() == "naa." + member.wwid, "WWID mismatch")
    require((sys / "size").read_text().strip() == "46875541504", "size mismatch")
    return dev


def partition(member):
    dev = disk(member)
    part = (ROOT / "dev/disk/by-partuuid" / member.part).resolve(strict=True)
    require(part.is_block_device() and part.parent == dev.parent, "invalid partition")
    sys = (Path("/sys/class/block") / part.name).resolve()
    require(sys.parent.name == dev.name and (sys / "partition").read_text().strip() == "1",
            "partition on wrong disk")
    return "/dev/" + part.name


def mapper(member):
    part = partition(member)
    require(crypt("luksUUID", part) == member.luks, "unexpected LUKS UUID")
    link = ROOT / "dev/mapper" / member.name
    if not link.exists():
        crypt("open", "--type", "luks2", "--key-file", "-", part, member.name, payload=key(member))
        for _ in range(50):
            if link.exists():
                break
            time.sleep(0.1)
    device = link.resolve(strict=True)
    require(device.is_block_device() and re.fullmatch("dm-[0-9]+", device.name),
            "invalid mapper link")
    system = Path("/sys/block") / device.name
    require((system / "dm/uuid").read_text().strip() ==
            "CRYPT-LUKS2-" + member.luks.replace("-", "") + "-" + member.name, "wrong mapping")
    require([p.name for p in (system / "slaves").iterdir()] == [Path(part).name],
            "wrong backing device")
    return device


def verified_fs(member, device):
    info = host("/usr/local/bin/btrfs", "inspect-internal", "dump-super", "/dev/" + device.name)
    require(re.search(r"^fsid\s+" + FS + r"\s*$", info, re.M), "Btrfs UUID mismatch")
    require(re.search(r"^num_devices\s+2\s*$", info, re.M), "expected two devices")
    require(re.search(rf"^dev_item\.devid\s+{member.devid}\s*$", info, re.M),
            "wrong Btrfs device ID")


def mounted(devices):
    entries = [line.split(" - ", 1)[1].split() for line in
               Path("/proc/self/mountinfo").read_text().splitlines()
               if line.split()[4] == str(POOL)]
    if not entries:
        return False
    require(len(entries) == 1 and entries[0][0] == "btrfs", "unexpected mount")
    names = {device.name for device in devices}
    require(len(names) == len(MEMBERS) and
            {p.name for p in Path("/sys/fs/btrfs", FS, "devices").iterdir()} == names,
            "wrong Btrfs devices")
    require(Path(entries[0][1]).name in names | {m.name for m in MEMBERS},
            "unexpected mount source")
    return True


def mount(devices):
    if not mounted(devices):
        POOL.mkdir(mode=0o755, exist_ok=True)
        require(not POOL.is_symlink() and not any(POOL.iterdir()), "target not empty")
        for member, device in zip(MEMBERS, devices, strict=True):
            verified_fs(member, device)
        # Newly opened devices appear in the host devtmpfs. The container's
        # own /dev may still only contain devices present at Pod creation.
        options = f"rw,noatime,nodev,nosuid,noexec,space_cache=v2,device={devices[1]}"
        run("/bin/mount", "-t", "btrfs", "-o",
            options, str(devices[0]), str(POOL))
        require(mounted(devices), "mount not visible")


def main():
    ready = ROOT / "run/verified"
    ready.unlink(missing_ok=True)
    healthy = False
    while True:
        try:
            setup()
            devices = [mapper(member) for member in MEMBERS]
            mount(devices)
            require(MARKER.read_text().strip() == FS, "missing volume marker")
            require((POOL / "data").is_dir(), "missing data directory")
            ready.touch()
            if not healthy:
                print("Verified encrypted Btrfs volume", FS, flush=True)
            healthy = True
        except Exception as exc:
            ready.unlink(missing_ok=True)
            healthy = False
            print("Storage unavailable:", str(exc) if isinstance(exc, RuntimeError)
                  else type(exc).__name__, flush=True)
        time.sleep(60 if healthy else 15)


if __name__ == "__main__":
    main()
