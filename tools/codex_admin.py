"""Find or start the loopback Second Brain workspace for one selected vault."""

from contextlib import contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import stat
import subprocess
import sys
import tempfile
from threading import Thread
import time


def port_number(raw):
    try:
        port = int(str(raw))
    except (TypeError, ValueError):
        return None
    return port if 1 <= port <= 65535 else None


def serves_vault(port, root):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        connection.request("GET", "/api/planning-vault")
        response = connection.getresponse()
        if response.status != 200:
            return False
        data = json.loads(response.read(16385))
        if not isinstance(data, dict) or not isinstance(data.get("root"), str):
            return False
        reported = data["root"]
        return (Path(reported) == root and data.get("workspaceEmbed") is True
                and data.get("binding") == hashlib.sha256(reported.encode()).hexdigest())
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return False
    finally:
        connection.close()


def registered_ports(run, binding):
    for endpoint in run.glob(binding + ".*.endpoint"):
        parts = endpoint.name.split(".")
        if len(parts) == 4 and re.fullmatch(r"[a-f0-9]{32}", parts[1]):
            yield parts[2]


def obsidian_port(root):
    path = root / ".obsidian/plugins/obsidian-gantt/data.json"
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        with path.open("rb") as stream:
            settings = json.loads(stream.read(65536))
        if isinstance(settings, dict):
            return settings.get("port")
    except (ValueError, OSError):
        pass
    return None


def command_lines(args):
    try:
        result = subprocess.run(args, capture_output=True, timeout=4, check=True)
    except (OSError, subprocess.SubprocessError):
        return []
    return result.stdout.splitlines()


def powershell(script):
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
            "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); " + script]


def process_ports(pid):
    """Read only sockets owned by a matching work process. The caller checks their HTTP identity."""
    if os.name == "nt":
        script = f"Get-NetTCPConnection -State Listen -LocalAddress 127.0.0.1 -OwningProcess {pid} " \
                 "| Select-Object -ExpandProperty LocalPort"
        for line in command_lines(powershell(script)):
            if line.strip().isdigit():
                yield line.strip().decode("ascii")
        return
    if sys.platform.startswith("linux"):
        directory = Path("/proc") / str(pid)
        try:
            inodes = set()
            for fd in (directory / "fd").iterdir():
                try:
                    inode = re.fullmatch(r"socket:\[(\d+)\]", os.readlink(fd))
                except FileNotFoundError:
                    continue
                if inode:
                    inodes.add(inode[1])
            for line in (directory / "net/tcp").read_text().splitlines()[1:]:
                row = line.split()
                if len(row) > 9 and row[9] in inodes and row[3] == "0A" and row[1].startswith("0100007F:"):
                    yield str(int(row[1].split(":")[1], 16))
            return
        except OSError:
            pass
    for line in command_lines(["lsof", "-nP", "-a", "-p", str(pid), "-i4TCP", "-sTCP:LISTEN", "-Fn"]):
        match = re.fullmatch(rb"n127\.0\.0\.1:(\d+)", line)
        if match:
            yield match[1].decode("ascii")


