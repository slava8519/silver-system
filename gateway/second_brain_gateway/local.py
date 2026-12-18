"""One session owner for the installed, vault-bound Second Brain subprocess."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import sysconfig
from time import monotonic
from types import TracebackType
from typing import Any

from mcp import ClientSession, McpError, StdioServerParameters, types
from mcp.client.stdio import stdio_client
import second_brain
from second_brain.gateway import api
from second_brain.interfaces.mcp.mcp_schemas import SERVER_NAME, SERVER_VERSION, SUPPORTED_PROTOCOL_VERSIONS

Json = dict[str, Any]
Check = Callable[[], None]
Operation = Callable[[ClientSession, types.InitializeResult], Awaitable[Json]]
MAX_REPLY = 16 * 1024 * 1024
MAX_WAITING = 8
QUEUE_TIMEOUT = 10.0
OPERATION_TIMEOUT = 120.0
CONNECT_TIMEOUT = 15.0
HEARTBEAT = 0.5
AUDIT_INTERVAL = 1.0


@dataclass
class _Job:
    request: Operation
    before_send: Check
    reply: asyncio.Future[Json]
    expiry: asyncio.TimerHandle
    handshake: bool
    bound_admission: bool


@dataclass
class _Connection:
    client: ClientSession
    hello: types.InitializeResult
    eof: Callable[[], bool]


def _encode(data: object) -> bytes:
    return json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _error(job: _Job, error: Exception) -> None:
    if not job.reply.done():
        job.reply.set_exception(error)


class LocalSession:
    """A failed request is never resubmitted. A new request may open a fresh child."""

    def __init__(
        self, home: Path, vault: Path, revision: str, tools: list[Json], *,
        lang: str | None = None, web_port: int = 0, verify: Check | None = None,
        restricted: bool = False, session: str = "", verify_start: Check | None = None,
        verify_idle: Check | None = None,
    ) -> None:
        self.home = home.absolute()
        self.vault = vault.absolute()
        self.revision = revision
        self.session = session
        self.restricted = restricted
        self.lang = lang
        self.web_port = web_port
        self.verify = verify
        self.verify_start = verify_start
        self.verify_idle = verify_idle
        self.protocol: str | None = None
        self.client_protocol: str | None = None
        self.starts = self.catalog_reads = 0
        if restricted:
            tools = [tool for tool in tools if tool["name"] == "record_get"]
        self._catalog = _encode(tools)
        self._names = frozenset(t["name"] for t in tools)
        self._queue: deque[_Job] = deque()
        self._pending = asyncio.Event()
        self._stack = AsyncExitStack()
        self._connection: _Connection | None = None
        self._worker: asyncio.Task[None] | None = None
        self._monitor: asyncio.Task[None] | None = None
        self._auditor: asyncio.Task[None] | None = None
        self._starts: deque[float] = deque()
        self._closed = False

    async def __aenter__(self) -> LocalSession:
        if self._worker is not None or self._closed:
            raise ValueError("stale_profile")
        self.check()
        self._worker = asyncio.create_task(self._run())
        self._monitor = asyncio.create_task(self._watch())
        if self.verify_idle:
            self._auditor = asyncio.create_task(self._audit(self.verify_idle))
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None,
    ) -> None:
        self._revoke()
        for task in (self._monitor, self._auditor):
            if task:
                task.cancel()
        tasks = [t for t in (self._worker, self._monitor, self._auditor) if t]
        await asyncio.gather(*tasks, return_exceptions=True)

    def _revoke(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._worker and self._worker is not asyncio.current_task():
            self._worker.cancel()
        while self._queue:
            job = self._queue.popleft()
            job.expiry.cancel()
            _error(job, ValueError("stale_profile"))

    def check(self) -> None:
        """Permanently invalidate this launch if the vault, session or installation changed."""
        self._verify(bound_admission=False)

    def _verify(self, *, bound_admission: bool) -> None:
        # Only Daily tool calls check this exact path and revision inside both
        # admission transactions. Standalone transport, startup, extensions and
        # heartbeat still need the independent binding lookup.
        try:
            if self._closed or (not bound_admission and
                                api.local_root(self.home, self.revision, session=self.session) != self.vault):
                raise ValueError("stale_profile")
            if self.verify:
                self.verify()
        except Exception:
            self._revoke()
            raise ValueError("stale_profile") from None

    async def _watch(self) -> None:
        while not self._closed:
            await asyncio.sleep(HEARTBEAT)
            try:
                self.check()
            except ValueError:
                return

    async def _audit(self, verify: Check) -> None:
        while not self._closed:
            await asyncio.sleep(AUDIT_INTERVAL)
            try:
                await asyncio.to_thread(verify)
            except Exception:
                self._revoke()
                return

    def _parameters(self) -> StdioServerParameters:
        package = Path(second_brain.__file__).resolve().parent.parent
        purelib = Path(sysconfig.get_path("purelib")).resolve()
        platlib = Path(sysconfig.get_path("platlib")).resolve()
        checkout = None if package in (purelib, platlib) else package
        flag = "-I" if checkout is None else "-s"
        args = [flag, "-m", "second_brain.mcp_server", "--vault", str(self.vault), "--web-port", str(self.web_port)]
        if self.lang:
            args.extend(["--lang", self.lang])
        # stdio_client adds only its platform allowlist (HOME, PATH, etc.).
        env = {
            "SECOND_BRAIN_GATEWAY_HOME": str(self.home),
            "SECOND_BRAIN_GATEWAY_REVISION": self.revision,
            "SECOND_BRAIN_GATEWAY_SESSION": self.session,
            "SECOND_BRAIN_GATEWAY_MODE": "investigation" if self.restricted else "daily",
        }
        if checkout is not None:
            env["PYTHONPATH"] = str(checkout)
            env["PYTHONSAFEPATH"] = "1"
        return StdioServerParameters(command=sys.executable, args=args, cwd=self.home, env=env)

    async def _disconnect(self) -> None:
        self._connection = None
        try:
            await self._stack.aclose()
        except Exception:
            # SDK task group failures can include raw JSON-RPC messages.
            pass

    @property
    def connected(self) -> bool:
        """Whether the SDK still has an open response channel for the current child."""
        return self._connection is not None and not self._connection.eof()

    async def _connect(self) -> _Connection:
        if self._connection and self.connected:
            return self._connection
        await self._disconnect()
        now = monotonic()
        while self._starts and now - self._starts[0] > 60:
            self._starts.popleft()
        if len(self._starts) >= 3:
            raise ValueError("retry_limit")
        self.check()
        if self.verify_start:
            try:
                await asyncio.to_thread(self.verify_start)
            except Exception:
                self._revoke()
                raise ValueError("stale_profile") from None
            self.check()
        self._starts.append(now)
        self.starts += 1
        stderr = self._stack.enter_context(open(os.devnull, "w", encoding="utf-8"))
        reader, writer = await self._stack.enter_async_context(stdio_client(self._parameters(), errlog=stderr))
        client = await self._stack.enter_async_context(ClientSession(reader, writer))
        hello = await client.initialize()
        self.protocol = str(hello.protocolVersion)
        if (hello.serverInfo.name != SERVER_NAME or hello.serverInfo.version != SERVER_VERSION
                or hello.protocolVersion not in SUPPORTED_PROTOCOL_VERSIONS or hello.capabilities.tools is None):
            raise ValueError("schema")
        if self.restricted and (hello.instructions or hello.capabilities.resources or hello.capabilities.prompts):
            raise ValueError("schema")
        self.catalog_reads += 1
        page = await client.list_tools()
        tools = [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in page.tools]
        if page.nextCursor is not None or _encode(tools) != self._catalog:
            raise ValueError("schema")
        self._connection = _Connection(client, hello, lambda: reader.statistics().open_send_streams == 0)
        return self._connection

    async def _run(self) -> None:
        # All AnyIO contexts are entered/exited in this task, in strict LIFO order.
        try:
            while not self._closed:
                if not self._queue:
                    self._pending.clear()
                    await self._pending.wait()
                    continue
                job = self._queue.popleft()
                job.expiry.cancel()
                if job.expiry.when() <= asyncio.get_running_loop().time():
                    _error(job, ValueError("queue_timeout"))
                if job.reply.done():
                    continue
                try:
                    await self._execute(job)
                except asyncio.CancelledError:
                    _error(job, ValueError("stale_profile"))
                    raise
                except Exception:
                    _error(job, ValueError("stale_profile" if self._closed else "upstream"))
                    await self._disconnect()
                # Give the requester a chance to settle the durable send marker.
                await asyncio.sleep(0)
        finally:
            self._revoke()
            await self._disconnect()

    async def _execute(self, job: _Job) -> None:
        if job.handshake:
            self.check()
            try:
                job.before_send()
            except Exception as exc:
                _error(job, exc)
                return
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT):
                conn = await self._connect()
        except Exception as exc:
            known = {"schema", "retry_limit", "stale_profile"}
            code = str(exc) if isinstance(exc, ValueError) and str(exc) in known else "upstream"
            _error(job, ValueError("timeout" if isinstance(exc, TimeoutError) else code))
            await self._disconnect()
            return
        if job.reply.done():
            return
        self._verify(bound_admission=job.bound_admission)
        if not job.handshake:
            try:
                job.before_send()
            except Exception as exc:
                if job.bound_admission and isinstance(exc, ValueError) and str(exc) == "stale_profile":
                    self._revoke()
                _error(job, exc)
                return
        try:
            async with asyncio.timeout(OPERATION_TIMEOUT):
                result = await job.request(conn.client, conn.hello)
            if len(_encode(result)) > MAX_REPLY:
                _error(job, ValueError("response_size"))
            elif not job.reply.done():
                job.reply.set_result(result)
        except TimeoutError:
            _error(job, ValueError("timeout"))
            await self._disconnect()
        except McpError as exc:
            if exc.error.code in (-32002, -32602):
                _error(job, exc)
            else:
                _error(job, ValueError("upstream"))
                await self._disconnect()

    async def _submit(
        self, operation: Operation, before_send: Check, *, handshake: bool = False, bound_admission: bool = False,
    ) -> Json:
        self._verify(bound_admission=bound_admission)
        if not self._worker or self._worker.done():
            raise ValueError("stale_profile")
        if len(self._queue) >= MAX_WAITING:
            raise ValueError("queue_full")
        loop = asyncio.get_running_loop()
        reply: asyncio.Future[Json] = loop.create_future()

        def expire() -> None:
            if not reply.done():
                reply.set_exception(ValueError("queue_timeout"))

        timer = loop.call_later(QUEUE_TIMEOUT, expire)
        job = _Job(operation, before_send, reply, timer, handshake, bound_admission)
        self._queue.append(job)
        self._pending.set()
        try:
            return await reply
        finally:
            timer.cancel()
            if job in self._queue:
                self._queue.remove(job)

    async def call(
        self, name: str, args: Json, before_send: Check, *, cascade_revision: str = "", approval: bool = False,
        bound_admission: bool = False,
    ) -> Json:
        if name not in self._names or (self.restricted and (
            name != "record_get" or not {"id", "source_key"} <= args.keys()
            or args.keys() - {"id", "source_key", "limit", "offset"}
        )):
            raise ValueError("scope")

        async def send(client: ClientSession, hello: types.InitializeResult) -> Json:
            # before_send has consumed the owner's approval for this exact request.
            meta: Json = {}
            if cascade_revision:
                meta["second-brain/cascade"] = cascade_revision
            if approval and args.get("action") in (
                "close_with_cascade", "set_resolution", "criterion_resolve", "capture_file", "org_sync",
            ):
                meta["second-brain/approved"] = True
            if meta:
                reply = await client.call_tool(name, args, meta=meta)
            else:
                reply = await client.call_tool(name, args)
            return reply.model_dump(mode="json", by_alias=True, exclude_none=True)

        return await self._submit(send, before_send, bound_admission=bound_admission)

    async def extension(self, request: types.ClientRequestType | None, before_send: Check) -> Json:
        if self.restricted:
            raise ValueError("scope")

        async def send(client: ClientSession, hello: types.InitializeResult) -> Json:
            reply: types.Result
            if request is None:
                return {"instructions": hello.instructions}
            if isinstance(request, types.ListResourcesRequest):
                reply = await client.list_resources()
            elif isinstance(request, types.ListResourceTemplatesRequest):
                reply = await client.list_resource_templates()
            elif isinstance(request, types.ReadResourceRequest):
                reply = await client.read_resource(request.params.uri)
            elif isinstance(request, types.ListPromptsRequest):
                reply = await client.list_prompts()
            elif isinstance(request, types.GetPromptRequest):
                reply = await client.get_prompt(request.params.name, request.params.arguments)
            else:
                raise ValueError("scope")
            return reply.model_dump(mode="json", by_alias=True, exclude_none=True)

        return await self._submit(send, before_send, handshake=request is None)
