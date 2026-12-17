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

## Non-root image

On 2026-12-17 the signed image pinned in the Deployment passed an isolated
network capability test and two live Recreate rollouts. Both network processes
ran as UID/GID 1000 with only NET_ADMIN. The Pod used separate key projections.
HTTP and HTTPS proxy traffic worked, including IPv6, and the leased port had
matching TCP and UDP DNAT and FORWARD-chain rules. The desktop peer
had no handshake during testing, so end-to-end Transmission ingress remains untested
on this image. The test ended by restoring the Git-managed Deployment.

Keep `ndots: 1` for Gluetun. With the cluster default of 5, lookups tried the
cluster search suffixes first and requests to public hostnames took about 17
seconds. Repeating the same requests with 1 took less than 0.3 seconds.

Build [the pinned derivative](../tools/gluetun/Containerfile) before syncing
the Deployment. From the repository root, use a fresh immutable build tag and
the existing authenticated signing environment on the approved builder.

```sh
image="harbor.andreybondarenko.com/library/gluetun-nonroot:${BUILD_TAG:?}"
podman build --pull=always -t "$image" tools/gluetun
bash tools/supply-chain/publish-image.sh "$image"
```

Pin the verified digest in all three image references. The image pre-creates
UID and GID 1000. Keep the two network containers on the image entrypoint.
Containerd clears ambient capabilities, so the file capability on
`vpn-exec` and the Pod capability limit must both permit NET_ADMIN.
The launcher carries that capability across exec to the firewall and routing
commands. Check it survives the build, registry and node snapshotter. Verify
PID 1 has UID 1000, NoNewPrivs 1 and only bit 0x1000 in CapEff and CapAmb.
A failed capability check must block rollout.

The unprivileged init container bypasses the launcher. It creates a traversable
status directory and a private writable resolver file for Gluetun. The gateway
and VPN mount separate read-only Secret projections with group access through
fsGroup 1000. Neither process needs a writable root filesystem.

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
The local desktop Transmission now uses a separate WireGuard ingress into this
Pod, not the HTTP proxy. `wireguard-gateway` accepts only the authenticated desktop
peer on UDP NodePort 31820, restricted to source `192.168.30.79/32`, forwards only
through Proton `tun0`, and NATs `10.77.240.2/32`. Its ingress key is delivered as
`ingress.conf` from OpenBao `kv/gluetun` field `ingress_wg_conf`. The separate client
configuration is in `kv/desktop/transmission-vpn`, consumed only by the desktop
launcher. These keys are independent of the Proton identity.

The local Flatpak launcher, namespace helper, OpenBao profile and restore steps
are tracked in `/home/shaman007/git/dotfiles/docs/transmission-vpn.md`. Desktop
IPv4 TCP/UDP use the existing Proton tunnel; desktop Transmission IPv6 is blocked
because Pod IPv6 forwarding is disabled. Local download/resume data stays on the
computer. The namespace has only loopback and WireGuard, with no veth/direct
internet route. Default Flatpak launches have networking disabled; the custom
launcher shares only the isolated namespace. Reboot recreates the namespace on
launch; expired Bao sessions initiate the existing login flow.

The script checksum annotation causes
rollout when the forwarding script changes. The script tolerates repeated starts.
Do not grant SYS_MODULE or privileged mode; use the existing Talos WireGuard
kernel support. The gateway needs only NET_ADMIN and at least 32Mi memory.

## Initial rollout

Live changes require authorization. Argo CD automatically syncs and self-heals.

1. Recheck cluster connectivity, Harbor access and admission. Namespace `gluetun`
   must permit NET_ADMIN and the exact `/dev/net/tun` CharDevice mount;
   the container itself is not privileged, has no host network and does not mount
   a service-account token. Restricted/audit warnings remain visible. Do not
   introduce unverified blanket Kyverno exceptions.
2. Reconcile the namespace and AppProject destination, then sync the application.
   Sync waves create the ServiceAccount, SecretStore and ExternalSecret before
   the Deployment. Verify both SecretStore and ExternalSecret are Ready and
   compare the projected configuration in memory without displaying it.
3. Verify startup, DNS, HTTP CONNECT and the forwarded port as described below.
   Confirm that the gateway can read only ingress.conf and the VPN can read
   only wg0.conf. Do not print the contents.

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

## Incoming Transmission peer port

Proton NAT-PMP is enabled in the existing WireGuard identity. The custom provider
uses VPN_PORT_FORWARDING=on and VPN_PORT_FORWARDING_PROVIDER=protonvpn. Gluetun
renews the provider lease automatically. The status path is /tmp/forwarded_port.
The process and the target file owner both use UID/GID 1000, so updating
ownership does not require CHOWN.

The gateway reads the live GET /v1/portforward API and forwards exactly that
TCP/UDP port from tun0 to 10.77.240.2 with the same destination port. Dedicated
TRVPN_DNAT/TRVPN_IN chains replace their old port rules when the lease changes;
an invalid or absent lease clears them. The desktop's return traffic follows its
existing isolated WireGuard route. No peer-port NodePort or LAN firewall rule is
required. Do not redirect to an unrelated fixed local peer port: Transmission
must announce the actual public port.

control.toml grants only GET /v1/portforward without a second password, reached
through the authenticated desktop WireGuard tunnel. INPUT permits port 8000 only
on wg-local from 10.77.240.2; there is no Service for it. Other control routes
remain authenticated (401 verified). The desktop synchronizer runs in the same
network namespace and talks to Transmission RPC only on namespace loopback.
Its permanent units, settings and restore procedure are in dotfiles docs/transmission-vpn.md.

Publishing to main triggers automated reconciliation. Verify the signed image
and the non-root capability checks before publishing.
