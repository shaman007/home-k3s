# Nextcloud encrypted PVC migration, 2026-12-10

## Runtime result

Nextcloud runs on the encrypted claims. Cutover revision:
`01ec0ffc44570f9eab7570be9899c5a2e4692a56`. The owner committed and published the
five runtime manifests; Nextcloud and argocd-applications were then verified
Synced/Healthy at that exact revision. Both applications are back on main with
their original automated policies and without skip-reconcile. Cron is resumed,
maintenance is off, and the two scoped maintenance silences have been removed.
Collabora stayed running throughout.

The online pre-copy ran from 11:42:39 to 12:21:49 UTC and finished with rsync
exit 0: 282,490 regular files, 120,879,636,844 bytes total. The approved outage
began around 12:23 UTC. Final offline delta plus full checksum/metadata comparison
of all three source/target pairs finished at 12:59:45 UTC with zero differences
and zero errors. Public service was restored around 13:04 UTC.

Numeric owners, permissions, hardlinks, ACLs and transferable xattrs were
preserved. The root copy Pod used only CHOWN, DAC_OVERRIDE, FOWNER and FSETID;
source mounts were read-only and network/API-token access was disabled.
Runtime SELinux labels and ordinary system.* xattrs were excluded from rsync;
ACLs were transferred separately. No original PVC was deleted.

## Active volumes

| Claim | Longhorn volume | Capacity | Backup group / UTC schedule | Trim |
| --- | --- | --- | --- | --- |
| nextcloud-encrypted | pvc-1b29d950-d362-44b3-8c93-8e43c3e6af22 | 200Gi | c / 03:05 daily | a |
| mariadb-nextcloud-encrypted | pvc-3fee4711-da04-4c09-9aef-814a4ed9d96e | 5Gi | b / 02:05 daily | a |
| valkey-nextcloud-encrypted | pvc-5f91c619-c4d5-4717-a5ea-e4795495621b | 1Gi | a / 01:05 daily | c |

All three have encrypted=true. The backup jobs retain **20 copies**, despite
legacy retain31 job names. Backup and trim labels were verified on the live PVCs.
Persistent allow-discards and real filesystem trim were enabled and verified
before the pre-copy. After application restart, both active and persistent
discards remained true on all three devices, including Valkey after moving to
another node. A real filesystem trim was also completed on all three working
volumes after service restart and full backup completion, without fetching a key
or changing any LUKS header.

The original nextcloud-lh-120gi, mariadb-nextcloud-lh and data-valkey-0 remain.
The old valkey StatefulSet is retained at replicas 0 because its claim template
is immutable. New valkey-encrypted uses the explicit encrypted claim and the
same Service selector. Only the new Valkey runs. Its existing image digests
were pinned; Nextcloud 34.0.4 and MariaDB 13.1.2 were preserved.

## Application checks

After restart in maintenance mode:

- Database baseline matched: 273 tables, four users, 64,108 filecache rows,
  five storages and 451 appconfig rows; sorted table names also matched.
- CHECK TABLE QUICK passed for all 273 tables, with zero errors.
- A temporary file was written, read and removed in the real data directory
  as UID/GID 33.
- Nextcloud reported installed=true and needsDbUpgrade=false.
- After maintenance was disabled, public HTTPS status reported maintenance=false
  and version 34.0.4; unauthenticated WebDAV returned its expected HTTP 401.
- New Valkey answered PONG. Cron references nextcloud-encrypted and is resumed.
  The first natural run, nextcloud-29948475, completed at 13:15:24 UTC using that
  encrypted claim.

## Backup and restore evidence

Consistent source backups completed before cutover:

| Source | Backup |
| --- | --- |
| Files | backup-6a6a044074ac262b |
| MariaDB | backup-73d4af66c98e67af |
| Valkey | backup-cecfc3b4c951975b |

The first source MariaDB backup lost its Longhorn operation status. A retry of
the same unchanged, stopped snapshot completed successfully.

Immutable snapshots of all three encrypted targets were captured after final
rsync and before application writes. Uploads use those retained snapshots, so
the large upload can continue after service resumes without mixing later writes.

| Encrypted target | Full data backup |
| --- | --- |
| Files | backup-49af587446a03ccf |
| MariaDB | backup-ce04c7c718933c12 |
| Valkey | backup-d852c90a383e73e4 |

All three full data backups and isolated block restores completed. The read-only
probe automatically opened all three restored LUKS filesystems and started at
14:51:40 UTC. At 15:26:12 UTC, complete sorted per-file SHA256 record lists had
identical aggregate digests for every frozen source/restored pair:

| Dataset | Matching SHA256 aggregate |
| --- | --- |
| Files | `5cefb6c8b0ab3f728051e77a5ab1d2f977fc7a3d8d09b31d52584869790e4a8d` |
| MariaDB | `5027b5a8a02a35ad13f3543fb07d68629e4a9a4c3fd54cb88bd049bafff08a84` |
| Valkey | `7f9cdf6cde37d1b6b9c278ee7e18645a22579bfe9cfc85c0a3a2da5257a63851` |

Only aggregate checksums were emitted; file names and contents were not logged.
The large temporary verification volume requested one replica to avoid a second
S3 download; production volumes retain two replicas. Best-effort data locality
also rebuilt a local scratch copy, adding I/O contention during verification.

