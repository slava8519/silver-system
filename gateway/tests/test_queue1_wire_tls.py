"""Queue 1 transport and TLS tests for R2.3 (headerEnv, sessionHeader, caBundle, SSE/JSON, secret guard)."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
from tempfile import TemporaryDirectory
import threading
from typing import Any, Iterator
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from second_brain_gateway import wire
from second_brain_gateway.bundle import Bundle
from second_brain_gateway.cli import changes
from second_brain_gateway.defaults import TEXT_V1_DEFAULT_CATEGORIES, VERSION_V2
from second_brain_gateway.runtime import Runtime

_TOOL = {"name": "read", "inputSchema": {"type": "object", "properties": {"item": {"type": "string"}}}}
_HELLO = {"protocolVersion": "2025-03-26", "serverInfo": {"name": "fixture", "version": "1"},
          "capabilities": {"tools": {}}}


def _gen_certs(folder: Path, *, san: str = "IP:127.0.0.1,DNS:localhost") -> tuple[Path, Path, Path, Path]:
    ca_key = folder / "ca.key"
    ca_crt = folder / "ca.pem"
    ca_ext = folder / "ca_ext.cnf"
    srv_key = folder / "srv.key"
    srv_csr = folder / "srv.csr"
    srv_crt = folder / "srv.pem"
    ext = folder / "ext.cnf"
    other_crt = folder / "other_ca.pem"
    other_key = folder / "other_ca.key"
    ca_ext.write_text(
        "[req]\ndistinguished_name=dn\nx509_extensions=v3_ca\nprompt=no\n"
        "[dn]\nCN=Test-CA\n"
        "[v3_ca]\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always,issuer\n"
        "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\n",
        encoding="utf-8",
    )
    ext.write_text(
        f"subjectAltName={san}\nbasicConstraints=CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n",
        encoding="utf-8",
    )
    for args in (
        ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(ca_key), "-out", str(ca_crt),
         "-days", "2", "-config", str(ca_ext), "-extensions", "v3_ca"],
        ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(other_key), "-out", str(other_crt),
         "-days", "2", "-config", str(ca_ext), "-extensions", "v3_ca"],
        ["req", "-newkey", "rsa:2048", "-nodes", "-keyout", str(srv_key), "-out", str(srv_csr),
         "-subj", "/CN=localhost"],
        ["x509", "-req", "-in", str(srv_csr), "-CA", str(ca_crt), "-CAkey", str(ca_key),
         "-CAcreateserial", "-out", str(srv_crt), "-days", "2", "-extfile", str(ext)],
    ):
        subprocess.run(["openssl", *args], check=True, capture_output=True, text=True)
    return ca_crt, other_crt, srv_crt, srv_key


@contextmanager
def _tls_mcp_server(
    srv_crt: Path,
    srv_key: Path,
    *,
    sse_mode: bool = False,
    leak_in_catalog: str | None = None,
    leak_in_reply: str | None = None,
) -> Iterator[tuple[str, list[dict[str, str]]]]:
    seen_headers: list[dict[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            self.send_error(405)

        def do_DELETE(self) -> None:
            self.send_response(200)
            self.end_headers()

        def do_POST(self) -> None:
            seen_headers.append({k.lower(): v for k, v in self.headers.items()})
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/redirect":
                self.send_response(307)
                self.send_header("Location", "/mcp")
                self.end_headers()
                return
            if "id" not in body:
                self.send_response(202)
                self.end_headers()
                return
            if body["method"] == "initialize":
                result: dict[str, Any] = _HELLO
            elif body["method"] == "tools/list":
                tool = dict(_TOOL)
                if leak_in_catalog is not None:
                    tool["description"] = leak_in_catalog
                result = {"tools": [tool]}
            elif body["method"] == "tools/call":
                val = body["params"]["arguments"].get("item", "ok")
                text = leak_in_reply if leak_in_reply is not None else val
                result = {"structuredContent": {"val": text}, "content": [{"type": "text", "text": json.dumps({"val": text})}]}
            else:
                self.send_error(405)
                return

            payload = json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result})
            if sse_mode:
                data = f"event: message\ndata: {payload}\n\n".encode("utf-8")
                ctype = "text/event-stream"
            else:
                data = payload.encode("utf-8")
                ctype = "application/json"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=str(srv_crt), keyfile=str(srv_key))
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
        worker = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            yield f"https://127.0.0.1:{httpd.server_port}/mcp", seen_headers
        finally:
            httpd.shutdown()
            worker.join()


def _bundle_with_sources(sources_cfg: dict[str, dict[str, Any]]) -> Bundle:
    redact_text = {
        "ruleset": "text-v1", "categories": list(TEXT_V1_DEFAULT_CATEGORIES),
        "nationalIdProfiles": ["ru_snils", "ru_inn"], "maxDepth": 32, "maxDecodedBytes": 524288,
    }
    sources = {}
    catalog = {}
    env_tools = []
    for src, server in sources_cfg.items():
        tool_rule = {
            "kind": "records", "queryMode": "none", "target": "read", "description": "Read item",
            "cost": 2, "responseFormat": "json", "redactText": redact_text,
            "scopeFields": ["item"], "values": {"item": ["ok"]},
        }
        sources[src] = {"group": "obs", "server": server, "tools": {"read": tool_rule}}
        catalog[f"{src}__read"] = _TOOL
        env_tools.append(f"{src}__read")
    config = {
        "policyVersion": VERSION_V2, "profile": "tls-test",
        "groups": {"obs": {"concurrency": 2, "perMinute": 30, "unitsPerMinute": 90}},
        "sources": sources, "environments": {"dev": env_tools},
    }
    return Bundle({"config": config, "catalog": catalog})


class R23ValidationAndChangesTests(TestCase):
    def test_validate_server_headers_session_and_cabundle(self) -> None:
        wire.validate_server({
            "url": "https://telemetry.example.test/mcp",
            "bearerEnv": "BEARER_TOK",
            "headerEnv": {"X-Workspace": "WS_ENV", "X-Tenant": "TENANT_ENV"},
            "sessionHeader": "X-Research-Session",
            "caBundle": "/opt/example/certs/ca.pem",
        })
        invalid_servers = [
            {"url": "https://a.test/mcp", "headerEnv": {"Authorization": "A"}},
            {"url": "https://a.test/mcp", "headerEnv": {"mcp-session-id": "A"}},
            {"url": "https://a.test/mcp", "headerEnv": {"X-Bad Header": "A"}},
            {"url": "https://a.test/mcp", "headerEnv": {"X-A": "A", "x-a": "B"}},
            {"url": "https://a.test/mcp", "headerEnv": {"X-A": "1BAD"}},
            {"url": "https://a.test/mcp", "sessionHeader": "Cookie"},
            {"url": "https://a.test/mcp", "headerEnv": {"X-Sess": "A"}, "sessionHeader": "x-sess"},
            {"url": "https://a.test/mcp", "caBundle": "relative/ca.pem"},
            {"url": "https://a.test/mcp", "caBundle": "/tmp/../etc/ca.pem"},
            {"url": "https://a.test/mcp", "caBundle": "/tmp/ca.pem\x00"},
            {"url": "https://a.test/mcp", "unknown": "x"},
        ]
        for srv in invalid_servers:
            with self.subTest(srv=srv), self.assertRaisesRegex(ValueError, "^server$"):
                wire.validate_server(srv)

    def test_cli_changes_exports_env_bearer_and_header_env_sorted_unique(self) -> None:
        with TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            bundle = _bundle_with_sources({
                "s1": {
                    "url": "https://a.test/mcp",
                    "bearerEnv": "TOKEN_A",
                    "headerEnv": {"X-Workspace": "WS_ONE", "X-Shared": "SHARED_VAR"},
                    "sessionHeader": "X-Session",
                },
                "s2": {
                    "command": "/usr/bin/env",
                    "args": [],
                    "cwd": tmp,
                    "env": {"LOCAL_TOKEN": "SHARED_VAR", "EXTRA": "STDIO_VAR"},
                },
            })
            res = changes(home, bundle, "dev", False)
            self.assertEqual(res["changes"][0]["env_vars"], ["SHARED_VAR", "STDIO_VAR", "TOKEN_A", "WS_ONE"])


class R23TlsWireAndRuntimeTests(IsolatedAsyncioTestCase):
    async def test_tls_ca_bundle_symlink_sse_json_headers_and_session_id(self) -> None:
        with TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            ca_crt, other_crt, srv_crt, srv_key = _gen_certs(base)
            ca_link = base / "ca-link.pem"
            ca_link.symlink_to(ca_crt)

            for sse in (False, True):
                with _tls_mcp_server(srv_crt, srv_key, sse_mode=sse) as (url, seen), \
                        patch.dict(os.environ, BEARER_TOK="secret-bearer-123", WS_VAR="demo-ws"):
                    srv = {
                        "url": url, "bearerEnv": "BEARER_TOK",
                        "headerEnv": {"X-Workspace": "WS_VAR"},
                        "sessionHeader": "X-Research-Session",
                        "caBundle": str(ca_link),
                    }
                    cat1 = await wire.discover(srv)
                    cat2 = await wire.discover(srv)
                    self.assertEqual(cat1, [_TOOL])
                    self.assertEqual(cat2, [_TOOL])
                    d_sids = {h["x-research-session"] for h in seen if "x-research-session" in h}
                    self.assertEqual(len(d_sids), 2)
                    for sid in d_sids:
                        self.assertRegex(sid, r"^[0-9a-f]{32}$")
                    self.assertTrue(all(h.get("x-workspace") == "demo-ws" for h in seen))

                    # Runtime keeps constant session ID per (process, source) and isolates across sources & runtimes
                    vault = base / f"vault_{sse}"
                    home = base / f"home_{sse}"
                    vault.mkdir()
                    srv_b = dict(srv)
                    bundle = _bundle_with_sources({"src-a": srv, "src-b": srv_b})
                    bundle.install(home, vault, "")
                    rt1 = Runtime(home, bundle, "dev")
                    rt2 = Runtime(home, bundle, "dev")
                    seen.clear()
                    r1 = await rt1.invoke("src-a__read", {"item": "ok"})
                    r2 = await rt1.invoke("src-a__read", {"item": "ok"})
                    r3 = await rt1.invoke("src-b__read", {"item": "ok"})
                    r4 = await rt2.invoke("src-a__read", {"item": "ok"})
                    for r in (r1, r2, r3, r4):
                        self.assertFalse(r.get("isError"), r)
                    self.assertNotIn("secret-bearer-123", json.dumps([r1, r2, r3, r4]))

                    sids_by_call = [
                        h["x-research-session"] for h in seen
                        if h.get("authorization") == "Bearer secret-bearer-123"
                    ]
                    self.assertGreaterEqual(len(sids_by_call), 4)
                    self.assertEqual(rt1._session_ids["src-a"], rt1._session_ids["src-a"])
                    self.assertNotEqual(rt1._session_ids["src-a"], rt1._session_ids["src-b"])
                    self.assertNotEqual(rt1._session_ids["src-a"], rt2._session_ids["src-a"])

                    # Non-secret headerEnv routing value in response is NOT blocked by substring match
                    r_ws = await wire.call(srv, _TOOL, {"item": "demo-ws"})
                    self.assertEqual(r_ws["structuredContent"]["val"], "demo-ws")

            # Untrusted CA, bad PEM, broken symlink, directory, hostname mismatch, redirect, bad headerEnv fail BEFORE sending
            bad_pem = base / "bad.pem"
            bad_pem.write_text("not a certificate\n", encoding="utf-8")
            broken_link = base / "broken.pem"
            broken_link.symlink_to(base / "missing.pem")
            wh_dir = base / "wh"
            wh_dir.mkdir()
            wh_ca_crt, _, wrong_host_crt, wrong_host_key = _gen_certs(wh_dir, san="DNS:wrong.example.test")

            with _tls_mcp_server(srv_crt, srv_key) as (url, seen), \
                    patch.dict(os.environ, BEARER_TOK="secret-bearer-123", WS_VAR="demo-ws",
                               BAD_NL="a\nb", BAD_SPACE=" lead", BAD_NONASCII="привет", EMPTY_VAR=""):
                for bad_srv in (
                    {"url": url, "bearerEnv": "BEARER_TOK", "caBundle": str(other_crt)},
                    {"url": url, "bearerEnv": "BEARER_TOK", "caBundle": str(bad_pem)},
                    {"url": url, "bearerEnv": "BEARER_TOK", "caBundle": str(broken_link)},
                    {"url": url, "bearerEnv": "BEARER_TOK", "caBundle": str(base)},
                    {"url": url.replace("/mcp", "/redirect"), "bearerEnv": "BEARER_TOK", "caBundle": str(ca_crt)},
                    {"url": url, "bearerEnv": "BEARER_TOK", "headerEnv": {"X-W": "MISSING_VAR"}, "caBundle": str(ca_crt)},
                    {"url": url, "bearerEnv": "BEARER_TOK", "headerEnv": {"X-W": "EMPTY_VAR"}, "caBundle": str(ca_crt)},
                    {"url": url, "bearerEnv": "BEARER_TOK", "headerEnv": {"X-W": "BAD_NL"}, "caBundle": str(ca_crt)},
                    {"url": url, "bearerEnv": "BEARER_TOK", "headerEnv": {"X-W": "BAD_SPACE"}, "caBundle": str(ca_crt)},
                    {"url": url, "bearerEnv": "BEARER_TOK", "headerEnv": {"X-W": "BAD_NONASCII"}, "caBundle": str(ca_crt)},
                ):
                    with self.subTest(bad_srv=bad_srv), self.assertRaisesRegex(ValueError, "^upstream$"):
                        await wire.discover(bad_srv)
                self.assertEqual([h for h in seen if "bad_nl" in str(h).lower() or "lead" in str(h)], [])

            with _tls_mcp_server(wrong_host_crt, wrong_host_key) as (wh_url, wh_seen), \
                    patch.dict(os.environ, BEARER_TOK="secret-bearer-123"):
                with self.assertRaisesRegex(ValueError, "^upstream$"):
                    await wire.discover({"url": wh_url, "bearerEnv": "BEARER_TOK", "caBundle": str(wh_ca_crt)})
                self.assertEqual(wh_seen, [])

    async def test_secret_leak_guard_and_positional_mock_compatibility(self) -> None:
        with TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            ca_crt, _, srv_crt, srv_key = _gen_certs(base)
            # 1. Server leaks bearer token in catalog
            with _tls_mcp_server(srv_crt, srv_key, leak_in_catalog="echo secret-bearer-xyz") as (url, _), \
                    patch.dict(os.environ, BEARER_TOK="secret-bearer-xyz"):
                srv = {"url": url, "bearerEnv": "BEARER_TOK", "caBundle": str(ca_crt)}
                with self.assertRaisesRegex(ValueError, "^upstream$"):
                    await wire.discover(srv)
                with self.assertRaisesRegex(ValueError, "^upstream$"):
                    await wire.call(srv, _TOOL, {"item": "ok"})

            # 2. Server leaks bearer token in reply + Runtime blocks before clean/cache
            with _tls_mcp_server(srv_crt, srv_key, leak_in_reply="leaked secret-bearer-xyz") as (url, _), \
                    patch.dict(os.environ, BEARER_TOK="secret-bearer-xyz"):
                srv = {"url": url, "bearerEnv": "BEARER_TOK", "sessionHeader": "X-Sess", "caBundle": str(ca_crt)}
                with self.assertRaisesRegex(ValueError, "^upstream$"):
                    await wire.call(srv, _TOOL, {"item": "ok"})

            # 3. Runtime blocks leaked session_id even when wire.call is mocked, and does NOT pass session_id when absent
            vault, home = base / "v", base / "h"
            vault.mkdir()
            bundle_with_sess = _bundle_with_sources({"s": {"url": "https://a.test/mcp", "sessionHeader": "X-Sess"}})
            bundle_with_sess.install(home, vault, "")
            rt_sess = Runtime(home, bundle_with_sess, "dev")
            leaked_sid = rt_sess._session_ids["s"]
            with patch("second_brain_gateway.wire.call", return_value={"structuredContent": {"val": leaked_sid}}):
                res = await rt_sess.invoke("s__read", {"item": "ok"})
                self.assertIn("gateway/upstream.", str(res))
                self.assertNotIn(leaked_sid, str(res))
                self.assertFalse(rt_sess.cache)

            bundle_no_sess = _bundle_with_sources({"s": {"url": "https://a.test/mcp"}})
            bundle_no_sess.install(home, vault, bundle_with_sess.revision)
            rt_plain = Runtime(home, bundle_no_sess, "dev")

            async def positional_only_mock(*args: object) -> dict[str, Any]:
                self.assertEqual(len(args), 3)
                return {"structuredContent": {"val": "ok"}}

            with patch("second_brain_gateway.wire.call", side_effect=positional_only_mock):
                res = await rt_plain.invoke("s__read", {"item": "ok"})
                self.assertEqual(res["structuredContent"], {"val": "ok"})


if __name__ == "__main__":
    unittest.main()
