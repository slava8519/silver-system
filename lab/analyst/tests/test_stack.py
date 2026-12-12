"""Offline checks for the lab. Live requests are exercised by lab.py up/verify."""
from __future__ import annotations

import json
from pathlib import Path
import re
import stat
import tempfile
from typing import Any
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from lab.analyst import bootstrap
from lab.analyst.runtime import HERE, PORTS, versions


class StackTests(unittest.TestCase):
    def test_pins_mounts_and_loopback(self) -> None:
        text = (HERE / "compose.yaml").read_text()
        pins = versions()
        keys = re.findall(r"^    image: \$\{([A-Z_]+):\?", text, re.MULTILINE)
        self.assertEqual(set(keys) | {"GRAFANA_MCP_IMAGE", "GITEA_MCP_IMAGE"}, set(pins))
        for value in pins.values():
            self.assertRegex(value, r"^[^@]+:[^@]+@sha256:[0-9a-f]{64}$")
            self.assertNotIn(":latest@", value)
        ports = [line.strip() for line in text.splitlines() if "ports:" in line]
        self.assertEqual(len(ports), len(PORTS))
        for name in PORTS:
            self.assertTrue(any(line.startswith('ports: ["127.0.0.1:${' + name.upper() + '_PORT:')
                                for line in ports))
        self.assertNotIn("docker.sock", text)
        self.assertNotIn("privileged:", text)
        self.assertIn("logs:/logs:ro", text)
        self.assertIn("alloy:/data", text)
        self.assertEqual(text.count("${LAB_DIR"), 1)
        self.assertIn("/secrets/grafana-admin:/input/password:ro", text)

    def test_panel_queries_and_labels_match_services(self) -> None:
        folder = HERE / "telemetry"
        dashboard = json.loads((folder / "dashboard.json").read_text())
        self.assertEqual(dashboard["uid"], "orders-latency")
        self.assertEqual(dashboard["timezone"], "utc")
        self.assertEqual(dashboard["panels"][0]["id"], 1)
        targets = [target for panel in dashboard["panels"] for target in panel["targets"]]
        self.assertEqual({row["datasource"]["uid"] for row in targets}, {"shop-prom"})
        self.assertIn("histogram_quantile(0.95", targets[0]["expr"])
        expressions = "\n".join(target["expr"] for target in targets)
        self.assertIn("orders_pricing_calls_total", expressions)
        self.assertIn("cart_size", expressions)
        for target in targets:
            if "rate(" in target["expr"]:
                self.assertIn("[15s]", target["expr"])
                self.assertIn('environment="shop-lab"', target["expr"])
        prometheus = (folder / "prometheus.yaml").read_text()
        alloy = (folder / "config.alloy").read_text()
        self.assertIn("scrape_interval: 5s", prometheus)
        for name in ("orders", "pricing", "load"):
            self.assertIn(f"{name}:8080", prometheus)
            self.assertIn(f"{name}_request_duration_seconds_bucket", expressions)
            self.assertIn(f"/logs/{name}.jsonl", alloy)
        self.assertIn("/logs/release.jsonl", alloy)
        self.assertIn('"RFC3339Nano"', alloy)
        self.assertNotIn("request_id", alloy)
        self.assertNotIn("commit_sha", alloy)


