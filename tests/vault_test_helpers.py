"""Shared vault record, MCP call, and loopback HTTP JSON helpers for tests."""

from __future__ import annotations

import http.client
import json
from pathlib import Path
from typing import Any, Mapping

from second_brain.core import storage


def create_card(root: Path | str, kind: str, title: str, body: str = "", **fields: Any) -> str:
    """Create a managed vault card and return its record ID."""
    path = storage.create(root, kind, title, body, **fields)
    return storage.read_record(path)["id"]


def call_mcp(server: Any, name: str, args: Mapping[str, Any], *, from_text: bool = False) -> dict[str, Any]:
    """Invoke an in-process MCP tool, assert success, and return its structured JSON payload."""
    resp = server.call_tool(name, dict(args))
    if resp.get("isError"):
        raise AssertionError(f"MCP {name}({args}) failed: {resp}")
    if from_text:
        return json.loads(resp["content"][0]["text"])
    return resp["structuredContent"]


def http_json_request(
    httpd: Any,
    path: str,
    payload: Any = None,
    *,
    method: str | None = None,
    expected_status: int | None = 200,
    headers: Mapping[str, str] | None = None,
    owner: bool = False,
    ensure_ascii: bool = True,
    timeout: int = 5,
) -> Any:
    """Send a loopback HTTP request to a test server and decode its JSON/text response."""
    port = httpd if isinstance(httpd, int) else httpd.server_port
    req_method = method or ("GET" if payload is None else "POST")
    req_headers: dict[str, str] = {"Content-Type": "application/json"}
    if not isinstance(httpd, int):
        req_headers["Origin"] = f"http://127.0.0.1:{port}"
        binding = getattr(httpd, "vault_binding", None)
        if binding is not None:
            req_headers["X-Brain-Vault"] = binding
        if owner:
            req_headers["Cookie"] = httpd.owner.cookie
    if headers:
        req_headers.update(headers)
    body = None if payload is None else json.dumps(payload, ensure_ascii=ensure_ascii).encode("utf-8")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(req_method, path, body=body, headers=req_headers)
        response = conn.getresponse()
        raw = response.read().decode("utf-8")
        ctype = response.getheader("Content-Type") or ""
        parsed = json.loads(raw) if "json" in ctype else raw
        if expected_status is not None and response.status != expected_status:
            raise AssertionError(f"{req_method} {path} -> {response.status} (expected {expected_status}): {raw[:2000]}")
        return parsed if expected_status is not None else (response.status, parsed)
    finally:
        conn.close()
