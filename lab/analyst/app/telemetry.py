"""Small bounded set of Prometheus series and one JSON line per request."""
from __future__ import annotations

import json
import os
import re
import socket
import threading
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BOUNDS = (0.005, 0.01, 0.015, 0.02, 0.025, 0.03, 0.04, 0.05, 0.075, 0.1,
          0.125, 0.15, 0.175, 0.2, 0.25, 0.3, 0.4, 0.5, 0.75, 1, 2, 3, 5)


class Series:
    def __init__(self) -> None:
        self.count = 0
        self.seconds = 0.0
        self.calls = 0
        self.buckets = [0] * len(BOUNDS)

    def update(self, seconds: float, calls: int) -> None:
        self.count += 1
        self.seconds += seconds
        self.calls += calls
        for index, bound in enumerate(BOUNDS):
            if seconds <= bound:
                self.buckets[index] += 1

    def histogram(self, service: str, labels: str) -> list[str]:
        name = f"{service}_request_duration_seconds"
        lines = [
            f'{name}_bucket{{{labels},le="{bound}"}} {count}'
            for bound, count in zip(BOUNDS, self.buckets)
        ]
        lines.extend([
            f'{name}_bucket{{{labels},le="+Inf"}} {self.count}',
            f"{name}_sum{{{labels}}} {self.seconds:.9f}",
            f"{name}_count{{{labels}}} {self.count}",
        ])
        return lines


class Telemetry:
    def __init__(self, service: str) -> None:
        self.service = service
        self.instance = socket.gethostname()
        self.environment = os.getenv("ENVIRONMENT", "shop-lab")
        self.run_id = os.getenv("RUN_ID", "local")
        revision = Path(__file__).with_name("REVISION")
        self.sha = revision.read_text().strip() if revision.exists() else os.getenv("COMMIT_SHA")
        if not self.sha or not re.fullmatch("[a-f0-9]{40}", self.sha):
            raise ValueError("COMMIT_SHA must be a full Git SHA")
        if not re.fullmatch("[a-zA-Z0-9_.-]+", self.environment):
            raise ValueError("Invalid environment")
        self.public_version = {"commit_sha": self.sha} if os.getenv("EXPOSE_REVISION", "1") != "0" else {}
        self.log = Path(os.getenv("LOG_DIR", "/logs")) / f"{service}.jsonl"
        self.log.parent.mkdir(parents=True, exist_ok=True)
        self.log.touch(exist_ok=True)
        self.lock = threading.Lock()
        self.series: dict[tuple[str, int, str], Series] = defaultdict(Series)

    def record(self, request_id: str, route: str, size: int, status: int, seconds: float,
               calls: int = 0, error: str = "") -> None:
        status_class = f"{status // 100}xx" if status else "error"
        row: dict[str, Any] = dict(
            request_id=request_id, service=self.service, instance=self.instance,
            environment=self.environment, run_id=self.run_id, route=route, cart_size=size,
            duration_ms=round(seconds * 1000, 3), status=status, pricing_calls=calls,
            **self.public_version,
        )
        if error:
            row["error"] = error
        with self.lock:
            row["timestamp"] = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
            with self.log.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, separators=(",", ":")) + "\n")
            self.series[(route, size, status_class)].update(seconds, calls)

    def metrics(self) -> bytes:
        service = self.service
        # Each metric family forms one contiguous group in Prometheus text format.
        lines = [f"# TYPE {service}_request_duration_seconds histogram"]
        counts = [f"# TYPE {service}_requests_total counter"]
        calls = ["# TYPE orders_pricing_calls_total counter"]
        with self.lock:
            for (route, size, status), series in sorted(self.series.items()):
                labels = (f'environment="{self.environment}",route="{route}",'
                          f'cart_size="{size}",status_class="{status}"')
                lines.extend(series.histogram(service, labels))
                counts.append(f"{service}_requests_total{{{labels}}} {series.count}")
                calls.append(f"orders_pricing_calls_total{{{labels}}} {series.calls}")
        lines.extend(counts)
        if service == "orders":
            lines.extend(calls)
        return ("\n".join(lines) + "\n").encode()