class FakeApi:
    """Track only resources and grants used by bootstrap across two launches."""

    def __init__(self) -> None:
        self.repositories: dict[str, Any] = {}
        self.sources: dict[int, Any] = {}
        self.accounts: dict[int, Any] = {}
        self.keys: list[str] = []
        self.logs = False
        self.leak = False
        self.dashboards: list[int] = []

    def __call__(self, url: str, auth: str = "", *, org: int = 0, method: str = "GET",
                 body: dict[str, Any] | None = None, absent: tuple[int, ...] = ()) -> Any:
        path = urlsplit(url).path
        if path in ("/api/healthz", "/api/health"):
            return {"status": "ok"}
        if path == "/api/v1/user":
            import base64
            return {"login": base64.b64decode(auth.split()[1]).decode().split(":")[0]}
        if path == "/api/v1/user/repos" and body:
            row = {"full_name": "shop/" + body["name"], "private": body["private"]}
            self.repositories[body["name"]] = row
            return row
        if path.endswith("/collaborators/analyst") and body == {"permission": "read"}:
            return {}
        if path == "/api/v1/users/analyst/tokens":
            if method == "GET":
                return []
            if body and body["scopes"] == ["read:repository"]:
                self.keys.append("code")
                return {"sha1": "reader"}
        if path.startswith("/api/v1/repos/shop/"):
            repo = path.split("/")[-1]
            if auth == "token reader":
                if repo == "restricted":
                    return {} if self.leak else None
                return {"permissions": {"pull": True, "push": False, "admin": False}}
            return self.repositories.get(repo)
        if path == "/api/org":
            # Simulate the administrator looking at the logs between runs.
            return {"id": org or 2}
        if path == "/api/orgs/name/ShopLogs":
            return {"id": 2} if self.logs else None
        if path == "/api/orgs" and method == "POST":
            self.logs = True
            return {"orgId": 2}
        if path.startswith("/api/datasources/uid/"):
            return self.sources.get(org)
        if path == "/api/datasources":
            if body:
                self.sources[org] = body
                return {}
            token_org = int(auth.removeprefix("Bearer viewer-"))
            return [self.sources[token_org]]
        if path == "/api/serviceaccounts/search":
            return {"serviceAccounts": [self.accounts[org]] if org in self.accounts else []}
        if path == "/api/serviceaccounts" and body:
            self.accounts[org] = dict(body, id=org)
            return self.accounts[org]
        if path == f"/api/serviceaccounts/{org}/tokens":
            if method == "GET":
                return []
            self.keys.append("viewer-" + str(org))
            return {"key": self.keys[-1]}
        if path == "/api/dashboards/db" and body and body["dashboard"]["uid"] == "orders-latency":
            self.dashboards.append(org)
            return {}
        raise AssertionError(f"Unexpected {method} {path}")


class BootstrapTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.run_dir = Path(directory.name)
        self.api = FakeApi()
        patcher = patch.object(bootstrap, "_api", self.api)
        patcher.start()
        self.addCleanup(patcher.stop)

    def provision(self) -> None:
        bootstrap.prepare(self.run_dir)
        bootstrap.bootstrap(self.run_dir, [], "http://127.0.0.1:8001", "http://127.0.0.1:8002")

    def test_repeat_is_scoped_and_reuses_valid_keys(self) -> None:
        self.provision()
        folder = self.run_dir / "secrets"
        original = {p.name: p.read_bytes() for p in folder.iterdir()}
        self.assertEqual(set(original), {"metrics", "logs", "code", "grafana-admin", "gitea-admin", "gitea-reader"})
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        for path in folder.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.provision()
        self.assertEqual(original, {p.name: p.read_bytes() for p in folder.iterdir()})
        self.assertEqual(self.api.keys, ["code", "viewer-1", "viewer-2"])
        self.assertEqual(self.api.dashboards, [1, 1])
        self.assertEqual({k: v["uid"] for k, v in self.api.sources.items()}, {1: "shop-prom", 2: "shop-loki"})

    def test_permissions_are_rechecked(self) -> None:
        self.provision()
        self.api.accounts[2]["role"] = "Editor"
        with self.assertRaisesRegex(RuntimeError, "Grafana role"):
            self.provision()
        self.api.leak = True
        with self.assertRaisesRegex(RuntimeError, "private control"):
            self.provision()

    def test_no_external_bootstrap_or_symlink(self) -> None:
        with self.assertRaisesRegex(ValueError, "loopback"):
            bootstrap.bootstrap(self.run_dir, [], "http://127.0.0.1:8001", "https://example.org")
        (self.run_dir / "secrets").symlink_to(self.run_dir)
        with self.assertRaisesRegex(ValueError, "symlink"):
            bootstrap.prepare(self.run_dir)
