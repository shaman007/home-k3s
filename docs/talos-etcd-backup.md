# Talos etcd backup

## Active configuration

Hourly at minute 17 UTC, `talos-backup/talos-backup` takes an etcd snapshot,
compresses it with zstd, encrypts it with hybrid age (ML-KEM-768 + X25519)
and uploads to SeaweedFS bucket
`talos-etcd`, prefix `home-k8s/`. The CronJob is enabled. The count-based
[backup retention policy](backup-retention.md) keeps the newest 20 completed
encrypted snapshots using a separate 15-minute consumer. Remove the previous
30-day bucket lifecycle when activating this policy. Twenty hourly snapshots
cover about 20 hours; this is not a 20-day retention window.

The dedicated S3 writer has `Write` and `List` scoped to `talos-etcd`, not the
administrative credentials. SeaweedFS's coarse Write permission also covers
object deletion; this is not an append-only/immutable backup destination.
The separate `talos-etcd-recovery` identity has Read and List only on this
bucket. Its credentials live in OpenBao KV `talos-etcd-recovery` outside
the writer's ExternalSecret. Use an authorized recovery consumer over HTTPS.
Preserve independent downloaded copies for an outage of OpenBao or S3.

OpenBao KV `talos-backup` contains `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`
and `AGE_RECIPIENT_PUBLIC_KEY`. The `talos-backup` policy and
`external-secrets-talos-backup` Kubernetes auth role restrict access to this KV
path and `talos-backup/vault-auth`. External Secrets reconciles
`talos-backup-config` every 15 minutes. No private age identity is in Kubernetes,
OpenBao, or this repository.

Talos API access is enabled on all three control planes, with the generated
`talos-backup-secrets` credential restricted to `os:etcd:backup`. The backup
connects through the generated `default/talos` service. Cilium requires the
additional host/remote-node entity allowance on TCP 50000: node ipBlock rules
alone timed out in the initial live test. The S3 ingress allowance is in
`seaweedfs/network-policy-seaweedfs-allow-ingress-from-talos-backup.yaml`.

The Talos API uses ML-DSA-65. See [Talos API recovery](talos-api-recovery.md)
before replacing a node, changing client versions or rotating its CA.

Prometheus alerts on absence of a successful CronJob run for two hours and on
suspension. The existing KubeJobFailed rule handles failed jobs. Successful job
completion is the freshness signal; a separate S3 object inventory exporter is
not configured. Alert delivery uses the existing Alertmanager route and has not
been tested with an injected notification by this repair.

## Recovery key and independent copy

Workstation paths under `~/.config/talos-backup/` (0700, files 0600):

| Generation | Identity | Public recipient |
| --- | --- | --- |
| Hybrid, 2027-01-01 cutover | `age-mlkem-20270101.key` | `age-mlkem-20270101.recipient` |
| Classical, historical archives | `age-key.txt` | `age-recipient.txt` |

Keep both. OpenBao writes use only the hybrid recipient. Original archives still need the old key.
Use `age-inspect` to identify the format before choosing a key.
The temporary recovery envelope `~/.local/state/talos-backup/talos-etcd-age-mlkem-20270101.txt.age`
requires the old identity. It shares the workstation's failure domain and
exposes the new identity to the security limits of the old key if obtained.
A separately wrapped copy is in the transfer set below. Independent offline
custody is pending. Keep private identities out of Git, logs and cluster configuration.

### Offline transfer set, 2027-01-01

Transfer `~/.local/state/offline-recovery-20270101/` and
`~/.config/talos-backup/offline-unlock-20270101.key` to **separate** protected
media. The latter is the only key needed to open the recovery envelope inside
this set. It grants access to the working hybrid identity and all its archives.
The original envelope outside this set remains accessible with the old key.
Preserving originals also preserves their exposure to classical key recovery.

Verify the SHA-256 of `SHA256SUMS` against the trusted workstation copy before
running `bash verify.sh /path/to/offline-unlock-20270101.key` on an isolated
Linux host with age 1.3.2 and memory-backed /dev/shm. See README.txt in the set.
The 55 local archives comprise 40 re-encrypted and 15 already hybrid files.
This is a fixed local inventory, without subsequent S3 snapshots or live updates.
An isolated test restored all 30 etcd snapshots with etcdutl 3.7.1, checked
both LUKS2 key/header pairs and inspected both Raft snapshots and their
internal checksums. A Raft restore still requires matching unseal material.

