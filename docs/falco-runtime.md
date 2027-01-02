# Falco runtime detections

Falco captures container syscalls on every node with the modern eBPF driver.
Falcosidekick forwards selected events to the existing Alertmanager routes
(Telegram and email) and Loki. It does not block or terminate processes.

## Scope

Only these upstream rules from `falco-rules:5.2.0` are enabled:

| Rule | Detects | Coverage limit |
| --- | --- | --- |
| Terminal shell in container | Shell started with a terminal | Does not cover every non-interactive shell |
| Drop and execute new binary in container | Execution from the container overlay upper layer | Not a general inventory of new scripts, mounted volumes or all executable changes |
| Redirect STDOUT/STDIN to Network Connection in Container | stdin/stdout duplicated onto a network socket | A reverse-shell signature, not every reverse-shell technique |

All three have warning priority. Outputs contain executable/parent names,
container/image, Pod/namespace, node and UID; command arguments and environment
are excluded. Talos host processes identified by the CRI sentinel
`container.id=runtime` are excluded: without this, host CNI execution produces
container alerts with missing Kubernetes metadata. Actual CRI container IDs
remain covered. There are no namespace-wide exclusions.

## Safe redirect diagnostics

The redirect rule additionally emits `proc.pid`, `thread.tid`, `evt.type`,
`evt.rawres`, `fd.num`, `fd.type` and `fd.name`. The socket name contains the
connection endpoints; the syscall result identifies the resulting descriptor
(0/1/2 for this rule). Missing process metadata can still appear as `<NA>`.
No command arguments, environment or generic syscall argument dump is emitted.
The three security detections retain Warning priority. Reviewed pre-exec stdin
exceptions are described below; neither shell nor new-binary detection is excluded.

Sidekick retains every field in Loki JSON and the event text in notification
annotations. These per-event diagnostic fields have empty Alertmanager label
overrides, like the timestamp, so changing PID/TID, syscall result, descriptor
or connection does not create a new fingerprint. Rule, executable, parent,
container/Pod and UID still distinguish events. All detailed events remain
available for comparing repeated Git launches against suspected redirections.

## Automatic repo-server fd context

`Argo repo-server safe process lifecycle` is an additional **Notice** diagnostic
rule, scoped to namespace `argocd`, Pod prefix `argocd-repo-server-` and image
repository `quay.io/argoproj/argocd`. It records clone/fork, dup/dup2/dup3, exec
and process-exit events continuously, so the next Warning can be compared with
its preceding fd setup and the executable that follows. This is diagnostic
context, not proof that every incoming RPC socket is benign. Only the reviewed
pre-exec tuples below are excluded from Warning. Unknown Kubernetes/image metadata
can cause context to be absent.

Both the Warning and diagnostic context include host PID/TID, parent PID,
container PID/TID, process age in nanoseconds and the numeric `oldfd` syscall
argument. Context also includes clone/dup flags. These are explicit field
allowlists: no command arguments, environment, generic syscall argument dump,
I/O buffers or payloads are collected in the output. Fields unavailable for a
particular syscall can be `<NA>`; the failed ten-minute reproduction is not
evidence that the original network descriptor was harmless.

Sidekick sends Notice to Loki only; Alertmanager remains at Warning. Only the
scoped Argo, FRR and Longhorn lifecycle rules have Notice priority. Additional Warning fields are
removed from Alertmanager identity, preserving grouping. There is no additional
BPF process, host mount, credential, or automatic refresh. Scope this temporary
investigation rule back out once the cause is established; check event volume
and sensor/Sidekick drops after deployment. Loki's existing retention applies.

When the next redirect arrives, use its node, container ID, host PID/TID and
event time to query context in the same time window (including after the alert):

```logql
{job="falco"} | json | rule="Argo repo-server safe process lifecycle"
```

Compare `oldfd` with the resulting fd (`evt.rawres`), clone/parent lineage and
subsequent exec for that PID. Use process age/time to avoid PID reuse; do not
infer the child command from the parent process name. Compare the Warning's
socket endpoints with this sequence and Argo RPC logs. If context is missing or
contradictory, keep the security event visible rather than broadening exceptions.

Native routing tests verify Notice reaches only Loki, Warning annotations retain
safe details, and changed parent/PID/fd fields do not split alert fingerprints.
Local validation does not prove runtime collection: after publication, verify
Argo sync, rule loading, actual Notice records in Loki, and no delivery drops.

