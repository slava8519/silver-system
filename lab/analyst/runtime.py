"""Local, project-scoped Compose lifecycle. No application or production credentials."""
from __future__ import annotations

import base64
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterator
from urllib.request import build_opener, ProxyHandler, Request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BASE = ROOT / "local" / "analyst-lab"
PORTS = ("grafana", "gitea", "prometheus", "loki", "orders", "pricing", "load")
INFRA = ("gitea", "grafana", "loki", "alloy", "prometheus")
HTTP = build_opener(ProxyHandler({}))


def utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def write(path: Path, obj: Any) -> None:
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(f.name, path)


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def execute(command: list[str], *, cwd: Path = HERE, data: bytes | None = None,
            env: dict[str, str] | None = None, timeout: int = 300) -> str:
    result = subprocess.run(command, cwd=cwd, env=env, input=data, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=timeout)
    if result.returncode:
        # Never print environment variables, stdin or a full command carrying credentials.
        message = result.stderr.decode(errors="replace").strip()[-1500:]
        raise RuntimeError(f"{command[0]} ({result.returncode}): {message}")
    return result.stdout.decode().strip()


def request(url: str, data: Any = None, timeout: int = 5) -> bytes:
    req = Request(url, data=json.dumps(data).encode() if data is not None else None,
                  headers={"Content-Type": "application/json"})
    with HTTP.open(req, timeout=timeout) as response:
        return response.read()


def ready(url: str, timeout: int = 80) -> dict[str, Any]:
    until = time.monotonic() + timeout
    while True:
        try:
            return json.loads(request(url))
        except (OSError, ValueError):
            if time.monotonic() >= until:
                raise RuntimeError(f"Сервис недоступен: {url}") from None
            time.sleep(1)


def versions(delivery: bool = False) -> dict[str, str]:
    locks = ("versions.lock", "delivery.lock") if delivery else ("versions.lock",)
    return dict(line.split("=", 1) for name in locks for line in (HERE / name).read_text().splitlines()
                if line.strip() and not line.startswith("#"))


def free_ports() -> dict[str, int]:
    with ExitStack() as stack:
        ports = {}
        for service in PORTS:
            sock = stack.enter_context(socket.socket())
            sock.bind(("127.0.0.1", 0))
            ports[service] = sock.getsockname()[1]
        return ports


def run_dir(name: str) -> Path:
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", name):
        raise ValueError("ID runs: [a-z][a-z0-9-]{0,30}")
    path = BASE / name
    if path.resolve() != path:
        raise ValueError("Каталог запуска не может быть ссылкой.")
    return path


@contextmanager
def lock(name: str) -> Iterator[None]:
    run_dir(name)
    BASE.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (BASE / f".{name}.lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Уже выполняется другая операция над этим стендом.") from None
        yield


