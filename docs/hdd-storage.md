# Encrypted GPU node storage

On talos-d4h-k5m the two 24 TB HDDs share Btrfs filesystem
`78ac8ecb-0874-4476-a89e-ea3482b90281`. Each GPT partition has an independent
LUKS2 key. The mount service pins WWN, PARTUUID, LUKS UUID and Btrfs device ID.

| ID | Model | WWN | Mapping |
| --- | --- | --- | --- |
| 1 | ST24000VE002 | 5000c50113fa0707 | storage-0707 |
| 2 | ST24000NM002H | 5000c500facac61c | storage-c61c |

Data uses single. Metadata and system blocks use RAID1. A disk failure can
lose data and prevent the entire filesystem from mounting. Maintain independent
backups. Existing data was left in place during the metadata conversion.
The second disk was reformatted without a full overwrite of old plaintext
sectors. Never write directly to either member to erase free space.

Plex, Immich Server, SeaweedFS and backup-rsync use directories under
`/var/mnt/storage-new/pool/data`. Container paths are unchanged. The old
XFS filesystem and Talos ExistingVolumeConfig named storage are retired.
Do not restore them or use the legacy bound claims plex/plex-lib and
immich/immich-library-hdd. They no longer point to recoverable data.

Plex uses the static local PV `local-storage-btrfs` and PVC
`plex/plex-lib-btrfs` because its namespace enforces baseline Pod Security.
The claim requests a 10 GiB minimum for a pre-bound 15 TiB local PV. This
does not enforce a directory quota. The other three consumers use hostPath
directories with type Directory. All four depend on the GPU node.

## Startup

Keep the Btrfs extension in the GPU schematic and include
`talos/gpu-btrfs.yaml` in the GPU machine configuration. The privileged
mount-hdd DaemonSet propagates the mount to /var/mnt/storage-new/pool.
Only trusted operators may modify this workload, its ConfigMap or its namespace.
Keep DNS, the image registry, OpenBao and their dependencies off this pool.

After a cold start the service waits for OpenBao to be unsealed. It uses a
projected service account token and a dedicated role with read access to
the two exact paths under `kv/hdd-storage/<WWN>`. Both mappings and matching
superblocks are required for mounting. Pass the second device with the Btrfs
device mount option so it is visible even before another udev scan. The
service retries failures every 15 seconds and never mounts degraded.
An already open mapping does not require OpenBao. Stopping the DaemonSet
does not close the mappings. Stop consumers before any manual unmount.

## Gate consumers on the mounted filesystem

Use this Pod spec pattern for storage consumers. Give each application
only its own pre-created directory inside data. Use read-only mounts where
possible. The data subvolume exists only on the mounted filesystem.

```yaml
nodeSelector:
  kubernetes.io/hostname: talos-d4h-k5m
volumes:
  - name: storage
    hostPath:
      path: /var/mnt/storage-new/pool/data
      type: Directory
```

Mount the volume in the container. Never create data on the underlying host,
use DirectoryOrCreate, or give consumers the parent mount point. Kubernetes
can schedule a Pod while locked. Kubelet reports FailedMount and retries
before starting any container. This is a startup check only. Direct hostPath
requires a namespace that permits it. Preserve admission restrictions for
other consumers and verify their PV behavior separately before switching.

The commissioning test closed the mapper, observed FailedMount, then verified
the same Pod read an 8 MiB file with the expected SHA-256 after automatic
unlock. No host reboot was performed. For the next boot check both mounts
and confirm the daemon reports the expected filesystem UUID.

```sh
kubectl -n hdd-storage get pods -o wide
kubectl -n hdd-storage logs ds/mount-hdd --tail=10
talosctl -n 192.168.30.242 mounts | grep /var/mnt/storage
```

Check that both devices are present, there are no I/O errors, and only the
expected profiles are active. Never format a device to resolve an identity
mismatch. Check OpenBao, the device links and both LUKS headers first.

```sh
kubectl exec -n hdd-storage ds/mount-hdd -- sh -c 'ls /sys/fs/btrfs/*/devices; cat /sys/fs/btrfs/*/devinfo/*/error_stats'
```

## Recovery and reconciliation

Encrypted recovery files key.age and header.age are under
`~/.local/state/openbao-recovery/hdd-<WWN>/` on the operator
desktop. Keep an offline copy and a separately protected age identity.
Never print the key. Restore the header only for the matching disk and
only after diagnosing header damage. These files do not back up user data.

The role and policy were provisioned directly. Before the next OpenTofu
apply, reconcile existing resources in the authoritative state under
terraform/openbao. Import missing entries with these addresses and IDs.

| Address | ID |
| --- | --- |
| vault_policy.hdd_storage | hdd-storage |
| vault_kubernetes_auth_backend_role.hdd_storage | auth/kubernetes/role/hdd-storage |

Keep both passphrases outside state. Review the plan before any changes.
