"""Forward alerts unless a reviewed Argo, FRR or Longhorn event is confirmed."""

import datetime as dt
import ipaddress
import json
import re
import subprocess  # nosec B404
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

if __package__:
    from falco.enricher import frr, longhorn
else:
    import frr

    import longhorn

RULE = "Redirect STDOUT/STDIN to Network Connection in Container"
CONTROLLER = "argocd-application-controller"
REPO = "argocd-repo-server"
URL = "http://alertmanager.monitoring.svc.cluster.local:9093/api/v2/alerts"
HUBBLE = "hubble-relay.kube-system.svc.cluster.local:80"
WINDOW = dt.timedelta(seconds=2)
MAX_BODY = 256 * 1024
EVENT = re.compile(
    r"(?P<time>\d\d:\d\d:\d\d\.\d+): Warning "
    + re.escape(RULE)
    + r" \| process=argocd-repo-ser executable= parent=\S+"
    + r" pid=\d+ tid=\d+ ppid=\S+ vpid=\S+ vtid=\S+"
    + r" process_age_ns=(?P<age>\d{1,6}) syscall=dup3 result=0 oldfd=\d+"
    + r" fd=0 fd_type=ipv4 connection=(?P<src>[\d.]+):(?P<port>\d+)"
    + r"->(?P<dst>[\d.]+):8081 image_tag=\S+ socket_is_server=true protocol=tcp"
    + r" client_ip=(?P=src) server_port=8081 container_id=[a-f0-9]+"
    + r" container=\S+ image=quay\.io/argoproj/argocd namespace=argocd"
    + r" pod=(?P<pod>argocd-repo-server-[a-z0-9-]+) uid=999"
)


def candidate(alert):
    """Check Falco's destination and pre-exec shape before any Hubble request."""
    labels = alert["labels"]
    if (labels.get("source"), labels.get("alertname"), labels.get("k8s_ns_name")) != (
        "falco",
        RULE,
        "argocd",
    ):
        return None
    match = EVENT.fullmatch(alert["annotations"]["description"])
    if (
        not match
        or match["pod"] != labels.get("k8s_pod_name")
        or int(match["age"]) == 0
    ):
        return None
    src = str(ipaddress.IPv4Address(match["src"]))
    dst = str(ipaddress.IPv4Address(match["dst"]))
    port = int(match["port"])
    if not 0 < port <= 65535 or src == dst:
        return None
    # Sidekick 2.35.1 constructs endsAt using the event timestamp plus 900s.
    instant = dt.datetime.fromisoformat(alert["endsAt"]) - dt.timedelta(seconds=900)
    if instant.utcoffset() != dt.timedelta(0):
        return None
    if instant.time().isoformat(timespec="milliseconds") != match["time"][:12]:
        return None
    return src, port, dst, match["pod"], instant


def is_workload(endpoint, name, kind):
    """Use identities carried by the observation at capture time."""
    return (
        endpoint.get("namespace") == "argocd"
        and endpoint.get("cluster_name") == "default"
        and {"name": name, "kind": kind} in endpoint.get("workloads", [])
        and {
            f"k8s:app.kubernetes.io/name={name}",
            f"k8s:io.cilium.k8s.policy.serviceaccount={name}",
        }
        <= set(endpoint.get("labels", []))
    )


def confirms(rows, key):
    """Require a forwarded observation at the destination with exact tuple and identity."""
    src, port, dst, pod, instant = key
    found = False
    for row in rows:
        flow = row.get("flow")
        if not flow:
            return False  # Relay/lost-event notices are incomplete evidence.
        ips, tcp = flow.get("IP", {}), flow.get("l4", {}).get("TCP", {})
        if (
            ips.get("source"),
            tcp.get("source_port"),
            ips.get("destination"),
            tcp.get("destination_port"),
        ) != (src, port, dst, 8081):
            continue
        observed = dt.datetime.fromisoformat(flow["time"])
        if abs(observed - instant) > WINDOW:
            continue
        source, destination = flow.get("source", {}), flow.get("destination", {})
        if (
            not is_workload(source, CONTROLLER, "StatefulSet")
            or not is_workload(destination, REPO, "Deployment")
            or destination.get("pod_name") != pod
        ):
            return False
        if (
            flow.get("verdict") == "FORWARDED"
            and flow.get("trace_observation_point") == "TO_ENDPOINT"
            and flow.get("is_reply") is False
        ):
            found = True
    return found