class Lab:
    def __init__(self, name: str, *, create: bool = False, delivery: bool = False) -> None:
        self.path = run_dir(name)
        self.state = self.path / "instance.json"
        if create and not self.path.exists():
            self.path.mkdir(mode=0o700, parents=True)
            write(self.state, dict(name=name, project=f"sba-{name}-{secrets.token_hex(4)}",
                                   ports=free_ports(), images=versions(delivery), delivery=delivery, created=utc()))
        if not self.state.is_file() or self.state.is_symlink():
            raise ValueError(f"Нет стенда {name}. Запустите up.")
        self.data = read(self.state)
        self.name = name
        self.project = self.data["project"]
        if self.data["name"] != name or not re.fullmatch(f"sba-{name}-[0-9a-f]{{8}}", self.project):
            raise ValueError("Не совпадают ID каталога и стенда.")
        self.compose = ["docker", "compose", "--project-name", self.project,
                        "--env-file", str(self.path / "runtime.env"), "-f", str(HERE / "compose.yaml")]
        self.delivery = self.data.get("delivery", False)
        if self.delivery:
            self.compose.extend(["-f", str(HERE / "delivery.compose.yaml")])

    def save(self) -> None:
        write(self.state, self.data)

    def vault_path(self) -> Path:
        vault = self.path / "vault"
        if vault.is_symlink() or vault.resolve() != vault or not vault.is_dir():
            raise ValueError("Expected this lab's local vault")
        if self.delivery:
            marker = vault / ".delivery-lab.json"
            if marker.is_symlink() or not marker.is_file() or read(marker) != {"project": self.project}:
                raise ValueError("Unrecognised delivery vault")
        return vault

    def url(self, service: str) -> str:
        return f"http://127.0.0.1:{self.data['ports'][service]}"

    def image(self, version: str) -> str:
        sha = self.data.get("refs", {}).get(version, "unbuilt")
        return f"{self.project}/shop:{sha}"

    def configure(self, version: str = "A", delay: int = 20, expose: bool = True,
                  *, peer: str = "A", rps: int = 5) -> None:
        params = dict(self.data["images"], LAB_DIR=str(self.path), RUN_ID=self.project,
                      DELAY_MS=str(delay), EXPOSE_REVISION=str(int(expose)), RPS=str(rps), PEER_IMAGE=self.image(peer),
                      ORDERS_IMAGE=self.image(version), PRICING_IMAGE=self.image("A"), LOAD_IMAGE=self.image("A"))
        params.update({s.upper() + "_PORT": str(p) for s, p in self.data["ports"].items()})
        # Process environment takes precedence over --env-file. Refuse accidental overrides.
        conflicts = [k for k in params if k in os.environ and os.environ[k] != params[k]]
        if conflicts:
            raise ValueError("Уберите переменные окружения: " + ", ".join(sorted(conflicts)))
        if any("'" in v or "\n" in v for v in params.values()):
            raise ValueError("Одинарная кавычка или перевод строки в пути стенда.")
        (self.path / "runtime.env").write_text("".join(f"{k}='{v}'\n" for k, v in params.items()))

    def dc(self, *args: str, data: bytes | None = None) -> str:
        return execute([*self.compose, *args], data=data, timeout=600)

    def pull(self) -> None:
        for image in self.data["images"].values():
            if "@sha256:" not in image:
                raise ValueError("Ожидался digest образа.")
            try:
                execute(["docker", "image", "inspect", "--format", "{{.Id}}", image])
            except RuntimeError:
                print("Pull", image.split("@")[0], file=sys.stderr, flush=True)
                execute(["docker", "pull", image], timeout=900)

    def provision(self) -> None:
        from bootstrap import bootstrap, prepare
        if self.data["images"] != versions(self.delivery):
            raise ValueError("versions.lock изменился. Для новой версии используйте новый ID стенда.")
        self.configure()
        prepare(self.path)
        self.pull()
        services = ("gitea", "grafana", "loki", "tempo", "prometheus") if self.delivery else INFRA
        self.dc("up", "-d", *services)
        bootstrap(self.path, self.compose, self.url("grafana"), self.url("gitea"), delivery=self.delivery)

    def git_environment(self) -> tuple[dict[str, str], dict[str, str]]:
        password = (self.path / "secrets/gitea-admin").read_text().strip()
        token = base64.b64encode(f"shop:{password}".encode()).decode()
        git = dict(PATH=os.environ.get("PATH", os.defpath), GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", GIT_CONFIG_COUNT="1",
                   GIT_CONFIG_KEY_0="core.hooksPath", GIT_CONFIG_VALUE_0=os.devnull)
        auth = dict(git, GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_1="http.extraHeader",
                    GIT_CONFIG_VALUE_1="Authorization: Basic " + token)
        return git, auth

    def seed(self) -> None:
        if __package__:
            from .project import CHECKOUT_BRANCH, create_project
        else:
            from project import CHECKOUT_BRANCH, create_project
        git, auth = self.git_environment()
        remote = self.url("gitea") + "/shop/orders.git"
        with tempfile.TemporaryDirectory(dir=self.path) as scratch:
            # Interrupting git init or a push must not poison subsequent up/seed.
            repo = Path(scratch) / "origin"
            refs = create_project(repo)
            # An existing four-commit shop may acquire the additional branch.
            # Any change to a previously recorded SHA still requires a new ID.
            existing = self.data.get("refs", refs)
            if existing != refs and existing != {key: refs[key] for key in ("A", "N", "B", "C")}:
                raise ValueError("Исходники учебного магазина изменились. Выберите новый --run.")
            self.data["refs"] = refs
            self.save()
            execute(["git", "push", remote, "main", CHECKOUT_BRANCH], cwd=repo, env=auth)
            clean = Path(scratch) / "clean"
            execute(["git", "clone", "--template=", "--branch", "main", remote, str(clean)], env=auth)
            for tag in ("A", "B", "N", "D", "X"):
                sha = refs[tag]
                execute(["git", "checkout", "--detach", sha], cwd=clean, env=git)
                execute([sys.executable, "-B", "-m", "unittest", "-v"], cwd=clean)
                if execute(["git", "status", "--porcelain"], cwd=clean, env=git):
                    raise ValueError("Изменения в копии сборки.")
                # The controller uses umask 077 for private state. Only the
                # synthetic code inside the build context must be readable by
                # the unprivileged user in the resulting image.
                for source in clean.glob("*.py"):
                    source.chmod(0o644)
                # Rebuilding an identical SHA can generate a different manifest
                # digest while Compose keeps the existing running container.
                try:
                    labels = json.loads(execute(["docker", "image", "inspect", "--format",
                                                 "{{json .Config.Labels}}", self.image(tag)]))
                except RuntimeError:
                    labels = {}
                if (labels.get("sb.analyst") == self.project and
                        labels.get("org.opencontainers.image.revision") == sha):
                    continue
                execute(["docker", "build", "--network=none", "--build-arg", "COMMIT_SHA=" + sha,
                         "--build-arg", "PYTHON_IMAGE=" + self.data["images"]["PYTHON_IMAGE"],
                         "--label", "sb.analyst=" + self.project, "--tag", self.image(tag), "."], cwd=clean)
        vault = self.path / "vault"
        if not vault.exists():
            execute([sys.executable, "examples/analyst_vault.py", str(vault)], cwd=ROOT)
        self.deploy("A")
        self.clear_peers()

    def clear_peers(self) -> None:
        # A previous process may have been interrupted between two rollouts.
        if self.dc("ps", "-aq", "orders-peer", "load-peer"):
            if __package__:
                from .peers import stop_peers
            else:
                from peers import stop_peers
            stop_peers(self)

    def release(self, event: dict[str, Any]) -> None:
        script = "import sys;open('/logs/release.jsonl','a').write(sys.stdin.read())"
        self.dc("exec", "-T", "pricing", "python", "-c", script,
                data=(json.dumps(dict(timestamp=utc(), environment="shop-lab", service="release",
                                      run_id=self.project, **event)) + "\n").encode())

    def deploy(self, tag: str, delay: int = 20, expose: bool = True, *, rps: int = 5) -> None:
        self.configure(tag, delay, expose, rps=rps)
        self.dc("up", "-d", "--no-deps", "pricing")
        ready(self.url("pricing") + "/ready")
        sha = self.data["refs"][tag]
        event = dict(component="orders", target="orders:8080", previous_sha=self.data.get("active"), commit_sha=sha,
                     pricing_delay_ms=delay, image_id=execute(
                         ["docker", "image", "inspect", "--format", "{{.Id}}", self.image(tag)]))
        if expose:
            self.release(dict(event, status="started"))
        try:
            old = self.dc("ps", "-q", "orders")
            changed = old and execute(["docker", "inspect", "--format", "{{.Image}}", old]) != event["image_id"]
            self.dc("up", "-d", "--no-deps", *(["--force-recreate"] if changed else []), "orders")
            report = ready(self.url("orders") + "/ready")
            current = execute(["docker", "inspect", "--format", "{{.Image}}", self.dc("ps", "-q", "orders")])
            if report["commit_sha"] != sha or current != event["image_id"]:
                raise RuntimeError("Не удалось подтвердить работающую версию.")
            self.dc("up", "-d", "--no-deps", "load")
            ready(self.url("load") + "/ready")
        except Exception:
            if expose:
                self.release(dict(event, status="failed"))
            raise
        if expose:
            self.release(dict(event, status="ready", instance=report["instance"]))
        self.data["active"] = sha
        self.data["instance"] = report["instance"]
        self.save()

    def down(self, purge: bool) -> None:
        if not (self.path / "runtime.env").exists():
            self.configure()
        clients = execute(["docker", "ps", "-q", "--filter", "label=sb.reader=" + self.project,
                           "--filter", "network=" + self.project + "_default"]).splitlines()
        if clients:
            execute(["docker", "stop", "-t", "2", *clients])
        self.dc("down", *(["--volumes"] if purge else []))
        if not purge:
            return
        for tag in ("A", "B", "N", "D", "X"):
            if tag not in self.data.get("refs", {}):
                continue
            image = self.image(tag)
            matches = execute(["docker", "image", "ls", "--filter", "label=sb.analyst=" + self.project,
                               "--filter", "reference=" + image, "-q"])
            if matches:
                execute(["docker", "image", "rm", image])
        shutil.rmtree(self.path)
