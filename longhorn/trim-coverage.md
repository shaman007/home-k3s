# Filesystem trim coverage

`recurring-jobs-proposed.yaml` is active configuration included by the
`longhorn-custom` Argo CD Application, despite its historical filename.
The Longhorn Helm StorageClass selector assigns `trim-daily-a` to new volumes.

`trim-coverage-guard.yaml` reconciles existing volumes every 15 minutes. It adds
`trim-daily-a` only when no enabled direct or group assignment resolves to an
existing filesystem-trim RecurringJob. Existing trim cadences and backup labels
are preserved. When a PVC is the recurring-job label source, its missing trim
assignment is repaired first, copying the volume's existing trim cadence when
available. A failed repair does not prevent attempts on the remaining volumes,
but the overall Job fails if any repair fails. Resource versions guard against concurrent changes;
a conflict fails the run and is retried by the Job or next schedule. A missing
fallback RecurringJob fails the run, leaving restoration of that definition to
Argo CD self-healing. No PVC, volume, or replica data is deleted.

The guard needs get/list/patch on Longhorn volumes, get/list on recurring jobs,
and get/patch on PVCs to repair source labels. Kubernetes RBAC cannot restrict
patch permission to individual metadata labels; keep this service account limited
to this workload. API or permission failures fail the Job visibly.

The platform health report separately checks every PVC. Filesystem PVCs in the
`longhorn`, `longhorn-encrypted-mail` and `longhorn-encrypted-nextcloud`
StorageClasses are checked against actual Longhorn volume labels and
live trim job definitions. Encrypted classes require the same enabled trim
assignment; their name alone does not establish coverage or working discard.
Empty inventory, missing volumes, and missing
assignments fail. Other StorageClasses and raw block PVCs also fail with an
explicit-review message rather than silently disappearing from coverage. Approved
unsupported PVCs remain visible with a separate `pvc_trim_unsupported` metric
and a reason; they are excluded from the required trim denominator. Exceptions
match namespace, PVC name, StorageClass, volume mode, and bound PV, so a changed
binding or storage type requires a fresh review.
The existing schedule-aware maintenance check detects missing, suspended, and
stale generated trim CronJobs. A separate guard check fails when the guard is
missing, suspended, or has not succeeded within one hour, or any of the five
GitOps trim job definitions is absent (even if no PVC currently selects it). Repository unit tests run in the existing CI job
and protect the Argo includes and new-volume StorageClass default as well as
coverage and repair behavior.

