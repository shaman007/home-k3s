# Mail volume encryption

## State and scope

Migration completed on 2026-12-09. Mail is running on the four encrypted
replacements; the old PVCs are retained. See [the execution record](EXECUTION.md)
for backup IDs, validation, the interruption interval and recovery caveats.
The preparation notes below describe the staged migration; the execution record
is authoritative for deployed state.

| Current claim | Encrypted replacement | Capacity |
| --- | --- | --- |
| mail-lh | mail-encrypted | 10Gi |
| queue-lh | queue-encrypted | 1Gi |
| rspamd-local | rspamd-encrypted | 1Gi |
| valkey-mail-lh | valkey-mail-encrypted | 1Gi |

Longhorn V1, two replicas, ext4 and the existing backup target are retained.
The dedicated StorageClass uses Retain; replacement PVCs opt out of Argo prune
and application deletion. Existing PVCs stay declared for rollback.
All replacements have daily backups, including the previously uncovered queue.
The other applications and their PVCs are outside this migration.

See [the trim follow-up](TRIM.md) for persistent discard activation, the first
overnight backups and the scoped inspection/repair tool.

## Key, boot and recovery

One random 512-bit passphrase per mail service is stored in OpenBao KV v2
`kv/mail-storage`, field `passphrase`. AES-XTS uses a 512-bit volume key.
The mail ESO policy must gain read access only to `kv/data/mail-storage`, as
recorded in `terraform/openbao/eso-roles.json`; existing mail access is retained.
ESO materializes `mail/mail-storage-encryption`. Node stage, publish and expand
references are all present; no controller-side Secret references are needed.
Never change the passphrase by refreshing the KV field: updating a Secret does
not rotate existing LUKS keyslots and can make volumes impossible to remount.

Automatic remount uses the persisted Kubernetes Secret. An OpenBao outage does
not erase it: creationPolicy Orphan and deletionPolicy Retain protect it from
ESO deletion. Rebooting existing nodes does not require the desktop session.
If the Secret is lost, OpenBao must be unsealed and ESO must reconcile before
mounting; a full-cluster rebuild is a different recovery path. Never encrypt
OpenBao storage with this key or introduce a circular boot dependency.

Recovery export follows the owner's explicit exception: plaintext files in
`/home/shaman007/git/secrets`, mode 0600; owner performs GPG encryption and Git
synchronization. Do not stage plaintext, encrypt for another identity, or move
these files into home-k3s. No private age identity is used for this task.

`tools/mail/prepare_storage_key.py` initializes with CAS=0, exports privately
before writing and verifies the OpenBao value by read-back. Existing values are
exported without rotation. Run through `bao-desktop admin -- python3`, with an
explicit absolute `--export` path and `--create` only for first initialization.
The key JSON is accepted as input by `vault kv put kv/mail-storage @FILE` during
an explicitly authorized disaster recovery, after checking target and existing
key metadata. Do not overwrite a surviving key.

`tools/openbao/export_recovery.py --output ABSOLUTE_NEW_FILE` runs through the
same administrative wrapper. It exports every KV mount and all available
non-deleted versions, including metadata about deleted/destroyed versions.
A complete Raft snapshot is embedded as base64 with SHA-256, preserving other
engines, policies and auth state. The logical traversal and snapshot are separate
reads, not one atomic view. Matching independent unseal keys and server
configuration are still necessary for Raft recovery. A JSON/read-back/checksum
check does not prove a successful full server restore.

## Preflight observed

All four old Longhorn volumes were healthy and attached. On 2026-12-09 the
mailbox, Rspamd and Valkey had same-day backup timestamps; the queue had none.
These timestamps are not restore tests. All three Talos 1.14.7 nodes have
`/sbin/cryptsetup`, and CSI node containers see loaded dm_crypt and dm_mod.
A real encrypted volume attach/remount has not yet been tested.

## Preparation results on 2026-12-09

The key was created in OpenBao and matched by read-back. Recovery files are
`/home/shaman007/git/secrets/mail-storage-key-2026-12-09.json` and
`/home/shaman007/git/secrets/openbao-full-2026-12-09.json`, both mode 0600.
The full export contains 56 KV paths, including the new mail key, and a Raft
snapshot. The archive member checksums and full export read-back passed.
GPG encryption and Git synchronization remain the owner's step. The temporary
administrative OpenBao session was logged out after the export.

Local validation: 32 focused tests passed (mail-key and OpenBao tooling), five
new built-in resources passed strict Kubernetes 1.37.1 schema checks and four
changed custom resources passed the currently installed CRD schemas. The two
Argo source directories render successfully. No live ESO policy, encrypted
Secret, StorageClass or PVC was created; no data was copied. Full server restore,
encrypted-volume remount/restore and mail functionality on encrypted storage
remain untested.

## Controlled execution still required

1. Review and publish the additive resources, grant the exact ESO policy path,
   then verify the key Secret and all four replacement PVCs. Argo storage project
   and longhorn-custom include changes allow the new StorageClass to reconcile.
2. Before mail downtime, run a disposable encrypted-volume write/read test,
   detach/remount it and compare checksums. Test backup/restore with the recovery
   key; verify the LUKS header and mapped filesystem. Do not reboot the cluster
   merely to test this. Do not mount mail data in a test workload.
3. Obtain authorization for the scoped service interruption and exact targets.
   Create time-limited maintenance silences only for affected mail resources.
   Preserve Argo automation/parent controls, CronJob state and replica counts;
   prevent Argo from undoing the temporary stop or copying.
4. Suspend rspamd-spam-trainer and wait for active jobs. Stop Postfix first and
   wait for graceful termination; stop Dovecot, Rspamd and Valkey and confirm no
   remaining writer to any source PVC. Keep Unbound and other services running.
   Mail senders should retry during downtime; never purge the accepted queue.
5. Take final offline backups of all four sources, including Postfix spool, and
   verify completion. Copy each source read-only to its fresh encrypted target,
   preserving numeric ownership, modes, hardlinks, symlinks, timestamps, ACLs and
   xattrs. Source and target must be mounted together on one node per RWO pair.
   Verify the offline copy with file content checksums and metadata comparisons;
   print no message bodies, queue records, addresses or mailbox filenames.
6. Only after successful comparison, update claimName in Dovecot, Postfix,
   Rspamd, Valkey and rspamd-spam-trainer to the mapped replacements. Keep old
   declarations; do not mutate immutable storageClassName on old PVCs. Publish
   and reconcile through the allowed GitOps path; never use kubectl apply.
7. Start Valkey and Dovecot, then Rspamd, then Postfix. Restore the trainer
   schedule after verification. Check exact Argo revision, endpoints, startup
   gates, TLS, IMAP authentication/read-only mailbox access, SMTP/submission and
   an explicitly authorized test delivery, queue progress and filtering. Verify
   every replacement's encrypted flag and a real backup restore/remount.
8. Restore all temporary Argo controls and remove maintenance silences. Record
   which checks passed; distinguish remount testing from full power-cycle testing.

## Rollback and residual plaintext

Before any writes on targets, rollback uses the unchanged old claims. After
accepting mail on targets, old claims are stale: stop writers and reconcile new
messages/queue and other mutable state before switching back. Never blindly
switch claims after target writes. Keep both sets and backups until resolved.

Old PVC replicas and old backups remain plaintext. Copying data does not erase
them. Their eventual deletion/sanitization requires a separate explicit decision
and cannot promise secure physical erasure on SSDs or storage with snapshots.
