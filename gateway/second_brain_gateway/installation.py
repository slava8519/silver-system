"""Identify the code that implements a trusted local profile, independently of release numbers."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import sysconfig
from importlib import metadata
from pathlib import Path
from time import monotonic
from typing import Any

import second_brain
import second_brain_gateway

from .effects import CONTRACT, reviewed_catalog
from .policy import digest

Json = dict[str, Any]
FULL_CHECK_INTERVAL = 30.0
_SUFFIXES = {".py", ".js", ".css", ".html", ".json"}


def _files(folder: Path) -> list[Path]:
    return sorted(f for f in folder.rglob("*") if f.suffix in _SUFFIXES)


def _tree(folder: Path) -> str:
    return digest([(str(f.relative_to(folder)), hashlib.sha256(f.read_bytes()).hexdigest()) for f in _files(folder)])


def builds() -> Json:
    """Hash actual contents, not wheel metadata supplied by another environment."""
    return {
        "core": _tree(Path(second_brain.__file__).parent),
        "gateway": _tree(Path(second_brain_gateway.__file__).parent),
        "coreVersion": metadata.version("second-brain"),
        "gatewayVersion": metadata.version("second-brain-gateway"),
        "sdk": metadata.version("mcp"),
        "contract": CONTRACT,
    }


def _core_checkout() -> Path | None:
    package = Path(second_brain.__file__).resolve().parent.parent
    purelib = Path(sysconfig.get_path("purelib")).resolve()
    platlib = Path(sysconfig.get_path("platlib")).resolve()
    return None if package in (purelib, platlib) else package


def doctor(core_python: Path | None = None) -> Json:
    reviewed_catalog()
    scripts = Path(sysconfig.get_path("scripts"))
    suffix = ".exe" if os.name == "nt" else ""
    tools = {name: os.access(scripts / (name + suffix), os.X_OK)
             for name in ("second-brain", "second-brain-mcp", "second-brain-gateway")}
    current = builds()
    result: Json = {"ok": all(tools.values()), "python": sys.version.split()[0], "commands": tools,
                    "build": current, "peer": "unchecked"}
    if core_python is not None:
        if not core_python.is_absolute():
            raise ValueError("invalid_file")
        # Only the operator can supply this command. No executable comes from a lock or vault.
        script = ("import json, second_brain, sysconfig; from pathlib import Path; "
                  "from importlib.metadata import version; "
                  "print(json.dumps([str(Path(second_brain.__file__).parent),version('second-brain'),"
                  "sysconfig.get_path('scripts')]))")
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ}
        checkout = _core_checkout()
        if checkout is not None and core_python.resolve() == Path(sys.executable).resolve():
            peer_args: list[str | Path] = [core_python, "-s", "-B", "-c", script]
            env["PYTHONPATH"] = str(checkout)
            env["PYTHONSAFEPATH"] = "1"
        else:
            peer_args = [core_python, "-I", "-B", "-c", script]
        peer = subprocess.run(peer_args, capture_output=True, check=True, timeout=10, env=env)
        folder, version, commands = json.loads(peer.stdout)
        matched = (_tree(Path(folder)) == current["core"] and current["coreVersion"] == version
                   and all(os.access(Path(commands) / (name + suffix), os.X_OK)
                           for name in ("second-brain", "second-brain-mcp")))
        result.update(ok=result["ok"] and matched, peer="match" if matched else "mismatch")
    return result


class Installation:
    """Pin loaded modules and the sealed snapshot. Check for replacement while idle too."""

    def __init__(self, build: Json, snapshot: Path) -> None:
        self.paths = [snapshot, Path(sys.executable), Path(second_brain.__file__), Path(second_brain_gateway.__file__)]
        self.build = build
        self.signature = self.stamps()
        self.tracked = self._paths()
        self.previous = self.stamps(self.tracked)
        self.check(full=True)
        self.next_full = monotonic() + FULL_CHECK_INTERVAL

    def _paths(self) -> list[Path]:
        tracked = []
        for module in self.paths[2:]:
            folder = module.parent
            tracked.append(folder)
            tracked.extend(path for path in folder.rglob("*")
                           if path.suffix in _SUFFIXES
                           or (path.name != "__pycache__" and path.is_dir()))
        return tracked

    def stamps(self, paths: list[Path] | None = None) -> list[tuple[int, int, int, int]]:
        return [(s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
                for s in (path.stat() for path in (self.paths if paths is None else paths))]

    def audit(self) -> None:
        """Check package files off the event loop, separately from grant revocation."""
        if monotonic() < self.next_full and self.stamps(self.tracked) == self.previous:
            return
        paths = self._paths()
        stamps = self.stamps(paths)
        self.check(full=True)
        self.tracked, self.previous = paths, stamps
        self.next_full = monotonic() + FULL_CHECK_INTERVAL

    def check(self, *, full: bool) -> None:
        if self.signature != self.stamps() or (full and builds() != self.build):
            raise ValueError("build_mismatch")
