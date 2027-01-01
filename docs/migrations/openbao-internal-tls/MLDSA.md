# OpenBao backend ML-DSA-65 cutover, 2027-01-01 UTC

## Order and scope

1. `6a453d1d` enabled MLDSAPrivateKeys on the cert-manager 1.22.0 controller
   and webhook. Keep both gates enabled while these Certificates exist.
   [ML-DSA is alpha](https://controller.cert-manager.io/docs/usage/post-quantum/).
2. `008a725b` adopted the separately issued root, Issuer and staging leaf,
   distributed overlapping trust to ESO, Traefik, Prometheus and mount-hdd,
   and added an alternate Raft retry_join for future starts. The StatefulSet
   uses OnDelete. No OpenBao Pods were replaced to reload Raft settings.
3. `7984914b` changed the mounted Certificate to MLDSA size 65, PKCS8,
   rotationPolicy Always. Same SANs, Secret, listener paths and ports.
   No changes to the public ACME certificate, seal, storage encryption,
   authentication roles or KV data. Keep the P-256 issuer available for rollback.

All three Raft voters and their Longhorn volumes were healthy at cutover.
The new certificate was issued at 18:35:02. Both listeners on each Pod
reloaded between 18:36:11 and 18:36:32. All six served the same leaf under
the new root alone, verified for both the active Service DNS name and the
Traefik SNI. Original Pod UIDs and restart counts were unchanged.
Use the pinned Vault provider 5.14.0 for OpenTofu. Version 5.11.0 failed
ML-DSA in the isolated test. The HDD client passed a real verified HTTPS
health request without closing any disk mappings.

## Checks and rollback

The private directory `~/.local/state/openbao-internal-tls/2027-01-01-mldsa/`
contains the pre-change Raft snapshot, old PKI, new CA and staging keys, and
new active pair as separate hybrid age archives. The identity is
`~/.config/talos-backup/age-mlkem-20270101.key`. Preserve the identity and
archives independently offline. The workstation alone is one failure domain.
Decryption, snapshot inspection and certificate/key matching were checked.
No Raft restore or live rollback was performed.

From the repository root, verify without printing private material:

```sh
d="$HOME/.local/state/openbao-internal-tls/2027-01-01-mldsa"
"$d/rollback.sh" --check
python3 tools/bootstrap/probe_openbao_tls.py --ca-file "$d/openbao-mldsa-root.pem" \
  --hostname openbao-active.openbao.svc.cluster.local
python3 tools/bootstrap/probe_openbao_tls.py --ca-file "$d/openbao-mldsa-root.pem"
```

For a planned rollback publish the previous Certificate spec from
`008a725b` with its corresponding test expectation. Preserve both roots.
For an authorized emergency when Git reconciliation is too slow, the local
`rollback.sh --restore-p256` uses kubeconfig and age independently of
OpenBao. It pauses only openbao-custom and restores the old Certificate
spec and backed-up TLS data. Check the original leaf expiry first.
If expired, reissue via the retained CA instead of restoring expired data.
Do not restore Raft to fix a TLS problem.

Verify both probes using old-root.pem, then check login, all ESO refresh
timestamps, Prometheus and the Raft voters. Publish the matching Git revision,
remove the temporary skip-reconcile annotation and verify Synced/Healthy.
Do not use the historical 2026 ACME rollback script.

## Follow-up

Retain overlapping trust for at least 48 hours and until independent recovery,
a future-start Raft join and all consumers are confirmed. Removing the old
root, retiring old resources and revoking keys are separate decisions. The
staging and rollback Certificates remain managed by cert-manager.

Scoped Alertmanager silences (created for 30 minutes, removed early, expiry
verified across three replicas):

| Scope | ID | Scheduled expiry | Removed |
| --- | --- | --- | --- |
| cert-manager controller and webhook readiness | ac12ae5c-1cf8-4194-839c-70fef4ae4481 | 18:55:27 | 18:27:55 |
| mount-hdd readiness during trust update | 44b5ecb0-28aa-4d19-9524-8f22f85b092c | 18:59:58 | 18:32:18 |
| OpenBao metrics target during TLS reload | f5b67fdf-4bbf-4a80-b32d-c542d4953d9a | 19:04:10 | 18:37:33 |
