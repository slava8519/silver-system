"""Expose a scoped list of external reads over stdio with a fresh upstream session per call."""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from second_brain.core import api as core_api

from .external import check_identity, check_launch

Json = dict[str, Any]
Invoke = Callable[[str, Json], Awaitable[Json]]
_VAR = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]{1,64}$")
RESERVED_HEADERS = frozenset({
    "authorization", "host", "content-length", "transfer-encoding",
    "connection", "upgrade", "te", "trailer", "cookie",
    "proxy-authorization", "accept", "content-type", "origin",
    "mcp-session-id", "mcp-protocol-version", "last-event-id",
})
_MAX_PAGES = 32
_MAX_TOOLS = 1024
_MAX_CATALOG_BYTES = 4 * 1024 * 1024


def _safe_log(record: logging.LogRecord) -> bool:
    # The SDK also uses logging.warning() on the root logger on malformed input.
    return "/mcp/" not in record.pathname.replace("\\", "/")


def _suppress_wire_logs() -> None:
    # SDK debug logs and exception tracebacks can contain messages, credentials or URLs.
    # This gateway process exposes only sanitized, application-level audit events.
    logging.getLogger().addFilter(_safe_log)
    for family in ("mcp", "httpx", "httpcore", "httpx_sse"):
        logger = logging.getLogger(family)
        logger.propagate = False
        if not logger.handlers:
            logger.addHandler(logging.NullHandler())


def _is_loopback_host(hostname: str) -> bool:
    return hostname.lower() == "localhost" or ip_address(hostname).is_loopback


def _url(value: str) -> None:
    if any(c.isspace() or ord(c) < 32 or c in "?#\\\x7f" for c in value):
        raise ValueError("server")
    url = urlsplit(value)
    if not url.hostname or "@" in url.netloc or "%" in url.netloc or url.port == 0:
        raise ValueError("server")
    if url.scheme != "https" and (url.scheme != "http" or not _is_loopback_host(url.hostname)):
        raise ValueError("server")
    # Reject ambiguous URL parsing before sending a bearer credential.
    parsed = httpx.URL(value)
    if parsed.host != url.hostname or parsed.scheme != url.scheme:
        raise ValueError("server")


def validate_server(server: Json) -> None:
    """Check structure only. Secrets are resolved when the connection is opened."""
    if not isinstance(server, dict):
        raise ValueError("server")
    if "url" in server:
        if set(server) - {"url", "bearerEnv", "headerEnv", "sessionHeader", "caBundle"} or not isinstance(server["url"], str):
            raise ValueError("server")
        try:
            _url(server["url"])
        except (ValueError, httpx.InvalidURL):
            raise ValueError("server") from None
        names: list[Any] = [server["bearerEnv"]] if "bearerEnv" in server else []
        seen_headers: set[str] = set()
        if "headerEnv" in server:
            header_env = server["headerEnv"]
            if not isinstance(header_env, dict):
                raise ValueError("server")
            for hdr, var_name in header_env.items():
                if not isinstance(hdr, str) or not HEADER_NAME_RE.fullmatch(hdr):
                    raise ValueError("server")
                low = hdr.lower()
                if low in RESERVED_HEADERS or low in seen_headers:
                    raise ValueError("server")
                seen_headers.add(low)
                names.append(var_name)
        if "sessionHeader" in server:
            sh = server["sessionHeader"]
            if not isinstance(sh, str) or not HEADER_NAME_RE.fullmatch(sh):
                raise ValueError("server")
            low = sh.lower()
            if low in RESERVED_HEADERS or low in seen_headers:
                raise ValueError("server")
        if "caBundle" in server:
            ca = server["caBundle"]
            if not isinstance(ca, str) or not ca or "\x00" in ca:
                raise ValueError("server")
            ca_path = Path(ca)
            if not ca_path.is_absolute() or ".." in ca_path.parts:
                raise ValueError("server")
    else:
        if set(server) - {"command", "args", "cwd", "env"} or "command" not in server:
            raise ValueError("server")
        for key in ("command", "cwd"):
            if key in server:
                path = server[key]
                if not isinstance(path, str) or "\x00" in path or not Path(path).is_absolute():
                    raise ValueError("server")
        args, env = server.get("args", []), server.get("env", {})
        if not isinstance(args, list) or not all(isinstance(s, str) and "\x00" not in s for s in args):
            raise ValueError("server")
        if not isinstance(env, dict):
            raise ValueError("server")
        check_launch(server["command"], args)
        names = [*env, *env.values()]
    if not all(isinstance(s, str) and _VAR.fullmatch(s) for s in names):
        raise ValueError("server")