OpenBao recovery tools prefer a sibling `hybrid/` copy of the same name for
the initialization archive, Kubernetes mirror and historical backend TLS.
Keep these copies separate from the offline set. A corrupt preferred copy
stops recovery. Original X25519 files remain readable in their original
location when no preferred copy exists.

A verified encrypted snapshot and non-secret `verification.json` are under
`/home/shaman007/.local/state/talos-backup/`, also protected with owner-only
permissions. This is an independent off-cluster copy taken during repair;
**automatic off-cluster replication is not configured**. Repeat the download
before disruptive cluster maintenance and retain the matching age identity.
Keep the snapshot checksum and verification metadata with the encrypted copy.

## Validation performed on 2026-10-26

- Scoped OpenBao auth, SecretStore and ExternalSecret reconciled successfully.
- S3 identity listed its own bucket; unrelated-bucket listing and anonymous object
  access were denied with HTTP 403.
- A one-off job and then a scheduler-created job completed after fixing the
  Cilium egress rule. The scheduled run completed at 15:18:50 UTC.
- Retrieved a nonempty `.snap.zst.age` object from S3 and verified age encryption.
- Decrypted on the workstation using its dedicated key, and decompressed with zstd.
  Decrypted snapshot data remained in memory, never in a persistent plaintext file.
- Checksum-verified upstream etcdutl v3.7.1 reported snapshot revision 123324221,
  6997 keys and size 1583857664 bytes for the first successful test snapshot.
- `etcdutl snapshot restore` succeeded in an isolated mode-0700 tmpfs directory;
  the temporary restored data was removed afterward. No production restore,
  reset, bootstrap, or etcd membership change was performed.
- Prometheus rules passed the running version's `promtool check rules`; both
  backup alerts loaded with health `ok`, state `inactive`, and live CronJob
  success and suspension metrics were present.

This validates encryption/decryption and etcd snapshot integrity/restoration.
It is not a full disposable Talos-cluster recovery rehearsal, and does not prove
recovery after loss of all hosts or the SeaweedFS disk.

## GitOps handoff

The 2026 repair pause has ended for `talos-backup`. The 2027 change
used the existing public recipient field and required no change to the
CronJob, ExternalSecret mapping, schedule or Argo CD controls.

OpenBao KV/auth policies and SeaweedFS identities/lifecycle are external state:
restoring Kubernetes manifests alone does not recreate them. Preserve them in
secure recovery material. The filer persists the S3 identity; the S3 startup
script updates admin/anonymous identities without deleting the backup identity.

## Storage and disaster-recovery limits

SeaweedFS data lives at `/var/mnt/storage-new/pool/data/k8s/seaweedfs` on `talos-d4h-k5m`,
on the same disk as Plex videos. Loss of that disk loses the local bucket copy.
Snapshots contain Kubernetes API state, including Secrets; they do not contain
PVC contents, hostPath data, Talos machine configuration, or recovery keys.
Keep existing Longhorn/application/media backups and complete Talos recovery
material independently of the cluster.

The S3 service runs inside Kubernetes. If only the bucket copy is available after
complete control-plane loss, recover a copy of the storage disk and compatible
SeaweedFS master, volume, filer and S3 components on a separate recovery host.
That disk-level retrieval procedure still needs a rehearsal. A downloaded,
verified off-cluster encrypted snapshot avoids relying on a running production
S3 service for that recovery attempt.

For full Talos recovery, follow the version-matched disaster-recovery procedure
in a disposable cluster first, including revision-bump/watch-cache requirements.
An etcdutl restore test alone is not a reason to bypass that rehearsal before
network renumbering.

References: <https://github.com/siderolabs/talos-backup> and
<https://docs.siderolabs.com/talos/v1.14/disaster-recovery/disaster-recovery>.

## Hybrid age rehearsal, 2027-01-01

[Cryptography inventory](cryptography-inventory.md) records related trust dependencies.
The talos-backup Argo application was Synced/Healthy without a reconciliation
pause. ExternalSecret was Ready. The hourly job succeeded at 14:17:25 UTC.
The synchronized public recipient matched the workstation X25519 recipient.
The dedicated writer listed the 14:17:01 object but GetObject returned
AccessDenied. Keep the writer scoped. Use a separate authorized recovery
reader for verification. The in-cluster S3 endpoint uses HTTP after age
encryption. Review transport protection separately.

