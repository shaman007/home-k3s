# Nextcloud volume encryption

## Migration scope

Migrated and full backup restores verified 2026-12-10; see
[execution evidence](EXECUTION.md) for checksums and operational caveats.
The cutover preserved Nextcloud 34.0.4 and the exact MariaDB 13.1.2 image.
This is a storage migration,
not a database major-version change. About 114GiB were used at the cutover;
the procedure below pre-copies files while the service runs, then quiesces
writers and performs a final copy and full content/metadata verification. Actual downtime depends on scan and
copy speed and can be much longer than the small mail migration.

| Original | Encrypted replacement | Capacity |
| --- | --- | --- |
| nextcloud-lh-120gi | nextcloud-encrypted | 200Gi |
| mariadb-nextcloud-lh | mariadb-nextcloud-encrypted | 5Gi |
| data-valkey-0 | valkey-nextcloud-encrypted | 1Gi |

All original volumes remain available for rollback. New claims use Retain and
Argo Prune=false,Delete=false. Nextcloud quota increases from 220Gi to 450Gi to
hold both 206Gi sets. Existing six-PVC limit accommodates exactly these sets;
use an isolated temporary namespace for any extra restore PVCs.

## Key and bootstrap

An independent random passphrase belongs in kv/nextcloud-storage, field
passphrase; use tools/mail/prepare_storage_key.py --application nextcloud with
explicit --create and a new absolute --export path through bao-desktop admin.
The existing CLI path remains compatible with its original mail profile.

The new role/policy external-secrets-nextcloud-storage is bound only to
nextcloud/vault-auth and reads only kv/data/nextcloud-storage. Do not extend the
shared external-secrets-db role: that would expose this storage key to other
namespaces. SecretStore vault-secret-store-storage has the same verified public
backend CA as the existing DB store and uses the independent role. The shared
DB role and all existing database credentials remain unchanged.

ESO materializes nextcloud/nextcloud-storage-encryption using Orphan/Retain.
StorageClass longhorn-encrypted-nextcloud has node stage, publish and expand
references to that Secret. Cipher is AES-XTS with a 512-bit key; PBKDF2/600000
bounds CSI formatting memory. Preserve this passphrase for all existing headers:
editing the Secret is not key rotation. Automatic restart uses the persisted
Kubernetes Secret; full recovery still needs independent OpenBao recovery.

Per the owner's existing workflow, write a complete OpenBao JSON export (KV
versions and base64 Raft snapshot) under /home/shaman007/git/secrets, mode 0600.
The owner GPG-encrypts and Git-syncs it. Never add plaintext to home-k3s or stage
plaintext in secrets. Export read-back/checksum is not a full OpenBao restore.

## Staging and execution

1. Publish additive crypto resources, quota and tooling. Create the scoped key,
   policy and Kubernetes role; verify ESO and all three claims.
2. Attach new volumes in a temporary isolated Pod, take initial recoverable
   header snapshots/backups, then activate persistent discards using
   tools/mail/enable_volume_trim.py --application nextcloud --enable. Both host
   mount and IPC namespaces are required. Verify real trim before copying data.
3. Pre-copy files only while web/cron/database continue normally. Do not use a
   live physical copy of MariaDB as the final source. Keep every source mount
   read-only in copying Pods and deny Pod network/API-token access.
4. Before the approved interruption, create targeted time-limited maintenance
   silences. Preserve original Argo/replica/schedule/maintenance controls. Pause
   Nextcloud's parent and child reconciliation. Suspend CronJob nextcloud and
   wait for active jobs. Enable maintenance mode and stop web, then MariaDB and
   Valkey cleanly. Collabora need not stop: it does not mount these claims.
5. Take final consistent source snapshots and backups, including Valkey which
   previously had no backup. Finish file delta plus offline MariaDB and Valkey
   copies. Preserve numeric UID/GID, modes, hardlinks, ACLs and transferable
   xattrs using rsync -aHAXS. Exclude runtime security.selinux and normal system.*
   xattrs, retain target labels, and include FSETID in the bounded copy Pod to
   preserve setgid. Exclude lost+found. Full checksum/metadata comparison must
   pass for all three pairs before a claim switch.
6. Take target snapshots/backups before app writes. Switch web, MariaDB and cron
   claims. Valkey currently has immutable volumeClaimTemplates: retain its old
   controller at replicas 0 and create a new valkey-encrypted StatefulSet with
   the explicit encrypted claim and the same Service selector. Do not run both
   Valkey instances simultaneously. The old controller/PVC remain for rollback.
7. Start database and new Valkey, then web in maintenance mode. Verify DB integrity
   and baseline table/count checks, Nextcloud status/version, public HTTPS,
   storage access and background-job readiness. Disable maintenance mode only
   after checks, restore cron, and validate real encrypted backup restore. Before
   starting a long restore probe, create a time-limited silence for only that
   exact Pod's expected NotReady alert; remove it once Ready is reflected in
   monitoring. Allow time for block download, data-locality rebuild and full
   content hashing. Keep the probe read-only and deny its network/API access.
8. Publish the claim switch while reconciliation is paused. Resume only on the
   exact published revision, restore parent/child controls and remove maintenance
   silences. Verify runtime, all backup/trim labels and each CI result separately.

The new daily backups retain 20 copies: files in group c, MariaDB in b and
Valkey in a. Files/database use trim a, Valkey trim c. Labels alone do not enable
TRIM through LUKS: persistent allow-discards must be checked on every new device.

## Rollback

Before target writes, originals can be used after restoring old controls and
clearing maintenance mode as appropriate. After target writes, originals are
stale: quiesce and reconcile changed files, SQL and Valkey before switching back.
Do not delete or sanitize original plaintext PVCs/backups without an explicit
retirement decision. Restores of old headers may need persistent discard repair.
