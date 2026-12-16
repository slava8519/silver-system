"""One local MCP server and isolated, short-lived external upstream sessions."""
from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import anyio
from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from mcp import ClientSession, McpError, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.shared.message import SessionMessage

from .local import LocalSession

Json = dict[str, Any]
Invoke = Callable[[str, Json], Awaitable[Json]]
CheckAccess = Callable[[str], None]
BeginAccess = Callable[[str], Callable[[bool], None]]
_VAR = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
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


def _url(value: str) -> None:
    if any(c.isspace() or ord(c) < 32 or c in "?#\\\x7f" for c in value):
        raise ValueError("server")
    url = urlsplit(value)
    if not url.hostname or "@" in url.netloc or "%" in url.netloc or url.port == 0:
        raise ValueError("server")
    if url.scheme != "https" and (url.scheme != "http" or not ip_address(url.hostname).is_loopback):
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
        if set(server) - {"url", "bearerEnv"} or not isinstance(server["url"], str):
            raise ValueError("server")
        try:
            _url(server["url"])
        except (ValueError, httpx.InvalidURL):
            raise ValueError("server") from None
        names = [server["bearerEnv"]] if "bearerEnv" in server else []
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


@asynccontextmanager
async def _session(server: Json) -> AsyncIterator[ClientSession]:
    """Never reuse an authenticated connection or cookies across calls."""
    validate_server(server)
    _suppress_wire_logs()
    async with AsyncExitStack() as stack:
        if "url" in server:
            headers = {}
            if "bearerEnv" in server:
                token = _secret(server["bearerEnv"])
                if not re.fullmatch(r"[a-zA-Z0-9._~+/-]+=*", token):
                    raise ValueError("upstream")
                headers["Authorization"] = "Bearer " + token
            client = await stack.enter_async_context(httpx.AsyncClient(
                headers=headers, trust_env=False, follow_redirects=False,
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
        await session.initialize()
        yield session


def _canonical(data: Json) -> bytes:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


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
    try:
        async with _session(server) as session:
            return list((await _catalog(session)).values())
    except Exception:
        raise ValueError("upstream") from None


async def call(server: Json, expected: Json, arguments: Json) -> Json:
    """Match the entire live tool contract on the same connection used for the call."""
    dispatched = False
    try:
        async with _session(server) as session:
            catalog = await _catalog(session)
            name = expected["name"]
            if name in catalog and _canonical(catalog[name]) == _canonical(expected):
                dispatched = True
                reply = await session.call_tool(name, arguments)
                return reply.model_dump(mode="json", by_alias=True, exclude_none=True)
    except Exception as exc:
        # An AnyIO task group may wrap the transport failure. A call whose
        # request or response timed out can still be running upstream.
        uncertain = (httpx.WriteTimeout, httpx.ReadTimeout, TimeoutError)
        if dispatched and (isinstance(exc, uncertain)
                           or (isinstance(exc, ExceptionGroup) and exc.subgroup(uncertain))):
            raise TimeoutError("timeout") from None
        raise ValueError("upstream") from None
    raise ValueError("schema")


class _Extensions:
    def __init__(self, daily: LocalSession, check: CheckAccess, begin: BeginAccess | None) -> None:
        self.daily = daily
        self.check = check
        self.begin = begin

    async def request(self, request: types.ClientRequestType | None) -> Json:
        channel = request.method if request else "initialize"
        finish: Callable[[bool], None] | None = None

        def before_send() -> None:
            nonlocal finish
            if self.begin is None:
                self.check(channel)
            else:
                finish = self.begin(channel)

        success = False
        try:
            self.check(channel)
            result = await self.daily.extension(request, before_send)
            success = True
            return result
        finally:
            if finish:
                finish(success)

    async def handle(self, request: types.ClientRequestType) -> types.ServerResult:
        try:
            return types.ServerResult.model_validate(await self.request(request))
        except McpError:
            raise
        except Exception:
            raise McpError(types.ErrorData(code=-32000, message="gateway_denied")) from None

    async def forward(
        self, responses: MemoryObjectReceiveStream[SessionMessage], writer: MemoryObjectSendStream[SessionMessage],
    ) -> None:
        # The SDK answers initialize itself using static options. Fill in only
        # that reply, checking the live binding even on a second initialize.
        async with responses, writer:
            async for message in responses:
                response = message.message.root
                if isinstance(response, types.JSONRPCResponse):
                    body = response.result
                    if {"protocolVersion", "serverInfo", "capabilities"} <= body.keys():
                        self.daily.client_protocol = str(body["protocolVersion"])
                        try:
                            data = await self.request(None)
                        except Exception:
                            # A paused vault still supports diagnostics and external routes.
                            data = {}
                        if data.get("instructions"):
                            body["instructions"] = data["instructions"]
                await writer.send(message)


async def serve(
    tools: list[Json], invoke: Invoke, *, daily: LocalSession | None = None,
    check_access: CheckAccess | None = None, begin_access: BeginAccess | None = None,
) -> None:
    """Publish only the approved local list and route requests through the policy callback."""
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
        if daily is None:
            await server.run(reader, writer, server.create_initialization_options())
            return
        if daily.restricted or check_access is None:
            raise ValueError("scope")
        extensions = _Extensions(daily, check_access, begin_access)
        for request in (types.ListResourcesRequest, types.ListResourceTemplatesRequest, types.ReadResourceRequest,
                        types.ListPromptsRequest, types.GetPromptRequest):
            server.request_handlers[request] = extensions.handle
        sender, responses = anyio.create_memory_object_stream[SessionMessage](0)
        async with anyio.create_task_group() as group, sender:
            group.start_soon(extensions.forward, responses, writer)
            await server.run(reader, sender, server.create_initialization_options())