async def _check_response(response: httpx.Response) -> None:
    # Recent SDKs may follow a same-origin redirect even with follow_redirects=False.
    if 300 <= response.status_code < 400:
        raise ValueError("upstream")


async def _limit_shutdown(request: httpx.Request) -> None:
    # A cancelled operation must not wait for a long response timeout on session teardown.
    if request.method == "DELETE":
        request.extensions["timeout"] = httpx.Timeout(1).as_dict()


def _secret(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ValueError("upstream")
    return value


def _http_headers_and_ssl(server: Json, session_id: str | None) -> tuple[dict[str, str], ssl.SSLContext | bool]:
    headers: dict[str, str] = {}
    if "bearerEnv" in server:
        token = _secret(server["bearerEnv"])
        if not re.fullmatch(r"[a-zA-Z0-9._~+/-]+=*", token):
            raise ValueError("upstream")
        headers["Authorization"] = "Bearer " + token
    if "headerEnv" in server:
        for hdr, var_name in server["headerEnv"].items():
            val = os.environ.get(var_name)
            if not val or val != val.strip() or not all(0x20 <= ord(ch) <= 0x7E for ch in val):
                raise ValueError("upstream")
            headers[hdr] = val
    if "sessionHeader" in server:
        sid = session_id if session_id is not None else secrets.token_hex(16)
        if not sid or sid != sid.strip() or not all(0x20 <= ord(ch) <= 0x7E for ch in sid):
            raise ValueError("upstream")
        headers[server["sessionHeader"]] = sid
    verify: ssl.SSLContext | bool = True
    if "caBundle" in server:
        try:
            resolved = Path(server["caBundle"]).resolve(strict=True)
            if not resolved.is_file():
                raise ValueError("upstream")
            verify = ssl.create_default_context(cafile=str(resolved))
        except (OSError, ssl.SSLError, ValueError):
            raise ValueError("upstream") from None
    return headers, verify


@asynccontextmanager
async def _session(server: Json, *, session_id: str | None = None) -> AsyncIterator[ClientSession]:
    """Never reuse an authenticated connection or cookies across calls."""
    validate_server(server)
    _suppress_wire_logs()
    async with AsyncExitStack() as stack:
        if "url" in server:
            headers, verify = _http_headers_and_ssl(server, session_id)
            client = await stack.enter_async_context(httpx.AsyncClient(
                headers=headers, verify=verify, trust_env=False, follow_redirects=False,
                timeout=httpx.Timeout(120, connect=5, write=5),
                event_hooks={"request": [_limit_shutdown], "response": [_check_response]},
            ))
            reader, writer, _ = await stack.enter_async_context(
                streamable_http_client(server["url"], http_client=client)
            )
        else:
            params = StdioServerParameters(
                command=server["command"], args=server.get("args", []), cwd=server.get("cwd"),
                env={key: _secret(name) for key, name in server.get("env", {}).items()},
            )
            stderr = stack.enter_context(open(os.devnull, "w", encoding="utf-8"))
            reader, writer = await stack.enter_async_context(stdio_client(params, errlog=stderr))
        session = await stack.enter_async_context(ClientSession(reader, writer))
        hello = await session.initialize()
        check_identity(hello.serverInfo.name)
        yield session


def _canonical(data: Any) -> bytes:
    return core_api.compact_json(data).encode()


def active_secrets(server: Json, session_id: str | None = None) -> set[str]:
    secrets_set: set[str] = set()
    bearer_env = server.get("bearerEnv")
    if isinstance(bearer_env, str):
        val = os.environ.get(bearer_env)
        if val:
            secrets_set.add(val)
    if "sessionHeader" in server and session_id:
        secrets_set.add(session_id)
    return secrets_set


def _check_no_secret_leak(payload: Any, active: set[str]) -> None:
    if not active:
        return
    serialized = _canonical(payload).decode("utf-8")
    for secret in active:
        if secret and secret in serialized:
            raise ValueError("upstream")


async def _catalog(session: ClientSession) -> dict[str, Json]:
    tools: dict[str, Json] = {}
    seen: set[str] = set()
    size = 0
    cursor = None
    for _ in range(_MAX_PAGES):
        page = await session.list_tools(cursor=cursor)
        for tool in page.tools:
            entry = tool.model_dump(mode="json", by_alias=True, exclude_none=True)
            size += len(_canonical(entry))
            if not tool.name or tool.name in tools or len(tools) >= _MAX_TOOLS or size > _MAX_CATALOG_BYTES:
                raise ValueError("upstream")
            tools[tool.name] = entry
        cursor = page.nextCursor
        if cursor is None:
            return tools
        if not cursor or len(cursor) > 4096 or cursor in seen:
            raise ValueError("upstream")
        seen.add(cursor)
    raise ValueError("upstream")


async def discover(server: Json) -> list[Json]:
    """Enumerate all pages without calling an upstream tool."""
    sid = secrets.token_hex(16) if isinstance(server, dict) and "sessionHeader" in server else None
    try:
        ctx = _session(server, session_id=sid) if sid is not None else _session(server)
        async with ctx as session:
            entries = list((await _catalog(session)).values())
            _check_no_secret_leak(entries, active_secrets(server, sid))
            return entries
    except Exception:
        raise ValueError("upstream") from None


async def call(server: Json, expected: Json, arguments: Json, *, session_id: str | None = None) -> Json:
    """Match the entire live tool contract on the same connection used for the call."""
    dispatched = False
    sid = session_id if session_id is not None else (
        secrets.token_hex(16) if isinstance(server, dict) and "sessionHeader" in server else None
    )
    try:
        ctx = _session(server, session_id=sid) if sid is not None else _session(server)
        async with ctx as session:
            catalog = await _catalog(session)
            _check_no_secret_leak(list(catalog.values()), active_secrets(server, sid))
            name = expected["name"]
            if name in catalog and _canonical(catalog[name]) == _canonical(expected):
                dispatched = True
                reply = (await session.call_tool(name, arguments)).model_dump(
                    mode="json", by_alias=True, exclude_none=True,
                )
                _check_no_secret_leak(reply, active_secrets(server, sid))
                return reply
    except Exception as exc:
        # An AnyIO task group may wrap the transport failure. A call whose
        # request or response timed out can still be running upstream.
        uncertain = (httpx.WriteTimeout, httpx.ReadTimeout, TimeoutError)
        if dispatched and (isinstance(exc, uncertain)
                           or (isinstance(exc, ExceptionGroup) and exc.subgroup(uncertain))):
            raise TimeoutError("timeout") from None
        raise ValueError("upstream") from None
    raise ValueError("schema")


async def serve(tools: list[Json], invoke: Invoke) -> None:
    """Publish only approved tools. Never forward upstream prompts, resources or instructions."""
    _suppress_wire_logs()
    server: Server = Server("second-brain-gateway")
    approved = [types.Tool.model_validate(t) for t in tools]
    names = {t.name for t in approved}
    if len(names) != len(approved):
        raise ValueError("schema")

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return approved

    # The policy callback validates arguments and records safe reasons. SDK validation
    # errors could otherwise echo raw arguments before the callback can audit the call.
    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: Json) -> types.CallToolResult:
        try:
            if name in names:
                return types.CallToolResult.model_validate(await invoke(name, arguments))
        except Exception:
            pass
        return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text="gateway_denied")])

    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())