Longhorn filesystem trim does not cover raw block PVCs or local-path storage.
The obsolete `plex/plex-lib` and `immich/immich-library-hdd` PVCs referred
to XFS on WWN 5000c500facac61c. That disk is now the second encrypted
Btrfs member. Never attach the legacy claims. Read-only inspection on 2026-11-06 found
model `ST24000NM002H-3K`, rotational flag `1`, and both `discard_max_bytes` and
`discard_max_hw_bytes` equal to `0`. This device does not support discard, so a
host fstrim job cannot provide trim coverage. The user approved recording
`plex/plex-lib` and `immich/immich-library-hdd` as unsupported on 2026-11-06.
These exact PVCs and their current `local-storage` and `immich-library-hdd` PV
bindings are declared in `PVC_TRIM_UNSUPPORTED` in the platform health report. No host configuration is changed.
See the [Linux block queue documentation](https://www.kernel.org/doc/html/latest/block/queue-sysfs.html).

After the [Btrfs cutover](../docs/hdd-storage.md), Plex uses
`plex/plex-lib-btrfs` bound to `local-storage-btrfs` on the two-HDD pool.
The device reports `discard_max_hw_bytes=0`. The report lists this exact
`local-path` filesystem binding as an approved unsupported exception and excludes
it from the trim coverage count. Immich uses a direct hostPath for its library.

Repository validation does not deploy this change. After authorized GitOps
publication/reconciliation, verify the guard completes, the coverage report passes
for all filesystem Longhorn PVCs, and trim CronJobs successfully execute on their
configured schedules. Longhorn CronJob success is schedule-level evidence; it is
not proof of the number of bytes reclaimed on each filesystem.

## Detached batch volumes

OONI's probe is a daily CronJob, so its PVC normally detaches between runs.
A live trim verification on 2026-11-06 exposed that Longhorn's trim API is
unavailable while that frontend is detached, even with recurring jobs allowed
on detached volumes. `ooni/cron-job-ooniprobe-trim-window.yaml` mounts the PVC
at 00:00 UTC for 15 minutes, covering `trim-daily-a` at 00:05 UTC. It needs no
API credentials or privileged container and writes no application files.
The platform report checks that this attachment job exists, is enabled at the
expected UTC schedule, and mounts the correct PVC. The existing Longhorn
maintenance check monitors successful trim execution itself. The OONI PVC's
trim label is also explicit in its source manifest.

## Retained detached data

The guard and health report exempt exact detached PVC/PV bindings for legacy
OpenBao data and, as approved on 2026-11-21, old PostgreSQL PVCs in Bitwarden,
Dawarich, Mastodon and Immich plus `lenka/mysql-pv-claim`. See
`RETAINED_DETACHED_PVCS` in both scripts for the binding inventory. Remove only
filesystem-trim assignments; preserve PVCs, replica data and backup assignments.
These exceptions stop matching when a volume attaches or a binding changes, so
normal trim coverage resumes. Removing labels without these exceptions lets the
coverage guard restore them.

On 2026-12-11, the owner authorized retiring the seven unused plaintext mail
and Nextcloud PVCs after their encrypted replacements were verified healthy,
with completed backups. The old PVCs, PVs and Longhorn volumes were deleted;
existing Backup and BackupVolume resources were preserved. Exact temporary trim
exceptions installed during diagnosis were removed after retirement. Both
`trim-daily-a` and `trim-daily-c` repair Jobs completed. The daytime `a` run
needed the existing one-off OONI mount window; OONI normally detaches between
scheduled runs, and its normal schedule was not changed.

Publication at `a6165b7a34dc62bfc73051aa68028f6d5506339a` was verified on
`mail` and `nextcloud`, both Synced/Healthy. Their temporary retired-manifest
exclusions and the corresponding root field protections were then removed.

The 2026-12-11 encrypted StorageClass report fix was also applied live and
verified by a full report refresh without sending email: coverage is 70/70,
including all seven encrypted PVCs, and Prometheus reports coverage status 1.
Until this newer fix is published, `platform-health` temporarily ignores only
`/data/platform-health-report.py` on `monitoring/platform-health-report-scripts`,
in addition to its existing report output exceptions. The root
`argocd-applications` protects only `/spec/ignoreDifferences` on that named
child, retaining `RespectIgnoreDifferences=true`; all automated reconciliation
remains enabled. After publishing and verifying the deployed script, remove the
new child script exception, the root protection and the added root sync option.
Keep pre-existing child report output exceptions and unrelated protections.

The old Nextcloud Valkey StatefulSet remains at replicas 0; scaling that obsolete
template would recreate its old claim and is not a rollback procedure. Restore
and reconcile data from a retained backup instead.

During the authorized 2026-11-21 live repair, `longhorn-custom` and
`mastodon-custom` kept automated self-healing, with temporary `ignoreDifferences`
entries limited to `/data/guard.py` on `longhorn-system/trim-coverage-guard` and
`/metadata/labels/recurring-job.longhorn.io~1trim-daily-b` on the old Mastodon PVC,
plus `RespectIgnoreDifferences=true`. After publishing this fix, verify the live
script matches that revision, remove these exact temporary entries, and restore
prior sync options while preserving unrelated settings. The platform-health
script change remains pending GitOps publication: its parent reconciles that
Application and reverted a temporary field exception. This repository prohibits
pushes; the local changes must be published separately.

Before this repair, `longhorn-custom` had no `ignoreDifferences` or sync options;
`mastodon-custom` had no `ignoreDifferences` and only `CreateNamespace=true`.
Use those baselines when removing the temporary repair protections, checking for
unrelated changes made since the repair first.

## One-off trim repair Jobs

After approval for the specific live repair, use the helper instead of manually
cloning a CronJob with a day-long success retention:

```sh
# Read-only plan; does not contact Kubernetes.
python3 tools/longhorn/repair_job.py trim-daily-a
# Creates one Job in longhorn-system and waits for its terminal condition.
python3 tools/longhorn/repair_job.py trim-daily-a --execute
```

Repeat for `trim-daily-b` and `trim-daily-c` only when those reruns are authorized.
The default context is `admin@home-k8s`; override with `--context` when needed.
The helper copies the live CronJob workload, preserves its security/resource
configuration and backup behavior, and starts with a 24-hour diagnostic TTL.
Only after `Complete=True` does it set `ttlSecondsAfterFinished: 60`, guarded by
the Job UID and resource version. Kubernetes deletes the Job and its Pods about
one minute after completion, subject to controller delays. Argo's next
reconciliation then clears any transient orphan warning; no orphan exclusions
are added. Failed Jobs keep the 24-hour TTL for diagnosis.

Keep the helper running until it exits. A timeout (default one hour), interrupted
helper, or API error leaves the 24-hour fallback TTL; inspect the named Job and
finish cleanup under the repair's authorization. This helper governs new Jobs
created through this command, not arbitrary manually created repair Jobs or
scheduled CronJobs. Successful cleanup removes Pod logs too; inspect necessary
results before the retention expires. No new live trim is needed merely to
install or validate the helper.
