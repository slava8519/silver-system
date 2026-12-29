"""End-to-end tests across all three synthetic directions (IT, personal, perfumery) using examples/analyst_vault.py."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import http.cookiejar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from typing import Any, Iterator
import unittest
from unittest.mock import patch
from urllib.request import HTTPCookieProcessor, Request, build_opener

from examples.analyst_vault import generate
from second_brain.core import api as core
from second_brain.interfaces.web import webserver, work_control
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import run_cli_json
else:
    from cli_test_helpers import run_cli_json

ROOT = Path(__file__).resolve().parents[1]
REAL_HOME = Path.home()
TEXT_V1_CATS = [
    "SECRET_BEARER", "SECRET_API_KEY", "SECRET_PRIVATE_KEY", "SECRET_CONN_STR",
    "CREDENTIAL_PASSWORD", "CREDENTIAL_COOKIE", "PII_EMAIL", "PII_PHONE",
    "PII_CARD", "PII_NATIONAL_ID",
]


def _gateway_python() -> str:
    candidate = REAL_HOME / ".local/share/uv/tools/second-brain-gateway/bin/python"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    if sys.version_info >= (3, 11):
        return sys.executable
    raise RuntimeError("second-brain-gateway python >= 3.11 interpreter not found")


def _digest(data: object) -> str:
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@contextmanager
def _directions_mcp_server() -> Iterator[str]:
    tools = [
        {"name": "shop_orders", "annotations": {"readOnlyHint": True, "destructiveHint": False},
         "inputSchema": {"type": "object", "required": ["service", "limit"],
                         "properties": {"service": {"type": "string"}, "limit": {"type": "integer"}},
                         "additionalProperties": False}},
        {"name": "travel_bookings", "annotations": {"readOnlyHint": True, "destructiveHint": False},
         "inputSchema": {"type": "object", "required": ["booking", "limit"],
                         "properties": {"booking": {"type": "string"}, "limit": {"type": "integer"}},
                         "additionalProperties": False}},
        {"name": "scent_trials", "annotations": {"readOnlyHint": True, "destructiveHint": False},
         "inputSchema": {"type": "object", "required": ["formula", "limit"],
                         "properties": {"formula": {"type": "string"}, "limit": {"type": "integer"}},
                         "additionalProperties": False}},
    ]
    data_map = {
        "shop_orders": [{"marker": "SHOPLATENCY142MS", "service": "orders"}],
        "travel_bookings": [{"marker": "TRIPTR42R70800Z", "booking": "TR42"}],
        "scent_trials": [{"marker": "SCENTF03SD224H", "formula": "F03"}],
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            self.send_error(405)

        def do_DELETE(self) -> None:
            self.send_response(200)
            self.end_headers()

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "id" not in body:
                self.send_response(202)
                self.end_headers()
                return
            method = body["method"]
            if method == "initialize":
                result: dict[str, Any] = {
                    "protocolVersion": "2025-03-26",
                    "serverInfo": {"name": "directions-fixture", "version": "1"},
                    "capabilities": {"tools": {}},
                }
            elif method == "tools/list":
                result = {"tools": tools}
            elif method == "tools/call":
                name = body["params"]["name"]
                args = body["params"]["arguments"]
                limit = int(args["limit"])
                rows = [dict(data_map[name][0], idx=i) for i in range(limit)]
                result = {"structuredContent": {"items": rows}, "content": [{"type": "text", "text": json.dumps({"items": rows})}]}
            else:
                self.send_error(405)
                return
            raw = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        worker = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_port}/mcp"
        finally:
            httpd.shutdown()
            worker.join()


def _activate_three_dir_bundle(
    gw_py: str, env: dict[str, str], gw_home: Path, vault: Path, tmp: Path, url: str,
) -> str:
    redact_text = {
        "ruleset": "text-v1", "categories": TEXT_V1_CATS,
        "nationalIdProfiles": ["ru_snils", "ru_inn"], "maxDepth": 32, "maxDecodedBytes": 524288,
    }
    def _rec_rule(target: str, scope: str, val: str) -> dict[str, Any]:
        return {
            "kind": "records", "queryMode": "none", "target": target, "description": f"Read {target}",
            "cost": 2, "responseFormat": "json", "redactText": redact_text,
            "scopeFields": [scope], "values": {scope: [val]}, "rows": {"field": "limit", "maximum": 100},
        }
    def _cat_entry(target: str, scope: str) -> dict[str, Any]:
        return {
            "name": target, "annotations": {"readOnlyHint": True, "destructiveHint": False},
            "inputSchema": {"type": "object", "required": [scope, "limit"],
                            "properties": {scope: {"type": "string"}, "limit": {"type": "integer"}},
                            "additionalProperties": False},
        }
    config = {
        "policyVersion": "bounded-read-v2", "profile": "three-directions", "sessionUnits": 40,
        "groups": {"obs": {"concurrency": 2, "perMinute": 40, "unitsPerMinute": 120}},
        "sources": {
            "shop-obs": {"group": "obs", "server": {"url": url}, "tools": {"orders": _rec_rule("shop_orders", "service", "orders")}},
            "travel-src": {"group": "obs", "server": {"url": url}, "tools": {"bookings": _rec_rule("travel_bookings", "booking", "TR42")}},
            "scent-src": {"group": "obs", "server": {"url": url}, "tools": {"trials": _rec_rule("scent_trials", "formula", "F03")}},
        },
        "environments": {
            "shop-lab": ["shop-obs__orders"],
            "trip-lab": ["travel-src__bookings"],
            "scent-lab": ["scent-src__trials"],
        },
    }
    catalog = {
        "shop-obs__orders": _cat_entry("shop_orders", "service"),
        "travel-src__bookings": _cat_entry("travel_bookings", "booking"),
        "scent-src__trials": _cat_entry("scent_trials", "formula"),
    }
    bundle_data = {"config": config, "catalog": catalog}
    rev = _digest(bundle_data)
    lock = tmp / "dirs.lock.json"
    lock.write_text(json.dumps(bundle_data, separators=(",", ":")), encoding="utf-8")
    subprocess.run(
        [gw_py, "-s", "-B", "-m", "second_brain_gateway", "activate",
         "--vault", str(vault), "--home", str(gw_home), "--lock", str(lock), "--revision", rev],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=15, check=True,
    )
    return rev


def _run_stdio_session(
    gw_py: str, env: dict[str, str], gw_home: Path, rev: str,
    env_key: str, tool_name: str, valid_args: dict[str, Any], deny_args: dict[str, Any],
    foreign_tool: str, bad_scope_args: dict[str, Any], inc_args: dict[str, Any],
) -> dict[str, Any]:
    client_code = """
