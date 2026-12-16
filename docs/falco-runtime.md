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

Only the three reviewed FRR node pairs qualify. A different port, address,
image, UID, stream or process stays alertable. The backup SSH and Longhorn
exceptions remain separate.

Falco normally emits the first matching rule for an event. An excluded FRR event falls through to
`FRR metrics safe process lifecycle` at Notice priority in Loki. FRR diagnostics also keep clone/dup/
exec/exit context scoped to the FRR image/Pod/namespace and process names
`frr-metrics` or `vtysh`; do not discard this context before checking real
post-deployment events. Unexpected connections still hit the original Warning
rule before either diagnostic rule.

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
permissions to application Pods. Neither component gets a Kubernetes API token
or RBAC. Sidekick is non-root, without host mounts or capabilities.

Per sensor: requests 100m CPU/512Mi memory, memory limit 1Gi. Sidekick has two
replicas, each requesting 10m/64Mi with a 256Mi memory limit. CPU is not capped.
At the initial measurement sensors used about 33–52m and 125–185Mi; reassess
under peak workloads. Artifact installation needs HTTPS to ghcr.io and
pkg-containers.githubusercontent.com. Network policies restrict sensor egress
to those registries, DNS and Sidekick; Sidekick can reach DNS, Alertmanager and
Loki gateway. Prometheus has narrowly scoped scrape access.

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

## Temporary Longhorn descriptor investigation

`Longhorn instance-manager descriptor lifecycle` is a Notice-only diagnostic for
two reviewed UID 0 containers named `instance-manager` in `longhorn-system`.
Each Pod is paired with its own `docker.io/longhornio/longhorn-instance-manager` tag.

| Pod | Tag |
| --- | --- |
| `instance-manager-8e7770903fa89374fe9364ff07c7111b` | `v1.13.0` |
| `instance-manager-4d133ecb16263416890559cdf710eba4` | `v1.13.1` |

It records clone/exec/exit for the manager and its direct children, and descriptor
creation, open/close, connect/accept, pipe, dup and fcntl duplication events for
the manager and direct children younger than one second. Parent socket/close tracking is
limited to fd 144 and, on v1.13.1, descriptors 15 and 21. Parent opens, pipes and duplications
remain visible to identify a different source descriptor on the next launch.
Failed calls are omitted except connection attempts; non-duplicating fcntl
calls are omitted. Post-exec names are intentionally not restricted: an unexpected executable must remain observable. The output
contains only explicit process identity, numeric syscall/descriptor fields,
file names and socket endpoints; no argv, environment, buffers or payloads.
Descriptor inode is Falco-enriched context, not independent kernel proof.

On the next Warning, query Loki by the same container ID and host PID around its
event timestamp, including the parent PID before it and the child's subsequent
exec/exit. Use process age/time to distinguish PID reuse:

```logql
{job="falco", rule="Longhorn instance-manager descriptor lifecycle"}
  | json | output_fields_container_id="<container-id>"
```

Compare pipe return descriptors, open/close/reuse, oldfd/newfd, descriptor inode,
connection, clone flags and executable. A network-labelled recurrence on
2026-11-30 at 10:42:45.361223801 UTC was correlated to child PID 139873 in
container `4a69958138fe`: oldfd 33 was duplicated to stdin 75,421 ns after clone;
the child executed `/usr/bin/umount` 0.243 ms later, opened
`/tmp/kubelet-detect-safe-umount590983184`, and exited at age 6.871 ms. The parent
had opened `/dev/null` as fd 33 immediately before clone. Falco instead attributed
the dup to the internal manager connection `10.42.1.14 -> 10.42.1.240:8501`.
This supports benign mount-check startup; the exact sensor attribution defect
is not established, and parent close tracking did not cover fd 33.

On 2026-12-14 at 14:24:05 UTC, child 170783 in the same container duplicated
oldfd 37 to stdout and stderr at ages 80,691 and 82,354 ns. Both endpoints
belonged to Longhorn instance managers. Within 0.28 ms the child executed
`/usr/bin/umount`, opened a `kubelet-detect-safe-umount` file and exited
within 11 ms.

