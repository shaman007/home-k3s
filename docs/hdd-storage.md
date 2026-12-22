# Encrypted GPU node storage

The ST24000VE002 (WWN 5000c50113fa0707) on talos-d4h-k5m has one GPT
partition, LUKS2 mapping storage-0707 and a single-device Btrfs filesystem.
The existing XFS disk (5000c500facac61c) remains at /var/mnt/storage.
The two disks remain independent. Plex, Immich Server, SeaweedFS and
backup-rsync use directories under /var/mnt/storage-new/pool/data.
Their container paths are unchanged. Keep the old XFS PVs and claims
(plex/plex-lib and immich/immich-library-hdd) bound and unused. They
are a point-in-time fallback. After writes resume, switching back requires
reconciling changes first. Never rerun the original XFS-to-Btrfs migration
against the live pool.

Plex uses the static local PV `local-storage-btrfs` and PVC
`plex/plex-lib-btrfs` because its namespace enforces baseline Pod Security.
The claim requests a 10 GiB minimum for a pre-bound 15 TiB local PV. This
does not enforce a directory quota. The other three consumers use hostPath
directories with type Directory. All four depend on the GPU node.

Before resuming Argo CD reconciliation after a manual cutover, check the
published revision for the new mounts and PV/PVC. Remove the temporary
`argocd.argoproj.io/skip-reconcile` annotation from the four applications
only once those changes are in main. Verify the running mounts again.

## Startup

Keep the Btrfs extension in the GPU schematic and include
`talos/gpu-btrfs.yaml` in the GPU machine configuration. The privileged
mount-hdd DaemonSet propagates the mount to /var/mnt/storage-new/pool.
Only trusted operators may modify this workload, its ConfigMap or its namespace.
Keep DNS, the image registry, OpenBao and their dependencies off this pool.

After a cold start the service waits for OpenBao to be unsealed. It uses a
projected service account token and a dedicated role to read the passphrase
from kv/hdd-storage/5000c50113fa0707. It retries failures every 15 seconds.
An already open mapping does not require OpenBao. Stopping the DaemonSet
does not close the disk. Stop consumers before any manual unmount.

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

Never bypass a UUID mismatch by formatting. Before adding a second device,
extend the unlock service and its single-device check for both identities
and test cold startup with both mappings. Keep the old XFS intact until
the migration and recovery checks are complete.

## Recovery and reconciliation

Encrypted recovery files key.age and header.age are under
`~/.local/state/openbao-recovery/hdd-5000c50113fa0707/` on the operator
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

Keep the passphrase outside state. Review the plan before any changes.