import asyncio, json, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

cfg = json.loads(sys.argv[1])
async def run():
    params = StdioServerParameters(
        command=cfg["py"],
        args=["-s", "-B", "-m", "second_brain_gateway", "serve",
              "--home", cfg["home"], "--revision", cfg["rev"], "--environment", cfg["env"]],
        env=cfg["proc_env"],
    )
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        listed = [t.name for t in (await s.list_tools()).tools]
        ok = (await s.call_tool(cfg["tool"], cfg["ok"])).model_dump(mode="json", by_alias=True, exclude_none=True)
        deny_rows = (await s.call_tool(cfg["tool"], cfg["deny"])).model_dump(mode="json", by_alias=True, exclude_none=True)
        deny_foreign = (await s.call_tool(cfg["foreign"], cfg["ok"])).model_dump(mode="json", by_alias=True, exclude_none=True)
        deny_scope = (await s.call_tool(cfg["tool"], cfg["bad_scope"])).model_dump(mode="json", by_alias=True, exclude_none=True)
        inc = (await s.call_tool(cfg["tool"], cfg["inc"])).model_dump(mode="json", by_alias=True, exclude_none=True)
        print(json.dumps({
            "listed": listed, "ok": ok, "denyRows": deny_rows,
            "denyForeign": deny_foreign, "denyScope": deny_scope, "inc": inc,
        }))