`longhorn_reviewed_preexec_stdio` requires a successful IPv4/TCP `dup3` with
matching result and destination descriptor. It covers two observed cases.

* Server side, oldfd 33 to stdin, `10.42.1.14 -> 10.42.1.240:8501`.
* Client side, oldfd 37 to stdout or stderr, `10.42.1.240 -> 10.42.2.234:11583`.

Both require the exact reviewed Pod, container name, image/tag, UID 0, both
process/parent names `longhorn-instan`, executable
`/usr/local/bin/longhorn-instance-manager`, and process age greater than zero
and less than 1 ms. The ephemeral client port can vary. The Notice lifecycle
rule still records these events in Loki.

The predicate matches the observed pre-exec shape; Falco cannot require a future
`execve` or correlate the parent's earlier `/dev/null` open in this stateless
exception. It is not an `umount` allowlist or proof that every matching future
event is benign. Keep the scoped lifecycle diagnostic for follow-up; re-review
the Pod/image/endpoint/fd pins after replacement or upgrades. Loki retention
applies. The earlier 2026-11-29 stdout/stderr event remains outside this exception.

Before publication, an authorized temporary copy can be hot-reloaded through
`/etc/falco/falco_rules.local.yaml` and a dedicated
`/etc/falco/config.d/longhorn-diagnostics.yaml` selector overlay. These paths are
Pod-local emptyDir volumes: they disappear on Pod replacement. Keep the repository
values as the durable source, publish them through the normal user-controlled
Git workflow. Before publishing, remove the two temporary files and hot-reload
the sensors so the local and chart-managed copies cannot be loaded together.
Then publish and verify the chart-managed rule on every node; diagnostics have
a short gap between overlay removal and publication. The security Warning stays
enabled throughout. Do not pause Argo reconciliation for this overlay.

Keep this scoped to the two reviewed Pods. An initial broader capture on all managers
caused Loki gateway POST rate-limit failures; the final Pod/fd scope restored
delivery. Check Sidekick destination error counters as well as sensor drops: zero
sensor drops alone does not prove delivery to Loki. Do not expand this to all
managers without measuring the resulting event rate.

### Longhorn v1.13.1 loopback redirects (2026-12-16)

On `talos-qlw-pbh` the 15:22:49 and 15:36:09 UTC warnings had no matching
lifecycle trace. They remain unconfirmed. At 15:39:29 UTC the new diagnostic
recorded parent 184550 opening `/dev/null` as fd 15 and creating pipe 20/21.
Child 147053 mapped 15 to stdin and 21 to stdout/stderr, executed
`/usr/bin/umount` at age 0.263 ms, opened a numeric
`/tmp/kubelet-detect-safe-umount` probe and exited at 7.660 ms. This sample
had ordinary file and pipe descriptors.

For this Pod the notification filter in `falco/enricher/longhorn.py` leaves
Falco and Loki warnings intact. It only considers successful TCP `dup3`
events before age 1 ms with matching loopback addresses on both ends.

| Address | Service port | Side | Source fd | Destination |
| --- | --- | --- | --- | --- |
| `::1` | 8501 | client | 15 | stdin |
| `127.0.0.1` | 8500 | server | 15 | stdin |
| `::1` | 8503 | client | 21 | stdout or stderr |

After 350 ms the relay queries the existing Loki gateway for one container
from 5 ms before to 31 ms after the event. It matches the exact Warning text
and timestamp and checks the parent setup, child PID and clone time, one
successful umount exec, probe file and exit within 30 ms. A missing event,
unexpected endpoint, ambiguous match, timeout or truncated result keeps the
notification visible. Verify the Alertmanager expiry remains 900 seconds
when changing Sidekick. Recheck the trace on upgrades. Never extend the
exception to all loopback sockets.

For temporary diagnosis with the chart rule already present, append a
condition-only override of the same Notice rule using a Pod-local
`config.d` file with `rules_files` pointing to the temporary override.
Validate the merged configuration first, then remove the overlay after
capture and verify the original six rules are enabled.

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
