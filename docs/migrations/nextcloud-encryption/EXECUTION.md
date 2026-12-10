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

**Verification in progress:** all three full backups are Completed. Isolated
encrypted restore PVCs have been created for all three; the file restore is
downloading. Its temporary verification volume uses one replica to avoid
downloading the same backup twice; production volumes retain two replicas. Full
restore and SHA256 results will be recorded here after completion. The initial empty-header backups are not counted
as backups of user data.

## Keys and monitoring

The separate kv/nextcloud-storage passphrase is read only by the dedicated ESO
role external-secrets-nextcloud-storage, bound to nextcloud/vault-auth. The shared
DB role was not broadened. ESO retains the Kubernetes Secret for automatic CSI
startup. A complete OpenBao export was written with mode 0600 and verified at
/home/shaman007/git/secrets/openbao-full-2026-12-10-pre-nextcloud-migration.json;
the owner handles GPG encryption and Git synchronization. This was an export
verification, not a full OpenBao disaster-recovery test.

The audit exception suppresses only successful ESO GET of the exact new
Nextcloud secret. Errors, admin access and unrelated targets remain detected;
real Alloy tests and post-reconcile Loki checks passed. A temporary Kyverno
exception covers only exact copy/hash Pod names, commands, PVCs and bounded
capabilities, expiring at 18:00 UTC. Positive tests matched; adding SYS_ADMIN
still failed. It will be deleted after temporary probes finish.

Silences c229c63e-8aba-4538-96b7-87fd2d9ea0ee and
9ac64f94-169f-4128-b2ce-434da74695bd covered only affected Nextcloud Pod and
mysql/valkey target alerts. Both were explicitly expired after service checks.

## Remaining verification

Finish the large encrypted restore, compare restored content against the frozen
originals using full sorted per-file SHA256 lists, remove temporary restore
resources and the temporary policy exception, and record final verification. Automatic device reopening was exercised by
Pod recreation and the Valkey node move; a whole-node reboot was not performed.

Original plaintext PVCs and old backups are deliberately retained for rollback.
They are stale after new writes: do not switch back blindly or delete/sanitize
them without an explicit retirement decision.

## CI

Pre-commit, Validate Kubernetes, CodeQL and Codacy Security Scan all passed for
01ec0ffc. External FOSSA License Compliance and Dependency Quality passed. FOSSA
Security Analysis reports one vulnerability, identical to the pre-cutover
71941f0f revision; this storage change did not introduce a dependency change.
