# Proton VPN HTTP proxy

WireGuard configuration is stored in OpenBao `kv/gluetun`, field `wg0_conf`.
External Secrets projects it into Secret `gluetun-wireguard` as `wg0.conf`, mounted
read-only at `/gluetun/wireguard`. No PVC or configuration-loader Pod is needed.
The original downloaded configuration remains outside Git.

OpenBao ACL `gluetun` grants read only to `kv/data/gluetun`. Kubernetes auth role
`external-secrets-gluetun` is restricted to `vault-auth` in namespace `gluetun`,
audience `vault`, with no default policy. The ACL also permits `auth/token/lookup-self`, required
for ESO provider validation. The role and ACL were provisioned on
2026-12-08; the secret was written with CAS=0 and read-back compared in memory.
Deployed through Argo CD at revision `35fd1bcefd19596ed74bea0c0d025a1bf0043798`.
The ESO Secret was compared in memory with the source file. HTTP/HTTPS proxy
requests from the computer and an allowed Pod on another node returned VPN IPv4
`159.26.111.15` (direct desktop IPv4 was `81.19.4.105`); IPv6-only HTTPS returned
`2a02:6ea0:1201:6187::23`. These are observed addresses, not fixed contracts.
A fresh unlabeled client Pod on another node was blocked (bounded 8-second
connection test); all temporary diagnostic Pods and the test port-forward were
removed. Removing a label from an existing client did not immediately revoke its
traffic; do not treat label removal as immediate connection revocation. A deliberate
tunnel-failure/recovery test remains unperformed. DNS routes and IPv6 routes point
to `tun0`; both Gluetun OUTPUT chains default to DROP.
The Deployment requires a writable root filesystem because startup creates its
internal user in `/etc/passwd`; only NET_ADMIN is added, without privileged mode.
The live Deployment has this fix; publish this repository change before another
Argo sync to avoid restoring the original failing read-only-root setting.

The exact downloaded peer is used with the `custom` WireGuard provider.
NetworkPolicy permits only UDP to `62.93.165.209:51820` outside the Pod, so DNS,
HTTP and HTTPS destinations must travel inside the tunnel. Keep the peer rule
aligned with the configuration when replacing it. No DNS egress exception or
`FIREWALL_OUTBOUND_SUBNETS` bypass is configured. Gluetun's firewall stays enabled.

This is an HTTP proxy with HTTPS CONNECT support, not SOCKS or a transparent
gateway. Applications must support an HTTP proxy. Other Pod traffic is unaffected;
client-side egress policies are needed if those applications must never bypass it.

Transmission on the desktop is not covered by this HTTP proxy: its web proxy
settings do not tunnel peer connections, DHT or UDP tracker traffic. Do not claim
that HTTP_PROXY/HTTPS_PROXY protects its torrent traffic. For that requirement,
use a desktop network namespace with a VPN and kill switch, or run Transmission
in the same Pod network as Gluetun (which moves downloads into the cluster).
No desktop Transmission settings have been changed.

## Initial rollout

Live changes require authorization. The Argo Application uses manual sync.

1. Recheck cluster connectivity, Harbor access and admission. Namespace `gluetun`
   permits the VPN's UID 0, NET_ADMIN and exact `/dev/net/tun` CharDevice mount;
   the container itself is not privileged, has no host network and does not mount
   a service-account token. Restricted/audit warnings remain visible. Do not
   introduce unverified blanket Kyverno exceptions.
2. Reconcile the namespace and AppProject destination, then sync the application.
   Sync waves create the ServiceAccount, SecretStore and ExternalSecret before
   the Deployment. Verify both SecretStore and ExternalSecret are Ready and
   compare the projected configuration in memory without displaying it.
3. Verify Deployment readiness and tunnel traffic. Image pull, admission, NET_ADMIN sufficiency and the writable-root
   startup fix have been verified live. Keep the Pod root filesystem writable
   unless a separately tested replacement for internal user creation is added.

To recreate OpenBao access for this application with an authorized admin session:

```sh
bao-desktop admin -- vault policy write gluetun gluetun/openbao-policy.hcl
bao-desktop admin -- vault write auth/kubernetes/role/external-secrets-gluetun \
  bound_service_account_names=vault-auth bound_service_account_namespaces=gluetun \
  audience=vault token_policies=gluetun token_no_default_policy=true \
  token_ttl=1h token_max_ttl=24h
```

To replace the configuration, write the file directly using `vault kv put`
`wg0_conf=@/absolute/path.conf` through the administrative wrapper; use CAS with
its currently observed version. Never print the file or place its contents in
arguments. Update the NetworkPolicy endpoint if the peer changes. Restart the
Deployment after External Secrets has refreshed: changing the mounted file alone
does not prove Gluetun has reloaded its configuration.

## Clients

Add this label to the client Pod template:

```yaml
networking.andreybondarenko.com/proton-proxy-client: "true"
```

Set `HTTP_PROXY` and `HTTPS_PROXY` to
`http://gluetun.gluetun.svc.cluster.local:8888`. Both use an `http://` URL because
HTTPS uses CONNECT. Set application-specific `NO_PROXY` for internal destinations
as needed. Client namespace egress policies must separately allow this Service.
The label grants proxy access; limit who can label/create Pods if that is a boundary.

On the computer, initially use an authenticated Kubernetes port-forward:

```sh
kubectl port-forward -n gluetun service/gluetun 8888:8888 --address 127.0.0.1
curl --fail --proxy http://127.0.0.1:8888 https://api.ipify.org
```

Configure the browser/application HTTP and HTTPS proxy as `127.0.0.1:8888`.
Keep the port-forward running. It exposes nothing on the LAN and requires no
proxy password. Pod network policy does not secure API-authorized port-forward;
Kubernetes RBAC controls that access. A permanent LAN LoadBalancer remains pending
live address availability, source allowlist and routing checks.

## Acceptance and rollback

Verify HTTP and HTTPS from a labeled client Pod and through the computer's
port-forward; compare the egress IP with the direct connection. Confirm an
unlabeled Pod cannot connect. Inspect DNS/IPv6 paths and Cilium flows; prove the
outer Pod traffic contains only the permitted UDP peer. During an authorized
failure test block the tunnel peer and verify proxy requests fail without direct
fallback, then restore and verify reconnection. Readiness alone is insufficient.

Rollback: stop/remove the Gluetun Deployment and Service and restore any modified
client proxy settings/labels. Retain the OpenBao secret unless its deletion is explicitly authorized.
Do not remove the original downloaded file until the deployed tunnel is verified.

References: [WireGuard files](https://github.com/qdm12/gluetun-wiki/blob/main/setup/options/wireguard.md),
[HTTP proxy](https://github.com/qdm12/gluetun-wiki/blob/main/setup/options/http-proxy.md).
