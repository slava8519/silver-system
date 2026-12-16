"""Control CLI workspaces and discover a live dashboard owned by another MCP session."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
import hashlib
import hmac
from http.client import HTTPConnection, HTTPException
import os
from pathlib import Path
import secrets
import stat
import struct
import sys
import tempfile
from threading import Lock, Thread
import time
from typing import Protocol

from ..gateway_guard import GatewayBinding
from ...core.api import vault_lock
from ...gateway.api import vault_key


class _WorkServer(Protocol):
    vault_binding: str
    work_control: str | None
    stop_proof: str

    @property
    def server_port(self) -> int: ...
    def shutdown(self) -> None: ...


def watch_parent(httpd: _WorkServer) -> None:
    if os.environ.get("SECOND_BRAIN_PARENT_STDIN") == "1":
        def wait_for_eof() -> None:
            try:
                while os.read(0, 4096):
                    pass
            except OSError:
                pass
            httpd.shutdown()

        Thread(target=wait_for_eof, daemon=True).start()


@contextmanager
def enable(httpd: _WorkServer) -> Iterator[None]:
    instance = secrets.token_hex(16)
    key = secrets.token_bytes(32)
    run = Path.home() / ".second-brain" / "run"
    path = run / (instance + ".key")
    endpoint = run / f"{httpd.vault_binding}.{instance}.{httpd.server_port}.endpoint"
    try:
        run.parent.mkdir(mode=0o700, exist_ok=True)
        run.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as error:
        # A read-only user profile can still use the normal foreground CLI.
        print(f"Остановка из Obsidian недоступна: {error}", file=sys.stderr, flush=True)
        yield
        return
    try:
        with os.fdopen(fd, "w", encoding="ascii") as output:
            output.write(key.hex())
        message = f"stop:{instance}:{httpd.server_port}:{httpd.vault_binding}".encode("ascii")
        httpd.work_control = instance
        httpd.stop_proof = hmac.digest(key, message, "sha256").hex()
        # Keep the port discoverable for clients opening a vault already served by the CLI or Obsidian.
        try:
            endpoint.touch(mode=0o600, exist_ok=False)
        except OSError:
            yield
        else:
            try:
                yield
            finally:
                endpoint.unlink(missing_ok=True)
    finally:
        path.unlink(missing_ok=True)


PROBE = "/api/mcp/dashboard"
_RECORD = struct.Struct("!HI32s")  # port, owner PID, per-launch proof key


def dashboard_path(root: Path, binding: GatewayBinding | None) -> Path:
    """Different chats can share a daily profile, never a different trust boundary."""
    scope = vault_key(root)
    if binding is None:
        folder = Path.home() / ".second-brain" / "run" / "mcp"
    else:
        if binding.restricted:
            raise ValueError("stale_profile")
        folder = binding.home.resolve(strict=True) / "web"
        scope = hashlib.sha256(os.fsencode(folder) + f":{binding.revision}:{scope}".encode()).hexdigest()
    return folder / (scope + ".web")


def _private(folder: Path) -> None:
    meta = folder.lstat()
    if not stat.S_ISDIR(meta.st_mode) or (
        os.name == "posix" and (meta.st_uid != os.getuid() or meta.st_mode & 0o077)
    ):
        raise PermissionError("unsafe_dashboard_directory")


@contextmanager
def launch_lock(path: Path, *, create: bool = True) -> Iterator[None]:
    # Separate from both vault writes and gateway.sqlite3. An HTTP probe must
    # be able to check its own session while another chat is opening the UI.
    if create:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _private(path.parent)
    with vault_lock(path.parent, write=True):
        yield


@dataclass(frozen=True)
class Endpoint:
    path: Path
    port: int
    pid: int = field(default_factory=os.getpid)
    key: bytes = field(default_factory=lambda: secrets.token_bytes(32), repr=False)

    def proof(self, nonce: str) -> bytes:
        # The private key, profile, vault identity and session never go over HTTP.
        message = f"{self.path.stem}:{self.port}:{nonce}".encode("ascii")
        return hmac.digest(self.key, message, "sha256").hex().encode("ascii")

    def publish(self) -> None:
        # Diagnostics may read without the launch lock. Publish only complete records.
        stream = tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False)
        try:
            with stream:
                stream.write(_RECORD.pack(self.port, self.pid, self.key))
            os.replace(stream.name, self.path)
        finally:
            Path(stream.name).unlink(missing_ok=True)

    def discard(self) -> None:
        # A late shutdown must not remove a replacement's registration.
        if _read(self.path) == self:
            self.path.unlink(missing_ok=True)

    def live(self) -> bool:
        # A dead owner may have left its port to a service that never speaks HTTP.
        # Never signal a process on Windows, where signal 0 can terminate it.
        if os.name == "posix":
            try:
                os.kill(self.pid, 0)
            except (ProcessLookupError, PermissionError, OverflowError):
                return False
        nonce = secrets.token_hex(16)
        connection = HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            connection.request("GET", PROBE + "?nonce=" + nonce)
            with connection.getresponse() as response:
                return (response.status == 200 and response.getheader("Content-Length") == "64"
                        and hmac.compare_digest(response.read(65), self.proof(nonce)))
        except TimeoutError:
            # Leave a slow live owner in charge. A retry must not start a duplicate.
            if os.name == "posix":
                raise
            return False
        except (ConnectionError, HTTPException):
            return False
        finally:
            connection.close()


def _read(path: Path) -> Endpoint | None:
    try:
        meta = path.lstat()
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size != _RECORD.size:
            return None
        with path.open("rb") as stream:
            data = stream.read(_RECORD.size + 1)
    except FileNotFoundError:
        return None
    if len(data) != _RECORD.size:
        return None
    port, pid, key = _RECORD.unpack(data)
    return Endpoint(path, port, pid, key) if port and pid else None


def find_dashboard(path: Path) -> int | None:
    endpoint = _read(path)
    return endpoint.port if endpoint and endpoint.live() else None


def running_port(root: Path, binding: GatewayBinding | None) -> int | None:
    """Best-effort diagnostics never create a registry, start a server or remove stale state."""
    with suppress(OSError, ValueError):
        if binding is not None and not binding.current():
            return None
        path = dashboard_path(root, binding)
        _private(path.parent)
        return find_dashboard(path)
    return None


def owner_url(port: int, key: bytes, selection: str = "", fragment: str = "") -> str:
    """One-use URL for the local browser only. Never return this in an MCP response."""
    token = f"{int(time.time())}.{secrets.token_hex(16)}"
    signature = hmac.digest(key, f"owner:{port}:{token}".encode(), "sha256").hex()
    return f"http://127.0.0.1:{port}/owner/{token}.{signature}{selection}{fragment}"


def browser_launch(root: Path, binding: GatewayBinding | None, port: int, selection: str, fragment: str) -> str:
    path = dashboard_path(root, binding)
    with launch_lock(path, create=False):
        endpoint = _read(path)
        if not endpoint or endpoint.port != port or not endpoint.live():
            raise ValueError("dashboard_unavailable")
        return owner_url(port, endpoint.key, selection, fragment)


class OwnerSession:
    """The launching process hands a browser permission independently of MCP tools."""
    def __init__(self, port: int) -> None:
        self.port = port
        self.key = secrets.token_bytes(32)
        self.cookie = f"brain-owner-{port}={secrets.token_hex(32)}"
        self.used: dict[str, int] = {}
        self.lock = Lock()

    def authorized(self, value: str) -> bool:
        return any(hmac.compare_digest(self.cookie, pair.strip()) for pair in value.split(";") if pair.isascii())

    def redeem(self, value: str, dashboard: Endpoint | None) -> bool:
        if len(value) > 120 or not value.isascii():
            return False
        token, _, signature = value.rpartition(".")
        stamp, _, nonce = token.partition(".")
        now = int(time.time())
        if not stamp.isdecimal() or len(nonce) != 32 or not 0 <= now - int(stamp) < 600:
            return False
        key = dashboard.key if dashboard else self.key
        expected = hmac.digest(key, f"owner:{self.port}:{token}".encode(), "sha256").hex()
        if not hmac.compare_digest(signature, expected):
            return False
        with self.lock:
            self.used = {k: v for k, v in self.used.items() if v > now}
            if token in self.used or len(self.used) >= 512:
                return False
            self.used[token] = int(stamp) + 600
            return True