The running image pinned at sha256:a471cdd8df6b86b51e5de8dc34699a894168eae5eff265651e91f150088bb72e
contains filippo.io/age v1.4.0 and hybrid parsing symbols. This is evidence
of library support. The isolated producer test below subsequently confirmed compatibility.

### Repeat the isolated test

Use a trusted workstation with age 1.3.2 or compatible, zstd, verified
etcdutl 3.7.1 on PATH, private memory, disabled or protected swap and enough
/dev/shm for two compressed copies, the uncompressed database and restore.
The input must be a trusted compressed encrypted snapshot.

```sh
bash tools/verify_etcd_age_hybrid.sh "$snapshot" "$identity"
```

The script generates an ephemeral hybrid identity, re-encrypts the compressed
bytes, checks the stanza, decrypts and compares bytes, then checks status and
restores with normal integrity checks. Only metadata goes to stdout. Temporary
files are removed on exit. Check for residual tmpfs data after forced termination.

The 2026-11-16 15:17:01 UTC local archive passed with revision 142050616,
10353 keys and 1583857664 bytes. No production cluster was bootstrapped.
The trial identity was discarded. This did not migrate any retained object.

### Rotation procedure

1. Obtain separate scoped recovery read access. Verify a recent scheduled
   object with the existing identity and retain an independent encrypted copy.
2. Generate a dedicated persistent hybrid identity on a trusted recovery host
   using age-keygen -pq. Verify independent offline custody and recovery before
   use. Keep the classical identity and its paths intact for old snapshots
   and OpenBao recovery. Never send a private identity to the cluster.
3. With authorization, test the pinned producer against an isolated prefix
   outside home-k8s/ with no production retention job. Verify the only age
   recipient is hybrid. Decrypt using the offline copy, decompress and perform
   an isolated etcdutl restore. Stop on any incompatibility.
4. After approval, change only AGE_RECIPIENT_PUBLIC_KEY in OpenBao KV
   talos-backup, preserving AWS fields. Verify ESO convergence, then check
   the next scheduled upload and repeat the independent restore. Do not
   add a parallel X25519-only recipient as a fallback.
5. On failure restore the previous public field, confirm reconciliation
   and verify a new classical snapshot. Preserve both identities for their
   respective backup generations. Do not prune old recovery copies as part
   of this change.

## Hybrid cutover, 2027-01-01 UTC

All 20 pre-cutover bucket objects were downloaded under
`~/.local/state/talos-backup/hybrid-20270101/classic/`, authenticated with
age and tested with zstd. Local SHA256SUMS covers this set. Normal bucket
retention still rolls old objects out. The 14:17:01 object restored at
revision 181045221 with 9236 keys.

An isolated Job from the same CronJob template wrote the 15:01:02 snapshot
under `hybrid-test-20270101/` outside count-based retention. Its single
hybrid recipient was checked and recovery via the emergency envelope restored
revision 181069804 with 9229 keys. The old identity alone failed as expected.
Retain that test object separately until cleanup is approved.

The OpenBao KV update from version 1 to 2 changed only the public recipient.
The AWS fields compared equal and External Secrets synchronized the new value.
To check a newly downloaded production snapshot without first re-encrypting it,
use the same isolated workstation prerequisites as above:

```sh
bash tools/verify_etcd_age_hybrid.sh --verify-production "$snapshot" \
  "$HOME/.config/talos-backup/age-mlkem-20270101.key"
```

This mode requires exactly one hybrid recipient. It authenticates and
decompresses the original file and runs an isolated etcdutl restore.

The scheduled Job at 15:17:00 completed at 15:17:31. Its 15:17:01 object
(69245110 bytes) had one mlkem768x25519 recipient. The original identity
alone failed. Both the unwrapped emergency copy and the working identity
restored revision 181090215, 11179 keys, hash 409119887 and 1583857664 bytes
in isolated tmpfs. The encrypted object and verification metadata are under
`~/.local/state/talos-backup/hybrid-20270101/scheduled/`. This test covers
snapshot recovery only. No live etcd members were changed.

Argo CD was Synced/Healthy. Alertmanager silence
`646a2a26-7d8d-4226-b8ae-f075625fc0a8` covered only scheduler freshness and
suspension during the migration. It was set to expire at 15:52:59 and
removed at 15:18:23, confirmed expired on all three replicas.
