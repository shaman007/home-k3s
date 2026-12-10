# Encrypted mail trim follow-up, 2026-12-10

## Outcome

All four new mail volumes had recurring trim labels, but LUKS2 mappings did not
allow discards. Nightly trim-daily-a and trim-daily-c failed with
`the discard operation is not supported`; manager logs identified only the four
new encrypted mail volumes as failing trim targets.

Persistent `allow-discards` was enabled online on mail-encrypted, queue-encrypted,
rspamd-encrypted and valkey-mail-encrypted. Both cryptsetup status (active
`discards`) and LUKS2 JSON config flags (`allow-discards`) were checked. A real
Longhorn trimFilesystem API operation then succeeded separately on all four.
Mail Pods remained ready with no restarts or service interruption.

Longhorn documents the required per-volume activation in
[Encrypted Volumes](https://longhorn.io/docs/1.13.0/nodes-and-volumes/volumes/trim-filesystem/).
Discard exposes used/free block patterns while file content remains encrypted.
The flag is stored in each LUKS2 header and survives normal remounts. This check
did not reboot nodes or restart mail.

## Repeatable inspection and authorized repair

Read-only inspection:

```sh
python3 tools/mail/enable_volume_trim.py
```

Only after authorizing a live change:

```sh
python3 tools/mail/enable_volume_trim.py --enable
```

The tool resolves only the four exact production mail claim names, validates PVC
binding, encryption, attached/healthy status and a completed matching backup
before a change. It reads only mail/mail-storage-encryption for its specific
cryptsetup consumer. The passphrase is sent using bounded stdin, never argv,
files or global environment. Errors with potentially sensitive content are
withheld. Three regression tests cover out-of-scope volumes, health/backup
requirements and the namespace/stdin invocation contract.

Both host mount and IPC namespaces must be entered together for cryptsetup.
Using only the host mount namespace leaves device-mapper waiting for host udev
acknowledgements in the CSI container's IPC namespace. Initial attempts exposed
this and left four own refresh processes waiting on semaphore cookies. After
exact PID/command checks, those four cookies were completed in their originating
CSI IPC namespace; no unrelated cookie was changed. A user-approved temporary
hostPID Pod with only CAP_KILL had also signalled two exact own PIDs and was
removed. No pending own udev cookie remained after repair.

Trim is invoked from the owning Longhorn manager against its own Pod IP, because
its API is not listening on loopback and service-proxy traffic was unavailable.
NetworkPolicies were not changed. No new long-lived privileged workload was added.

Backups created before this correction still restore mail successfully, but their
LUKS headers may not contain the persistent discard flag. Inspect and run the
same authorized repair after restoring such a backup or provisioning a new
replacement volume. Future backups include the corrected header state.

## Scheduling and verification

- mail-encrypted, queue-encrypted, rspamd-encrypted: trim-daily-a, 00:05 UTC.
- valkey-mail-encrypted: trim-daily-c, 00:45 UTC.
- Labels were already present on PVCs and actual Longhorn volumes; none needed
  to be added. The next scheduled nightly run has not yet been observed.
- Only the two confirmed failed Job records trim-daily-a-29947685 and
  trim-daily-c-29947725 were removed after all four offending targets passed real
  trim. Other Job histories were preserved.
- A 30-minute silence a91a840a-c156-461c-aa59-833e341c9448 matched only KubeJobFailed
  for these two exact Job names in longhorn-system. It was explicitly expired
  after verification; unrelated alerts remained visible.

## First scheduled encrypted backups

Every first overnight backup completed without an error on 2026-12-10.
Times below are the backupCreatedAt timestamps in Prague (UTC+1);
all four backups were observed in Completed state.

| PVC | Backup timestamp | Backup |
| --- | --- | --- |
| rspamd-encrypted | 02:05:29 | backup-089d29e647484512 |
| mail-encrypted | 03:05:42 | backup-af3d21baeb4c45cc |
| queue-encrypted | 03:05:54 | backup-b064dcf27baa4451 |
| valkey-mail-encrypted | 04:06:31 | backup-a1145d6c8f044852 |

Each schedule retains 20 copies despite retain31 in its job name. The backup
target and old retained plaintext PVCs/backups were unchanged. The overnight
copies above were not separately restore-tested; the encrypted real-mail restore
and full content-hash comparison were performed during the preceding migration.