def query(key):
    """Fetch bounded flow observations for the full TCP tuple from Relay."""
    src, port, dst, _, instant = key
    return observe(src, port, dst, 8081, instant)


def observe(src, port, dst, service, instant):
    """Only use validated addresses and numeric ports for the bounded query."""
    source = ["--from-ip", src, "--from-port", str(port)]
    if src == dst:
        source = []
        service = 8501
    result = subprocess.run(  # nosec B603
        # Fixed client and arguments, with validated IP addresses, port and timestamps.
        [
            "/hubble/hubble",
            "observe",
            "flows",
            "--server",
            HUBBLE,
            "--timeout",
            "1s",
            "--since",
            (instant - WINDOW).isoformat(),
            "--until",
            (instant + WINDOW).isoformat(),
            *source,
            "--to-ip",
            dst,
            "--to-port",
            str(service),
            "--output",
            "json",
        ],
        capture_output=True,
        check=True,
        timeout=3,
        text=True,
    )
    if result.stderr.strip():
        raise ValueError("incomplete Hubble response")
    return [json.loads(line) for line in result.stdout.splitlines()]


def filter_alerts(alerts, lookup=query):
    """Preserve all alerts outside the exact confirmed exception."""
    forwarded = []
    for alert in alerts:
        try:
            confirmed = longhorn.confirmed(alert, flows=observe)
        except subprocess.SubprocessError:
            confirmed = False
        if confirmed:
            print("confirmed Longhorn mount probe; retained in Falco/Loki", flush=True)
            continue
        try:
            if frr.confirmed(alert, flows=observe):
                print(
                    "confirmed FRR metrics scrape; retained in Falco/Loki", flush=True
                )
                continue
            key = candidate(alert)
            if key and confirms(lookup(key), key):
                print(
                    "confirmed Argo controller redirect; retained in Falco/Loki",
                    flush=True,
                )
                continue
        except (
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            OSError,
            subprocess.SubprocessError,
        ):
            print("Hubble correlation unavailable; forwarding alert", flush=True)
        forwarded.append(alert)
    return forwarded


class Relay(BaseHTTPRequestHandler):
    """Receive Sidekick Alertmanager requests over pod-local loopback."""

    def do_GET(self):  # pylint: disable=invalid-name
        """Expose no read endpoints."""
        self.send_error(404)

    def do_POST(self):  # pylint: disable=invalid-name
        """Filter only alerts received at the Sidekick endpoint."""
        if self.path != "/api/v2/alerts":
            self.send_error(404)
            return
        try:
            length = int(self.headers["Content-Length"])
            if not 0 < length <= MAX_BODY:
                self.send_error(413)
                return
            body = self.rfile.read(length)
            alerts = json.loads(body)
            if not isinstance(alerts, list):
                raise TypeError("expected alert array")
        except (ValueError, TypeError):
            self.send_error(400)
            return
        visible = filter_alerts(alerts)
        try:
            if visible:
                payload = (
                    body
                    if len(visible) == len(alerts)
                    else json.dumps(visible).encode()
                )
                request = Request(
                    URL, payload, {"Content-Type": "application/json"}, method="POST"
                )
                with urlopen(request, timeout=4):  # nosec B310
                    pass
        except HTTPError as exc:
            self.send_error(exc.code)
            return
        except OSError:
            self.send_error(502)
            return
        self.send_response(200)
        self.end_headers()


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 2802), Relay).serve_forever()
