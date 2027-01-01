# Cryptography inventory, 2027-01-01

Scope: home-k8s (Talos 1.14.8, Kubernetes 1.37.1), its public DNS and the
operator workstation. Excluded the inactive lenka sandbox. This baseline
distinguishes observed handshakes, public metadata, configuration and unknowns.
It does not certify every application protocol or every client.

[USG guidance](https://www.nsa.gov/Press-Room/Press-Releases-Statements/Press-Release-View/Article/4687735/usg-follow-up-joint-statement-on-post-quantum-cryptography/)
and [NIST timelines](https://csrc.nist.gov/projects/crypto-transitions) guide
priorities here. Track signatures independently from key agreement. A hybrid
handshake protects session key establishment while authentication may still
depend on a classical CA. No compromise inferred.

## 1. Recovery and stored data

- **etcd** — [rehearsal and transition gates](talos-etcd-backup.md#hybrid-age-rehearsal-2027-01-01).
  The job now targets a single hybrid recipient. Historical copies remain classical.
- **Shared recovery key dependency** — the initial 16 local age files across talos-backup
  and openbao-recovery had X25519 as the first stanza, including historical
  machine configurations, Kubernetes Secrets and OpenBao recovery material.
  tools/openbao/consumer.py and tools/bootstrap/openbao_tls_transition.py use
  Talos recovery paths. Keep the existing identity usable. See the [verified hybrid transfer set](talos-etcd-backup.md#offline-transfer-set-2027-01-01)
  for later updates. Physical separation remains pending.
- **API storage** — all three API servers specify encryption provider configs.
  The active provider order, coverage and rewrite state were not inspected.
  Protect machine configuration recovery separately from etcd.
- **Longhorn** — 7/70 volumes have spec.encrypted=true (mail and Nextcloud).
  Both configure AES-XTS with 512 bits of combined key material. The other
  63 lack Longhorn encryption, including volumes in OpenBao, Bitwarden,
  Keycloak and Immich. This flag cannot establish application or disk encryption.
  S3 backup target observed. Verify confidentiality and independent restore
  per backup class before changing storage. HDD mount code specifies LUKS2.
- **Host** — three Btrfs crypt mappings observed. Five top-level .gpg files
  in the recovery repository have RSA recipient packets. Public GnuPG ring
  shows RSA-3072 signing and encryption keys. Packet type alone does not
  identify the recipient. Preserve access to historical ciphertext.

## 2. Live TLS and signing inventory

Desktop OpenSSL 4.0.4 negotiated TLS 1.3 X25519MLKEM768 on all rows below.
Node tests observed public handshakes only, without client authentication.
Ingress names and mail certificates passed hostname and chain verification.

| Surface | Count | Authentication observed |
| --- | ---: | --- |
| Traefik, private and registry Ingress | 43 resources, 40 unique hosts | 40 RSA-2048 leaf keys, SHA-256/RSA signatures |
| SMTP STARTTLS 25 and 587, IMAPS 993 | 3 | RSA-PSS SHA-256 handshake signatures. Port 465 unavailable |
| Talos API 50000 | 3 | Ed25519 |
| Kubernetes API 6443 | 3 | ECDSA P-256, as is the current admin client certificate |
| etcd client 2379 | 3 | ECDSA P-256 |
| kubelet 10250 | 3 | RSA-2048 |

Repeat using unique Ingress rule hosts and node InternalIPs from kubectl.
Use openssl s_client with SNI, -verify_hostname and -verify_return_error for
web hosts, -starttls smtp for submission and SMTP. Inspect the first peer
certificate with openssl x509 -noout -text. Do not retain session dumps.
Check actual workload clients independently, including older mobile clients.

| Trust or signing system | Evidence and follow-up |
| --- | --- |
| Kubernetes CA | Public kube-root-ca.crt P-256 expires 2036-05-10. Plan supported Talos rotations separately for Kubernetes, etcd and machine trust. |
| OpenBao | [ML-DSA-65 root and backend leaf](migrations/openbao-internal-tls/MLDSA.md) active on both listeners since 2027-01-01. All 38 ESO stores retain P-256 rollback trust. Public ingress remains RSA. |
| cert-manager | 46/46 Certificates Ready, comprising 41 ACME, three OpenBao and two GoDaddy webhook certificates. Webhook CA and serving keys are 2048 bits. 53 TLS Secrets overall. Counts do not establish a one-to-one mapping. |
| Kubernetes service accounts | API JWKS publishes RS256, RSA-4096. Check external token verifiers before rotation. |
| Keycloak master | JWKS publishes RSA-2048 RS256 signing and RSA-OAEP encryption keys. Check actual client overrides and other realms independently. |
| DNS and mail | andreybondarenko.com DNSKEY and DS algorithm 13 (ECDSA P-256), DS digest type 2. DKIM selector mail has a 2048-bit public key. No positive DNSKEY/DS result for shaman007.com in this check. Coordinate DNSSEC changes with provider and registrar. |
| SSH | Workstation public identities Ed25519-SK and RSA-2048/4096. Host public files ECDSA-256, Ed25519 and RSA-3072. Effective github.com client config prefers mlkem768x25519-sha256. Actual negotiated SSH sessions, remote host keys and agent contents unverified. |
| Git and releases | Effective Git signing enabled, OpenPGP format. sign-release.yml uses Cosign OIDC sign-blob and verify-blob. Verify actual release bundles and image signatures separately. No SOPS envelopes detected in scanned YAML. |

## 3. Remaining boundaries

- **Network** — Cilium reports VXLAN tunnelling. No WireGuard or IPsec enable
  settings observed in its ConfigMap or agent arguments. Confirm actual node
  encryption before relying on it. Gluetun separately configures WireGuard.
  Verify endpoint support and PSK policy without collecting peer secrets.
- **Application traffic** — edge TLS ends at ingress. Only three Ingress
  objects explicitly set HTTPS via the server scheme annotation, and an
  OpenBao Service specifies HTTPS. Other ports and annotations alone cannot
  prove plaintext. Check both ends of internal HTTP/gRPC, database and cache
  connections, etcd peer traffic, SMTP delivery and backup-rsync separately.
  Postfix inbound TLS is opportunistic in mail/config-map-main-cf.yaml.
- **Coverage gaps** — include application-managed keys (especially Matrix,
  Bitwarden and federation), hardware tokens, ACME accounts, admission
  webhooks, host disk recovery, external VPN peers and offsite backups in
  owner-specific checks. No global exclusion of DSA, obsolete DH or
  pairing-based cryptography is possible from these observations.

Prioritize independent offline key custody, historical recovery archives,
long-lived P-256 and Ed25519 trust dependencies and DNSSEC. Keep RSA and
larger curves on the migration list. Do not replace supported hybrid key
exchange with classical-only curves as a side effect of changing signatures.
