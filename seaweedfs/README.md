# SeaweedFS

Argo CD manages one Recreate replica on `talos-d4h-k5m`. Both paths are local to this node.

| Host path | Active files |
| --- | --- |
| HDD `/var/mnt/storage-new/pool/data/k8s/seaweedfs` | Volume payloads, .vif, volume directory UUID and stamp |
| NVMe `/var/lib/seaweedfs/live` | Master m9333, master directory and all eight filerldb2 shards |
| NVMe `/var/lib/seaweedfs/live/idx` | Volume .idx and derived .sdx files |

Use direct hostPath mounts for both NVMe directories. On this Talos node,
`subPath` exposed empty overlay directories to the application containers.
The init container checks the parent mount and prepares both paths before
the runtime binds them. Verify the device inside each running container.

## Cutover

Schedule a short S3 outage outside backup jobs. Verify the node mounts, free space and
a known S3 object checksum before publishing. Ensure only this Deployment uses these
directories. Do not force-delete the old pod. Recreate must finish stopping it first.

The non-root init container checks the existing store, copies and verifies metadata on
the second filesystem, then archives the original directories and indexes under
`.nvme-v1/` on the HDD. SeaweedFS 4.58 prefers an adjacent .idx over -dir.idx.
The archive is frozen at cutover. Keep its completion marker on the HDD.
Startup refuses an incomplete migration, missing NVMe, mismatched volume directory
UUID, missing shard manifests or missing indexes. Inspect both disks offline on failure.
A staging.* directory is an unpublished copy. Never promote it blindly.

After rollout verify Argo revision, init logs, 4/4 readiness, both mounts, matching
.dat and .idx names, an existing object checksum over S3 and the next Longhorn backup.
Check that new writes update /idx and leave no adjacent indexes in /data.

## Recovery

Talos /var is ephemeral across a reset or reinstall. Preserve current NVMe metadata
independently before replacing the disk or wiping /var. The HDD archive cannot
recover changes made after cutover. A Git revert alone can start an empty filer.

With reconciliation paused and all writers and the pod stopped, preserve both trees.
Before the first new start, restore the original files from the archive to the HDD
root if the cutover needs to be abandoned. Once SeaweedFS has started, use the
current offline NVMe master and filer directories and contents of live/idx instead.
Verify copies against the source and every .dat, retire the marker and NVMe live
tree together by renaming them outside the active paths, then restore the old
Deployment and reconciliation. Repeat the S3 and backup checks before resuming jobs.