The verification namespace, its three PVCs/PVs and Longhorn volumes, all four
scratch StorageClasses, and the temporary Kyverno exception were then deleted
and verified absent. All six consistent source/target backup records remained
Completed after cleanup. Initial empty-header backups were not used as evidence
of user-data recoverability.

## Keys and monitoring

The separate kv/nextcloud-storage passphrase is read only by the dedicated ESO
role external-secrets-nextcloud-storage, bound to nextcloud/vault-auth. The shared
DB role was not broadened. ESO retains the Kubernetes Secret for automatic CSI
startup. A complete OpenBao export was written with mode 0600 and verified at
/home/shaman007/git/secrets/openbao-full-2026-12-10-pre-nextcloud-migration.json;
a key-only file also exists at
/home/shaman007/git/secrets/nextcloud-storage-key-2026-12-10.json (mode 0600).
The owner handles GPG encryption and Git synchronization of both. This was an
export verification, not a full OpenBao disaster-recovery test.

The audit exception suppresses only successful ESO GET of the exact new
Nextcloud secret. Errors, admin access and unrelated targets remain detected;
real Alloy tests and post-reconcile Loki checks passed. The temporary Kyverno
exception covered only exact copy/hash Pod names, commands, PVCs and bounded
capabilities, with an 18:00 UTC expiry. Positive tests matched; adding SYS_ADMIN
still failed. The exception was explicitly deleted after the probes finished.

Argo's UI positively identified the deliberately ownerless retained Secrets
mail-storage-encryption and nextcloud-storage-encryption as the remaining orphan
warnings. AppProject applications now ignores exactly these two Secret names;
general orphan warnings and security audit remain enabled. The owner published
this at dafb4f7212ad6cc150bbb3632f77c11fdf46833e; Nextcloud, mail and their parent
were Synced/Healthy without conditions at that revision. Temporary copy Pods and
their NetworkPolicy were removed from the production namespace.

Silences c229c63e-8aba-4538-96b7-87fd2d9ea0ee and
9ac64f94-169f-4128-b2ce-434da74695bd covered only affected Nextcloud Pod and
mysql/valkey target alerts. Both were explicitly expired after service checks.

## Recovery boundaries

Automatic device reopening was exercised by Pod recreation, the Valkey node
move, and real encrypted backup restores. A whole-node reboot and a full OpenBao
disaster-recovery restore were not performed. The owner still handles GPG
protection and Git synchronization of the two plaintext emergency-export files.

On 2026-12-11, the owner explicitly authorized retiring the three unused original
plaintext PVCs, PVs and Longhorn volumes. Existing backups were preserved. All
three encrypted replacements were healthy with three completed backups each.
Recovery from the stale source backups requires a restore and reconciliation;
the original live volumes are no longer available. Longhorn deletion does not
prove physical media sanitization.

## Controller recovery and concurrent patch updates

After all block restores completed, the previously aborted Longhorn PostSync
checks were retried only after read-only validation found all eight component
specifications and all 14 recurring-job templates already matched the reviewed
security contracts. Existing sync options and the trim-coverage-guard ConfigMap
/data/guard.py ignore were preserved. Both actual hooks completed successfully
at 14:53:55 UTC, without requiring component or schedule-template changes.
The scoped operational Argo report then passed for longhorn-custom at efb9f66589a3150e24d85a6faf1b6d93784a8318.

During background verification, Renovate advanced main with Tempo, Argo CD,
Alloy and nginx patch updates. The web Pod was automatically recreated at
14:39:12 UTC with nginx 1.31.11 and Alloy 1.22.1, retaining nextcloud-encrypted.
All three web containers were Ready and public status remained Nextcloud 34.0.4,
maintenance=false and needsDbUpgrade=false. The local checkout was fast-forwarded
with the owner's explicit permission; no history was rewritten.

The expected long restore produced a KubePodNotReady alert for the exact scratch
Pod. Its time-limited silence c534a6e2-3bce-4d6e-9756-9b58ccc21bc2 was created late
and explicitly removed after Ready was confirmed and the alert disappeared on
all three Alertmanager replicas. Other alerts remained visible.

## CI

Pre-commit, Validate Kubernetes, CodeQL and Codacy Security Scan all passed for
01ec0ffc, dafb4f72 and efb9f665. External FOSSA License Compliance and Dependency
Quality passed. At the cutover check, Security Analysis reported one vulnerability
on both 01ec0ffc and the earlier 71941f0f. On the subsequent dafb4f72 and
efb9f665 revisions, Security Analysis reports two vulnerabilities, so the
external status is not fully green. The PVC changes did not change dependency versions; main also
advanced through the separate automatic patch updates listed above. Detailed
FOSSA dependency remediation remains open.

## Scheduled-check caveat

The read-only backup report found fresh completed backups for all 45 expected
volumes, including the three new Nextcloud claims, and healthy backup schedules.
Its overall exit code is still 1 because trim-daily-a/c last recorded successful
nightly runs on December 9; their December 10 schedule timestamps have no later
success. Both CronJobs are enabled. The December 10 trim Job objects are no
longer in Kubernetes history. The current mail and Nextcloud encrypted mappings
all have active and persistent discards; real trim of all new Nextcloud filesystems passed after
migration. This does not rewrite the old CronJob success history or prove the
next full group run. Global trim groups for unrelated applications were not
restarted as part of this Nextcloud migration.