def legacy_cli_ports(root):
    if os.name == "nt":
        script = (
            "$session = (Get-Process -Id $PID).SessionId; "
            "$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
            "Get-CimInstance Win32_Process -Filter \"SessionId = $session AND "
            "(Name LIKE 'python%.exe' OR Name = 'py.exe')\" | ForEach-Object { "
            "if ((Invoke-CimMethod -InputObject $_ -MethodName GetOwnerSid).Sid -eq $sid) { "
            "'{0} {1}' -f $_.ProcessId, $_.CommandLine } }"
        )
        args = powershell(script)
    else:
        args = ["ps", "-U", str(os.getuid()), "-ww", "-o", "pid=,command="]
    for line in command_lines(args):
        columns = line.strip().split(None, 1)
        if len(columns) != 2 or not columns[0].isdigit():
            continue
        match = re.search(rb"(?:^|\s)-m\s+second_brain\s+--vault(?:=|\s+)(.+?)\s+work\s+--port(?:=|\s+)(\d+)\b", columns[1])
        if not match:
            continue
        source = Path(os.fsdecode(match[1]).strip('"'))
        if source.is_absolute() and source.resolve() != root:
            continue
        if int(match[2]):
            yield match[2].decode("ascii")
            continue
        pid = int(columns[0])
        if os.name == "posix":
            comm = command_lines(["ps", "-p", str(pid), "-o", "comm="])
            if not comm or not re.fullmatch(r"python(?:\d+(?:\.\d+)*)?[tm]?", Path(os.fsdecode(comm[0]).strip()).name, re.I):
                continue
        if not source.is_absolute() and os.name == "posix":
            if sys.platform.startswith("linux"):
                try:
                    cwd = Path(os.readlink(f"/proc/{pid}/cwd"))
                except OSError:
                    continue
            else:
                paths = command_lines(["lsof", "-nP", "-a", "-p", str(pid), "-d", "cwd", "-Fn"])
                cwd = next((Path(os.fsdecode(item[1:])) for item in paths if item.startswith(b"n")), None)
            if cwd is None or (cwd / source).resolve() != root:
                continue
        yield from process_ports(pid)


@contextmanager
def startup_lock(run, binding):
    run.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = run / (binding + ".open")
    if path.is_symlink():
        raise ValueError(f"Вместо файла состояния найдена ссылка: {path}")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "r+b") as state:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f"Необычный файл состояния админки: {path}")
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield state  # Closing this handle releases the lock, including after an interrupted startup.


def start_server(root):
    args = [sys.executable, "-E", "-s", "-B", "-u", "-m", "second_brain", "--vault", str(root),
            "work", "--port", "0"]
    env = os.environ.copy()
    env.pop("SECOND_BRAIN_PARENT_STDIN", None)
    options = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
               if os.name == "nt" else {"start_new_session": True})
    # The CLI flushes its ready URL once. stderr remains usable after the helper exits.
    with tempfile.TemporaryFile() as errors:
        child = subprocess.Popen(args, cwd=root / ".runtime", env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=errors, close_fds=True, **options)
        try:
            ready = Queue(maxsize=1)
            deadline = time.monotonic() + 15
            Thread(target=lambda: ready.put(child.stdout.readline(256)), daemon=True).start()
            try:
                line = ready.get(timeout=15)
            except Empty:
                raise ValueError("Админка не подтвердила запуск за 15 секунд.") from None
            match = re.fullmatch(rb"http://127\.0\.0\.1:(\d+)/", line.strip())
            port = port_number(match[1].decode("ascii")) if match else None
            if port:
                while child.poll() is None and time.monotonic() < deadline:
                    if serves_vault(port, root):
                        return port
                    time.sleep(0.1)
            if not line:
                try:
                    child.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
            if child.poll() is not None:
                errors.seek(0)
                reason = errors.read(4096).decode("utf-8", "replace").strip()
                raise ValueError("Не удалось запустить админку. " + reason)
            raise ValueError("Админка не подтвердила адрес выбранного хранилища.")
        except BaseException:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            raise
        finally:
            child.stdout.close()



def open_admin(root):
    binding = hashlib.sha256(str(root).encode()).hexdigest()
    run = Path.home() / ".second-brain/run"
    with startup_lock(run, binding) as state:
        tried = set()

        def live(candidates):
            for raw in candidates:
                port = port_number(raw)
                if port and port not in tried:
                    tried.add(port)
                    if serves_vault(port, root):
                        return port
            return None

        cached = state.read(8).decode("ascii", "ignore").strip()
        port = live([cached, *registered_ports(run, binding), obsidian_port(root), 8766]) or live(legacy_cli_ports(root))
        started = port is None
        if started:
            port = start_server(root)
        if cached != str(port):
            state.seek(0)
            state.write(str(port).encode("ascii"))
            state.truncate()
            state.flush()
        return {"port": port, "url": f"http://127.0.0.1:{port}/", "started": started}