asyncio.run(run())
"""
    payload = json.dumps({
        "py": gw_py, "home": str(gw_home), "rev": rev, "env": env_key,
        "tool": tool_name, "ok": valid_args, "deny": deny_args, "foreign": foreign_tool,
        "bad_scope": bad_scope_args, "inc": inc_args, "proc_env": env,
    })
    proc = subprocess.run(
        [gw_py, "-s", "-B", "-c", client_code, payload],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=20, check=True,
    )
    return json.loads(proc.stdout)


class GatewayThreeDirectionsE2ETests(unittest.TestCase):
    def test_three_synthetic_directions_gateway_and_local_independence(self) -> None:
        with TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            vault = base / "analyst-vault"
            fake_home, gw_home = base / "home", base / "gw-home"
            fake_home.mkdir()
            generated = generate(vault)
            ws = vault_api.Workspace(vault)

            # Seed source-context lines on all 3 environment cards
            specs = [
                ("it", "shop-lab", "metrics-lab", "Shop", "dashboard:orders-latency",
                 "shop-obs__orders", {"service": "orders", "limit": 1}, {"service": "orders", "limit": 101},
                 "travel-src__bookings", {"service": "other", "limit": 1}, {"service": "orders", "limit": 2}, "SHOPLATENCY142MS"),
                ("personal", "trip-lab", "travel-api", "Carrier", "booking:TR42/R7",
                 "travel-src__bookings", {"booking": "TR42", "limit": 1}, {"booking": "TR42", "limit": 101},
                 "scent-src__trials", {"booking": "TR99", "limit": 1}, {"booking": "TR42", "limit": 2}, "TRIPTR42R70800Z"),
                ("perfumery", "scent-lab", "trials-db", "Atelier", "formula:F03/SD2",
                 "scent-src__trials", {"formula": "F03", "limit": 1}, {"formula": "F03", "limit": 101},
                 "shop-obs__orders", {"formula": "F99", "limit": 1}, {"formula": "F03", "limit": 2}, "SCENTF03SD224H"),
            ]
            for _dk, env_key, src_key, inst, res_name, *_rest in specs:
                env_id = generated["environments"][env_key]
                rec = core.read_record(core.find_record(vault, env_id))
                ctx_line = f"- context: {src_key} | {inst} | {res_name} | current | 2026-12-29 | Check"
                decl = "" if src_key == "metrics-lab" else f"- mcp: {src_key}\n"
                new_body = rec["body"].replace("## Источники\n", f"## Источники\n{decl}{ctx_line}\n")
                ws.edit_record({"id": env_id, "revision": rec["revision"], "body": new_body})

            gw_py = _gateway_python()
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(fake_home), "USERPROFILE": str(fake_home),
                "SECOND_BRAIN_GATEWAY_HOME": str(gw_home),
                "PYTHONSAFEPATH": "1", "PYTHONPATH": f"{ROOT}{os.pathsep}{ROOT / 'gateway'}",
            }
            metrics: list[dict[str, Any]] = []
            with _directions_mcp_server() as mcp_url:
                rev = _activate_three_dir_bundle(gw_py, env, gw_home, vault, base, mcp_url)
                for dir_key, env_key, src_key, _inst, res_name, tool, ok_args, deny_args, foreign, bad_scope, inc_args, marker in specs:
                    dir_id = generated["directions"][dir_key]
                    env_id = generated["environments"][env_key]
                    ctx = run_cli_json(vault, "source-context", env_id, src_key, "--limit", "5", json_flag=True)
                    self.assertEqual(ctx["items"][0]["resource"], res_name)
                    out = _run_stdio_session(
                        gw_py, env, gw_home, rev, env_key, tool, ok_args, deny_args, foreign, bad_scope, inc_args,
                    )
                    self.assertEqual(out["listed"], [tool])
                    self.assertFalse(out["ok"].get("isError"))
                    self.assertIn(marker, json.dumps(out["ok"]))
                    for other_marker in ("SHOPLATENCY142MS", "TRIPTR42R70800Z", "SCENTF03SD224H"):
                        if other_marker != marker:
                            self.assertNotIn(other_marker, json.dumps(out["ok"]))
                    self.assertIn("gateway/rows.", json.dumps(out["denyRows"]))
                    self.assertIn("gateway_denied", json.dumps(out["denyForeign"]))
                    self.assertIn("gateway/scope.", json.dumps(out["denyScope"]))
                    self.assertTrue(out["inc"]["_meta"]["second-brain/incomplete"])

                    env_path = vault / ctx["path"]
                    env_rec = core.read_record(env_path)
                    cite_line = ctx["items"][0]["line"]
                    cite_str = f"[{env_path.stem} · {cite_line}]({env_path.name}#L{cite_line}@{env_rec['revision']})"
                    self.assertTrue(run_cli_json(vault, "verify-citations", data=[{"path": ctx["path"], "line": cite_line}])["allVerified"])
                    saved = run_cli_json(
                        vault, "create", "note", f"Разбор {env_key}", "--alias", "analysis/v1", "--direction", dir_id,
                        "--body", f"## Вопрос\nПроверка {env_key}?\n\n## Вывод\nНаблюдение {marker}.\n\n"
                        f"## Основания\n{cite_str}\n\n## Ограничения\nУчебный стенд; неполная страница проверена.\n\n"
                        f"## Следующая проверка\nПовтор.\n\n## Связи\n- environment: {env_id} [{env_path.stem}]({env_path.name})\n",
                    )
                    req_bytes = len(json.dumps(ok_args, separators=(",", ":")).encode("utf-8"))
                    resp_bytes = len(json.dumps(out["ok"], separators=(",", ":")).encode("utf-8"))
                    metrics.append({
                        "direction": dir_key, "environment": env_id, "skill": "brain-analyze",
                        "reqBytes": req_bytes, "respBytes": resp_bytes, "sourceCoords": res_name,
                        "incomplete": out["inc"]["_meta"]["second-brain/incomplete"],
                        "writeRevision": saved["revision"],
                    })

            self.assertEqual(len(metrics), 3)
            # Zero cross-direction leakage in local search
            for dir_key, _ek, _sk, _i, _r, _t, _ok, _d, _f, _bs, _inc, marker in specs:
                hits = run_cli_json(vault, "search", marker, "--match-mode", "all",
                                    "--direction", generated["directions"][dir_key], "--brief", json_flag=True)
                self.assertEqual(len(hits["items"]), 1)
                for other_dir in generated["directions"]:
                    if other_dir != dir_key:
                        other_hits = run_cli_json(vault, "search", marker, "--match-mode", "all",
                                                  "--direction", generated["directions"][other_dir], "--brief", json_flag=True)
                        self.assertEqual(other_hits["items"], [])

            # Local CLI + check + check --links + web dashboard work completely without Gateway
            empty_gw = base / "no-gateway-home"
            with patch.dict(os.environ, {"HOME": str(fake_home), "SECOND_BRAIN_GATEWAY_HOME": str(empty_gw)}, clear=False):
                self.assertEqual(run_cli_json(vault, "check")["status"], "ok")
                self.assertEqual(run_cli_json(vault, "check", "--links")["status"], "ok")
                self.assertGreaterEqual(len(run_cli_json(vault, "overview", "--states")["items"]), 3)
                httpd, thread = webserver.start_background(vault, port=0, language="ru")
                try:
                    jar = http.cookiejar.CookieJar()
                    opener = build_opener(HTTPCookieProcessor(jar))
                    port_url = f"http://127.0.0.1:{httpd.server_port}"
                    opener.open(work_control.owner_url(httpd.server_port, httpd.owner.key), timeout=5).read()
                    for route in ("/api/workspace", "/api/direction-states", "/api/check", "/api/gateway"):
                        data = json.loads(opener.open(Request(f"{port_url}{route}"), timeout=5).read().decode("utf-8"))
                        self.assertIsInstance(data, dict)
                    gw_state = json.loads(opener.open(Request(f"{port_url}/api/gateway"), timeout=5).read().decode("utf-8"))
                    self.assertFalse(gw_state["configured"])
                finally:
                    webserver.stop_background(httpd, thread)


if __name__ == "__main__":
    unittest.main()
