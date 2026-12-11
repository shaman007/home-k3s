# Mail encryption execution, 2026-12-09

## Result

Mail is running on four encrypted Longhorn V1 PVCs. The deployed claim switch is
`14be34e8cac3334ba936375799029fcc644fdc6a`. `mail` and its parent
`argocd-applications` reconciled this exact revision as Synced/Healthy; both use
main again and their original automated policies. No skip-reconcile remains.
The trainer schedule and original replica counts were restored. Nextcloud and
Immich were not migrated.

Postfix was scaled down at 16:25:35 UTC and its replacement became Ready at
16:37:03 UTC: 11 minutes 28 seconds between these events (17:25:35–17:37:03 Prague).
This measures the component interruption, not the retry behavior of every remote
sender. No accepted queue was purged. The queue contained zero records before
stopping and after recovery.

## Preparation corrections

The owner published these preparatory changes:

- `2f9b5e41`: additive encrypted PVCs, StorageClass, ESO and recovery tools.
- `aeeb8e19`: mail namespace storage quota 20Gi to 30Gi, retaining both PVC sets.
- `ec391512`: bound formatting costs with PBKDF2/600000. Default formatting had
  OOM-killed the CSI container on w386 during an empty disposable probe, leaving
  that probe without a usable keyslot. CSI recovered; existing mail Pods were
  unaffected. No recurrence was observed with the bounded settings.

The published mail ESO ACL was applied from terraform/openbao/eso-roles.json:
read kv/data/mail and kv/data/mail-storage only. The key was not rotated.
One disposable encrypted volume was opened on w386, moved to talos-d4h-k5m and
restored from its encrypted backup on talos-qlw-pbh. The file hash matched on all
three. Both LUKS magic and the active mapper were checked, rather than relying
only on the Longhorn encrypted flag.

## Offline copy and backup

Postfix was stopped first; the trainer was suspended and no active Job remained.
Dovecot, Rspamd and Valkey were then stopped. Unbound remained running. Argo
parent and mail reconciliation were temporarily paused. Four final snapshots and
backups were taken with writers stopped and sources mounted read-only.

The isolated disposable rsync Pod had no API token and denied all Pod network
traffic. Numeric ownership, modes, hardlinks, timestamps, ACLs and transferable
xattrs were preserved. Runtime-owned security.selinux labels were left in place:
removing them is forbidden inside the copying container. The rsync xattr filters
were `-x system.*` (the normal system namespace exclusion) and
`-x security.selinux`. The filesystem's lost+found was excluded.

Initial attempts stopped safely on SELinux-label removal and then detected only
66 directory-mode differences. Adding FSETID to the temporary copy Pod preserved
setgid directories. Final verification used rsync -aHAXnc with numeric IDs,
itemized changes and the same filters; all four comparisons returned zero changes.
The --delete option was used only in the verification dry-run. No source was
modified or removed by the migration. Copy Pods were deleted before normal
workloads resumed.

After verification, four target snapshots were taken before app writes resumed.
All source and target backup operations completed without an error.

| Original PVC | Original final backup | Encrypted PVC | Encrypted backup |
| --- | --- | --- | --- |
| mail-lh | backup-01f630f058c4a19a | mail-encrypted | backup-7c6ea7dd880af4d0 |
| queue-lh | backup-ceb240b42fc58165 | queue-encrypted | backup-0de42af3f195b0a2 |
| rspamd-local | backup-4aee7ba0c6eb7fd8 | rspamd-encrypted | backup-3727b701e1353d5c |
| valkey-mail-lh | backup-98553c20cbba8939 | valkey-mail-encrypted | backup-2d948862b91cc1ab |

## Runtime and recovery checks

All four new working devices have a LUKS header, an active dm-mapper and healthy
Longhorn replicas. Valkey automatically opened its new volume on talos-qlw-pbh,
while the copy had run on w386. No full cluster reboot was performed.

The scoped mail consumer verified public certificate validation, IMAP TLS/login
and read-only INBOX selection, SMTP STARTTLS on 25 and submission STARTTLS/AUTH on
587. No email was sent and no message was marked read. Postfix's dependency gates,
Rspamd and Valkey reached readiness. These checks do not prove external inbound
or outbound message delivery or every spam-filter outcome.

The owner-requested updated full OpenBao text export is
/home/shaman007/git/secrets/openbao-full-2026-12-09-post-mail-migration.json.
It contains KV versions and the full Raft snapshot, including the new mail key
and ACL. Mode 0600, read-back and Raft archive checksums passed. GPG encryption
and Git synchronization remain the owner's step. The administrative desktop
session was closed. Full OpenBao server restore was not tested.

An additional real-mail restore was performed from encrypted backup
backup-7c6ea7dd880af4d0 into an isolated temporary namespace. Both this restored
mailbox and the retained original were mounted read-only with denied Pod network
access. SHA-256 of the sorted per-file SHA-256 list matched exactly:
`40d2db479bbc4a042f0b21e7838ad2294aa19f6a8cbe2cfd65da18c85b0edee7`.
No mailbox names or content were printed. The temporary restore resources were
removed; original PVCs and operational backups remain.

## CI and local follow-up

At 14be34e8, pre-commit, all five CodeQL analyses and all four Codacy scanners
passed. Validate Kubernetes found two failures in the Argo project permission
test inventory: its reviewed storage allowlist had not gained the new explicit
StorageClass permission. The local follow-up adds only that permission to the
test inventory; all ten Argo project tests then pass. The runtime permission was
already present. The manifest aggregate failed because its input job failed and
CEL audit was skipped; it was not a separate manifest schema failure.

FOSSA Security Analysis reports two vulnerabilities on both 14be34e8 and the
preceding ec391512. License Compliance and Dependency Quality succeeded. This
migration did not investigate or remediate those vulnerability reports.

## Maintenance silences

Three narrow one-hour silences were created, expiring at 17:26:05 UTC, and all
three were explicitly expired after successful mail checks:

- e1c232f8-ab4d-4d33-aa1d-1dfdb6099e06: KubePodNotReady/KubePodCrashLooping,
  namespace mail, only Postfix/Dovecot/Rspamd/Valkey Pods.
- 7b2472ff-89af-4f0f-a084-d058658d7780: TargetDown for rspamd, postfix-queue
  and valkey-mail jobs.
- cbe63a85-2931-409c-9288-a3e64ca9cea7: PostfixQueueMetricsUnavailable,
  application mail.

The initial JSON POST via kubectl create --raw was rejected as UnsupportedMediaType;
Postfix had already stopped when this failure was noticed. The silences were
then created through a temporary localhost-only kubectl proxy before stopping
other writers. The proxy was closed after every request. Audit detection and the
unexpected probe OOM were never silenced.

## Retained data and rollback

On 2026-12-11, the owner explicitly authorized deletion of the four unused old
plaintext PVCs, PVs and Longhorn volumes. Their existing backups were retained.
The encrypted replacements were healthy and each had three completed backups
before retirement. The old backups are stale after cutover: recovery requires
a restore followed by reconciliation of messages, queue and filtering state.
Longhorn volume deletion is not proof of physical media sanitization.