## Reviewed Go pre-exec stdin exceptions

The 2026-11-28 investigation found the same Go child-start pattern in Argo CD
and MetalLB: a new child still has the parent's short process name, no resolved
executable, and sets up fd 0/1/2 before `execve`. All three captured Argo Warning
PIDs executed `/usr/bin/git` 0.21–0.35 ms after the Warning and exited within a
few milliseconds; nearby Argo logs contain ordinary Git repository operations.
A separate authorized 60-second FRR trace captured 12 complete
`frr-metrics -> /usr/bin/vtysh` launches, including `oldfd=11 -> stdin=/dev/null`
and stdout/stderr pipes, with zero reported drops. The deployed exporter uses
Go `exec.Command(...).CombinedOutput()` without an explicit stdin, whose default
is `/dev/null`:

- [FRR metrics vtysh runner, v0.0.27](https://github.com/metallb/frr-k8s/blob/v0.0.27/cmd/metrics/vtysh/vtysh.go)
- [Argo command output setup, v3.6.3](https://github.com/argoproj/argo-cd/blob/v3.6.3/util/exec/exec.go)
- [Go child stdin setup](https://github.com/golang/go/blob/go1.27.3/src/os/exec/exec.go)

The normal process-launch paths are confirmed. The rare network type is
consistent with incorrect/incomplete descriptor attribution during that pre-exec
window; the specific internal Falco defect has **not** been isolated. No claim is
made that a particular upstream patch fixes these events. The exception is an
explicitly reviewed noise classification, not authentication or proof that every
connection from these workloads is safe.

FRR uses `metallb_reviewed_preexec_stdin` with the common guard
`reviewed_go_preexec_stdin_setup`: successful **dup3 to stdin (fd/result 0)**,
IPv4 TCP, an empty executable path, and process age greater than zero and less
than 1 ms. The duration bounds the observed pre-exec shape.

Every row also pins namespace, Pod prefix, image repository/tag, UID, short
process name, socket direction, client/server IP and server port:

| Workload | Image / UID / process | oldfd | Client -> server | Socket role |
| --- | --- | --- | --- | --- |
| `metallb-system/metallb-frr-k8s-*` | `quay.io/frrouting/frr:10.6.2`, 100, `frr-metrics` | any | `192.168.30.100 -> 192.168.30.100:9141` | client |
| same | same | any | `192.168.30.209 -> 192.168.30.209:9141` | client |
| same | same | any | `192.168.30.242 -> 192.168.30.242:9141` | client |

The post-publication check caught the third-node event at 2026-11-28
09:35:50 UTC on `w386`. Its PID 52612 executed `/usr/bin/vtysh` 189 microseconds
after the Warning and exited normally about 17 ms later. Only the exact
`192.168.30.209 -> 192.168.30.209:9141` pair was added for that verified shape;
the common pre-exec and all other FRR constraints remain mandatory.

Only the three reviewed FRR node pairs qualify for the Falco macro. A different port, address,
image, UID, stream or process stays alertable. The backup SSH and Longhorn
exceptions remain separate.

Falco normally emits the first matching rule for an event. An excluded FRR event falls through to
`FRR metrics safe process lifecycle` at Notice priority in Loki. FRR diagnostics also keep clone/dup/
exec/exit context scoped to the FRR image/Pod/namespace and process names
`frr-metrics` or `vtysh`; do not discard this context before checking real
post-deployment events. Unexpected connections still hit the original Warning
rule before either diagnostic rule.

### Prometheus scraping FRR on w386

The relay can suppress only the notification for a separate, local scrape.
The Warning remains in Loki. Require the exact message and timestamp, the
same FRR image, tag, UID and pre-exec constraints, and exactly six records
from one child in one container on w386. The child must clone, duplicate
11 to stdin and 13 to stdout and stderr, execute `/usr/bin/vtysh` within
2 ms and exit within 30 ms. The two output descriptors must have empty names.

Require a forwarded Hubble TO_STACK request from the monitoring namespace,
Deployment `prometheus-deployment`, app and service account `prometheus-server`,
to the local host identity on w386 at 192.168.30.209:9141. Match the exact
TCP tuple within two seconds. A Pod address alone never qualifies.

Validation distinguishes native compilation, boundary contracts and runtime
verification. Native Falco validates supported fields/operators. Unit boundary
contracts evaluate the reviewed predicate subset against the six observed
shapes, single-field mutations and missing metadata; their small test-only
predicate evaluator is **not** the Falco engine and does not prove live matching.
Native Sidekick tests prove Notice goes to Loki only and Warning fingerprinting
is unchanged. After publication, verify the exact Argo revision, loaded macros,
Loki Notice preservation and actual Warning suppression on ordinary activity.
A quiet interval alone is not proof that a rare event matched the exception.

## Talos compatibility and permissions

Verified on 2026-11-26: Talos 1.14.7, Kubernetes 1.37.1, kernel
6.18.65-talos, amd64, on `w386`, `talos-qlw-pbh` and `talos-d4h-k5m`.
All nodes expose `/sys/kernel/btf/vmlinux`; modern eBPF attached and processed
syscalls on all three. No Talos configuration change or kernel module is needed.

Pinned components: chart 9.2.2, Falco 0.45.2, container plugin 0.7.6,
falcoctl 0.14.3, Falcosidekick 2.35.1. Rule auto-follow is disabled.

The sensor is a trusted host component: UID 0, BPF/PERFMON/SYS_RESOURCE/SYS_PTRACE
capabilities, Unconfined seccomp, read-only host proc/etc/sysfs and access to the
root-owned containerd socket. It is not a privileged container, but the runtime
socket and capabilities still require a strong trust boundary. Do not copy these
permissions to application Pods. Automatic service account token mounts are disabled. Only the
alert-enricher receives a projected Kubernetes API token for Longhorn checks. Sidekick is non-root, without host mounts or capabilities.

Per sensor: requests 100m CPU/512Mi memory, memory limit 1Gi. Sidekick has two
replicas, each requesting 10m/64Mi with a 256Mi memory limit. CPU is not capped.
At the initial measurement sensors used about 33–52m and 125–185Mi; reassess
under peak workloads. Artifact installation needs HTTPS to ghcr.io and
pkg-containers.githubusercontent.com. Network policies restrict sensor egress
to those registries, DNS and Sidekick; Sidekick can reach DNS, Alertmanager,
Loki gateway, Hubble Relay and the Kubernetes API. Prometheus has narrowly scoped scrape access.

## GitOps ownership

`argocd/application-falco.yaml` combines the official Helm chart with
`falco/values.yaml` and the local accounts, Sidekick and runtime policies.
`application-project-observability.yaml` permits the chart repository.
The monitoring policy Application explicitly includes the Falco policy file;
the existing Loki policy Application includes its new ingress file.

Publish all related changes together. The initial live installation was tested
before publication; a healthy live DaemonSet alone does not prove Argo ownership.
After publication verify the Falco Application revision, Synced/Healthy state,
resource tracking and absence of repeated reconciliation changes. Check the
monitoring and Loki policy Applications too.

## Verification and delivery

```sh
kubectl get pods -n kube-system -l app.kubernetes.io/name=falco -o wide
kubectl logs -n kube-system -l app.kubernetes.io/name=falco -c falco --since=10m
kubectl logs -n kube-system -l app=falcosidekick --since=10m
python3 tools/ops/verify.py argocd
```

Expect one sensor per node, a successful modern BPF probe startup on each node,
increasing `falcosecurity_scap_n_evts_total`, and no sustained increases in
`falcosecurity_scap_n_drops_total` or
`falcosecurity_falco_outputs_queue_num_drops_total`. Prometheus jobs `falco` and
`falcosidekick` should have three and two healthy targets respectively.
Health rules: `FalcoNodeMissing`, `FalcoSyscallDrops`, `FalcoOutputDrops`,
`FalcosidekickDeliveryErrors`. Sidekick metrics are created lazily; no event
counter on an idle replica is expected. Delivery errors also handle the first
nonzero sample of a newly created error series.

Inspect Loki with `{job="falco"}` and match the rule, event time, node and Pod.
A Sidekick HTTP 200 from Alertmanager proves acceptance only. Check the matching
Alertmanager group and Telegram notification errors, and read the actual email
with `himalaya message read --preview` in `INBOX/K8S`. Sidekick sends to the
Alertmanager Service, not independently to every HA peer. Events expire after
900 seconds; this is an event notification path, not a durable delivery queue.

The initial end-to-end test used a temporary non-root, tokenless Python Pod
with no capabilities and a deny-all ingress/egress policy. Three harmless
operations triggered all rules: TTY `/bin/sh` printing a marker, copying busybox
to `/tmp/true` and executing `true`, and temporarily duplicating stdout onto a
TCP loopback socket inside the same Pod. No external reverse shell was opened.
Events at 17:49:56, 17:49:59 and 17:50:02 UTC on 2026-11-26 appeared in Loki,
were accepted by Alertmanager, and were received as email. Telegram transport
reported successful notifications with no errors during the test window;
reading the recipient's Telegram client is a separate confirmation.

For repeat tests use an explicitly approved temporary Pod with the same
restrictions, a short activeDeadlineSeconds, and remove both Pod and policy
when finished. Test a node at a time when changing Talos or Falco versions.
Do not send command lines, environment or test secrets to the notification path.

## Triage and rollback

Check the affected Pod's owner, image and Kubernetes audit exec event before
assuming a shell is malicious. Deployments that legitimately create binaries
may need a narrow rule exception based on a verified process/image pattern;
do not suppress an entire namespace to remove noise.

For probe startup failures inspect BTF, capabilities and read-only mount/socket
paths. For drops inspect node pressure and buffers before increasing limits.
For delivery errors check both sides of namespace policies and receiver logs.
If rolling back, revert the Falco Application/configuration and related policy
and Prometheus changes through GitOps. Removing only live objects while
self-heal is enabled is temporary. Do not remove shared Alertmanager/Loki routes.

## Stable alert identity and runtime package noise

Falcosidekick's Alertmanager-only `extralabels.evt_time` is an empty string.
This overrides the automatically copied per-event timestamp label, so repeated
instances of the same rule/container/process/user share a fingerprint. Pod,
container, image, executable, parent and UID labels are retained: a different
executable or identity still produces a distinct alert. Only Alertmanager label
identity is changed; event time, full sanitized output and every separate event
remain in Loki and in the latest alert annotations.

The Falco-specific Alertmanager route groups notifications by alertname,
priority, actual Kubernetes namespace and Pod, with a 30-second group wait.
Other jobs and the existing critical-priority route keep their current routing.
These controls aggregate repeat events; they do not exclude a namespace, image
or process from any of the three detection rules.

`mastodon/bookmarked-media-sync` now uses a shared, signed runtime image with
ca-certificates, coreutils, curl, jq, kubectl and Immich CLI 3.0.2 installed during
build. Runtime `apk add` and `npm install` were removed. Dependencies are in the
image's lower layer, so ordinary utility execution no longer resembles dropped
binaries. A genuinely copied executable in the writable layer still alerts.

Image source is `bookmarked-media-sync/Dockerfile` in the sibling Dockerfiles
repository. The existing weekly builder discovers it automatically. To prepare
an isolated signed build with the current local source:

```sh
python3 tools/bookmarked-media-sync/prepare_build.py --source ../Dockerfiles > /tmp/bookmarked-build.json
```

The renderer writes an inert Job only. Review it, then submit through the
repository's authorized build workflow. It inherits the existing builder's
credentials/signing references, privileges, architecture, resource limits and
network policy. The small source archive is embedded in the Job to avoid
requiring another ConfigMap; its hash names the build and immutable image tag.
Pin the verified published digest in both CronJob containers.

Publish source changes in both repositories. Argo must apply the CronJob,
Falcosidekick configuration and Alertmanager route. Existing Jobs retain their
old Pod specifications; do not modify a running import to test the new image.
After rollout check a newly scheduled Job and query Loki for its Pod. Historical
alerts remain until expiry. A native Sidekick fixture test confirms deduplication
across event times, distinct alerts for distinct executables, and lossless Loki
forwarding; an isolated tokenless Pod can test normal utilities and a harmless
copied `true` executable without touching Mastodon/Immich data.

### Backup SSH stdout exception

The redirect rule excludes only the confirmed OpenSSH `dup2` stdin/stdout events
for namespace `backup-rsync`, Pod prefix `backup-rsync-`, image
`harbor.andreybondarenko.com/quay/panubo/sshd:1.10.0`, UID 0, matching sshd or
sshd-session executable/parent pairs, IPv4 TCP server socket on port 22 and
client `192.168.30.79`. Review this tuple when the client address or image changes.
Only descriptors 0 and 1 are excluded; stderr and other descriptors stay visible.
Other clients, outbound sockets, processes and namespaces remain
covered. Shell/new-binary rules are unchanged. This exception suppresses these
Falco events before forwarding, so they no longer reach Loki or notifications;
SSH authentication logs remain available from the backup server.

### SSH exception verification status

A real read-only rsync probe after revision `10e182a8` still emitted both
stdin/stdout redirects despite the compiled exception. Do not consider the
exception effective based on syntax validation alone. The redirect output now
also includes image tag, socket server role, L4 protocol, client IP and server
port to identify the mismatching runtime constraint before changing scope. These
fields are excluded from Alertmanager identity, like the existing PID/fd details.
No exception constraint was removed or widened for this diagnostic change.

The failed early probe showed `container.name` equal to the container ID instead
of `sshd` immediately after sensor restart. Use the Deployment Pod prefix with
the exact namespace/image/process/socket constraints instead of this transient
container name. Do not whitelist a container ID or remove the workload scope.
Four later read-only probes emitted no events; the prefix correction protects
the same scope when container name metadata is incomplete.

## Longhorn mount checks

Keep every Longhorn redirect Warning in Falco and Loki. Only the Sidekick
Alertmanager relay may suppress a notification. The former static exception
for one v1.13.0 Pod and the v1.13.1 node, Pod and descriptor pins are retired.

The Notice rule records selected lifecycle events for UID 0 in the
`instance-manager` container of `longhorn-system` using
`docker.io/longhornio/longhorn-instance-manager:v1.13.x`. Limit parent
opens and closes and child file events to probe evidence. Earlier broad
capture caused Loki gateway rate limiting. After rollout check gateway POST
errors, Sidekick delivery counters and sensor drops on every node.

When Falco reports the 12-digit hexadecimal container ID in place of
`instance-manager`, the Notice rule also collects that trace. The relay
requires the same ID in the Warning and Sidekick labels. Only after the
complete mount probe matches does it GET the named Pod in `longhorn-system`.
It checks the reporting node, InstanceManager controller, service account,
running container name, image, start time and containerd ID prefix. A failed
lookup, replacement Pod, ambiguous status or mismatch keeps the alert visible.
Correctly named containers retain the original path.

The `longhorn-custom` Application grants `kube-system:falcosidekick` only
`get` on Pods in `longhorn-system` for this check. Pod names rotate, so RBAC
covers all named Pods in that namespace. The client accepts only the
instance-manager name pattern. The 600-second projected token and CA are
mounted only in `alert-enricher`. Publish both Applications together. Verify
`pod_identity_confirmed` before `probe_confirmed` for ID fallback events.
Investigate `pod_lookup_error` and `pod_identity_mismatch` before changing
filters. Earlier Warnings without Notice evidence cannot be confirmed retroactively.

The relay matches the exact Warning text and timestamp, node, container ID,
Pod (instance-manager followed by 32 hex digits), image and UID across the
trace. It derives the source of stdin from the parent's /dev/null open and
stdout/stderr from the first subsequent pipe write end immediately before
clone. A successful TCP dup3 must occur during the first millisecond. The
same child must execute /usr/bin/umount within 2 ms, open a numeric
/tmp/kubelet-detect-safe-umount probe and exit within 30 ms. Child socket
activity, conflicting descriptor evidence or an incomplete process trace keeps the
notification visible. Descriptor attribution is sensor context, not a proof
of kernel state.

* IPv6 loopback clients use ports 8500–8503. IPv4 loopback server uses 8500.
* For other addresses require the Pod network. For nonempty Hubble results
  require identities in the
  default cluster, Longhorn namespace and service account. Match the exact
  forwarded TCP tuple within two seconds for manager DaemonSet requests to
  the reporting instance manager on 8501 or outbound instance-manager
  traffic to another instance manager on 10000–11999.
* A connection to the same Pod IP on 10000–11999 can bypass Hubble. Verify
  ownership of that address through concurrent manager traffic to 8501.
  This confirms address ownership only. The full probe trace is still required.

After 750 ms query Loki for the container from 5 ms before to 31 ms after
the event. For cross-Pod Longhorn requests on 8501 and 10000–11999,
retry an empty Hubble response after 500 ms and then after another 850 ms.
Skip a retry if its scheduled start would fall more than 2.5 seconds after
correlation began. This bounds retry scheduling, not request completion.
Reuse the original TCP tuple and ±2 second event window. Same-Pod checks
remain single-shot. FRR on 9141 retains one retry after 500 ms. Never
retry errors or nonempty results, including partial or conflicting evidence.

In the `alert-enricher` container logs, group `correlation` lines by `cid`
and `event_ns`. Check `attempts` and `rows` for `hubble_empty` or
`hubble_rows`. A `retry_budget` entry means the next attempt was skipped.
For same-Pod checks `port` is the original socket port. A nonempty response
can still fail the tuple, peer identity, verdict or endpoint trace checks.
`mount_probe_mismatch` means process evidence failed before Hubble lookup.
Errors identify the stage and exception class without logging payloads.

Only for a fully confirmed Longhorn mount probe on a reviewed socket,
suppress the notification when every scheduled Hubble query completes
successfully with an empty list. Log `probe_without_flow`. This leaves the
peer unverified and keeps the original Warning in Loki. A skipped retry,
error, lost events, partial trace or conflicting peer still forwards the
Warning. FRR and Argo still require positive flow evidence.

Keep Sidekick expiry at 900 seconds. After
publication compare Loki Warnings and Notice events with the relay's
confirmed-probe messages and all Alertmanager replicas. Verify that new
versions, ports and deployment changes remain within the reviewed scope.

### FRR descriptor 10 and notification time (2026-12-01)

The event at 22:21:36.005430089 UTC on w386 used oldfd 10 rather than 11.
PID 173034 in container a40b8908a762 executed `/usr/bin/vtysh` at process age
204339 ns and exited at age 13344207 ns. The new descriptor is accepted only
for the reviewed same-node 192.168.30.209 TCP/9141 pair, with all common guards.
Other nodes still require descriptor 11. This change requires GitOps publication.

Falcosidekick 2.35.1 sends no startsAt, only endsAt = event time + expiresafter
(900 seconds). Alertmanager fills missing startsAt from endsAt. Consequently the
old email template displayed the expiry as Started, 15 minutes after the event.
Falco emails now display Event time from the original output timestamp, explicitly
in UTC; unavailable timestamps are reported rather than inferred. This is the
latest event time, not necessarily the start of a grouped alert. Other sources
retain Started in Europe/Prague. Expiry and delivery behavior are unchanged.

Sources: [Sidekick payload](https://github.com/falcosecurity/falcosidekick/blob/2.35.1/outputs/alertmanager.go),
[Alertmanager defaulting](https://github.com/prometheus/alertmanager/blob/v0.35.1/api/v2/api.go).

On 2026-12-02 at 04:29:10.696085083 UTC, oldfd 10 also recurred on
192.168.30.100. Loki correlated PID 183847/container f787d0441311 from clone
through `/usr/bin/vtysh` exec at age 214971 ns and exit at age 14404963 ns.
That exact node pair now accepts oldfd 10; .242 still requires 11.

On 2026-12-02 at 10:07:44 UTC, Loki linked Argo repo-server PID 257415
(container f11c2c3d3439) to a successful `/usr/bin/git` exec 221 microseconds
after the stdout warning. The separate stdout branch covers successful duplication to
fd/result 1 with client-side attribution for 10.42.1.220 to 10.42.0.193:8081
and the same Argo workload and pre-exec constraints. Stderr stays alertable.

Argo CD source descriptors are assigned at runtime. The reviewed socket and
pre-exec constraints identify these cases independently of the source fd.

On 2026-12-02 at 14:15:47 UTC the third FRR node (.242) also used oldfd 10.
Falco linked the same PID and container to vtysh exec 210 microseconds later.
The three reviewed FRR socket pairs now match regardless of source descriptor.


### Argo CD notification correlation through Hubble

Falco emits the redirect as Warning and Sidekick sends its original event to
Loki. The loopback relay in the Sidekick pod forwards Alertmanager requests and
checks only successful pre-exec stdin duplication on a server-side IPv4 TCP/8081
socket in the Argo repo-server image repository, UID 999 and repo-server pod.
It queries Hubble Relay for the full TCP tuple within two seconds of the event.
A matching forwarded observation to the destination endpoint must carry both
the workload owner and service-account labels for the controller StatefulSet
and repo-server Deployment, with the destination pod matching Falco. The image
tag and allocated IP addresses are inputs to observation, not static allowlists.

Missing, lost, conflicting or unavailable observations preserve the alert.
The former static Argo rules are retired, so loopback, GitHub traffic and stdout
redirects remain alertable. Historical events from before publication remain in
Loki. The short window favors preserving alerts on quiet connections or when
the Hubble ring buffer cannot retain the flow. Monitor Sidekick output errors
and relay readiness. A relay process outage can affect Alertmanager delivery
from that replica, so the two Sidekick replicas each have a ready loopback relay.
This does not alter Sidekick's independent Loki output.
