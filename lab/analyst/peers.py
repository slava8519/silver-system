"""One optional orders replica and its own fixed-rate load generator."""
from __future__ import annotations

import json
from typing import Any

if __package__:
    from .runtime import Lab, execute
else:
    from runtime import Lab, execute

PEERS = ("load-peer", "orders-peer")

# Probe the container's own listener. No host ports or network proxies are needed.
PROBE = """
import http.client, sys, time
deadline = time.monotonic() + 10
while True:
    conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=2)
    try:
        conn.request("GET", sys.argv[1])
        response = conn.getresponse()
        print(response.status)
        print(response.read().decode())
        break
    except OSError:
        if time.monotonic() >= deadline:
            raise
        time.sleep(0.2)
    finally:
        conn.close()
"""

# Only the controller, via the always-present pricing container, writes this
# dedicated discovery volume. Prometheus receives it read-only, without logs.
DISCOVERY = """
import pathlib, sys
p = pathlib.Path("/targets/peers.tmp")
p.write_bytes(sys.stdin.buffer.read())
p.chmod(0o644)
p.replace("/targets/peers.json")
"""


def _publish(lab: Lab, *services: str) -> None:
    targets = [{"targets": [f"{name}:8080" for name in services]}] if services else []
    lab.dc("exec", "-T", "pricing", "python", "-c", DISCOVERY, data=json.dumps(targets).encode())


def _probe(lab: Lab, service: str, endpoint: str) -> tuple[int, str]:
    if service not in PEERS:
        raise ValueError("Expected orders-peer or load-peer")
    raw = lab.dc("exec", "-T", service, "python", "-c", PROBE, endpoint)
    status, body = raw.split("\n", 1)
    return int(status), body


def peer_metrics(lab: Lab, service: str) -> bytes:
    status, body = _probe(lab, service, "/metrics")
    if status != 200:
        raise RuntimeError(f"{service} /metrics returned HTTP {status}")
    return (body + "\n").encode()


def stop_peers(lab: Lab) -> None:
    """Remove only this lab's optional services, including exited containers."""
    present = lab.dc("ps", "--all", "--services").splitlines()
    peers = [name for name in PEERS if name in present]
    if peers:
        if lab.dc("ps", "-q", "pricing"):
            _publish(lab)
        lab.dc("rm", "-s", "-f", *peers)


def deploy_peer(lab: Lab, tag: str, *, reject: bool = False) -> dict[str, Any]:
    """Start the requested build, admitting load only on a verified HTTP 200."""
    sha = lab.data["refs"][tag]
    image = execute(["docker", "image", "inspect", "--format", "{{.Id}}", lab.image(tag)])
    previous = lab.dc("ps", "-q", "orders-peer")
    previous_sha = None
    if previous:
        previous_sha = execute(["docker", "inspect", "--format",
                                '{{index .Config.Labels "org.opencontainers.image.revision"}}', previous])
    if lab.dc("ps", "--all", "-q", "load-peer"):
        lab.dc("rm", "-s", "-f", "load-peer")
    if lab.dc("ps", "-q", "load-peer"):
        raise RuntimeError("The previous peer generator is still running")
    _publish(lab)
    event = dict(component="orders", target="orders-peer:8080", previous_sha=previous_sha,
                 commit_sha=sha, pricing_delay_ms=20, image_id=image)
    try:
        lab.dc("up", "-d", "--no-deps", "--force-recreate", "orders-peer")
        container = lab.dc("ps", "-q", "orders-peer")
        actual, instance = execute(["docker", "inspect", "--format",
                                    "{{.Image}} {{.Config.Hostname}}", container]).split()
        event["instance"] = instance
        lab.release(dict(event, status="started"))
        if image != actual:
            raise RuntimeError("Unexpected peer image")
        status, body = _probe(lab, "orders-peer", "/ready")
        report = json.loads(body)
        if (report.get("service") != "orders" or report.get("instance") != instance or
                report.get("commit_sha") != sha):
            raise RuntimeError("Unexpected peer identity")
        if status != (503 if reject else 200) or report.get("ready") is not (not reject):
            raise RuntimeError(f"Unexpected peer readiness response: HTTP {status}")
        if reject:
            if lab.dc("ps", "-q", "load-peer") or b"orders_requests_total{" in peer_metrics(lab, "orders-peer"):
                raise RuntimeError("Rejected replica received traffic")
            _publish(lab, "orders-peer")
            lab.release(dict(event, status="failed", reason="HTTP 503 from /ready", http_status=status))
            return report
        lab.dc("up", "-d", "--no-deps", "load-peer")
        load_status, load_body = _probe(lab, "load-peer", "/ready")
        load = json.loads(load_body)
        if load_status != 200 or load.get("service") != "load" or load.get("ready") is not True:
            raise RuntimeError("Peer generator is not ready")
        _publish(lab, "orders-peer", "load-peer")
    except Exception:
        lab.release(dict(event, status="failed", reason="Deployment verification failed"))
        raise
    lab.release(dict(event, status="ready", http_status=status))
    return report
