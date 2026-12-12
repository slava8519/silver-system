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
from typing import Any

import second_brain
import second_brain_gateway

from .effects import CONTRACT, reviewed_catalog
from .policy import digest

Json = dict[str, Any]


def _files(folder: Path) -> list[Path]:
    return sorted(f for f in folder.rglob("*") if f.suffix in {".py", ".js", ".css", ".html", ".json"})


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
        peer = subprocess.run([core_python, "-I", "-B", "-c", script], capture_output=True, check=True,
                              timeout=10, env={k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ})
        folder, version, commands = json.loads(peer.stdout)
        matched = (_tree(Path(folder)) == current["core"] and current["coreVersion"] == version
                   and all(os.access(Path(commands) / (name + suffix), os.X_OK)
                           for name in ("second-brain", "second-brain-mcp")))
        result.update(ok=result["ok"] and matched, peer="match" if matched else "mismatch")
    return result


class Installation:
    """Pin loaded modules and the sealed snapshot. Check for replacement while idle too."""

    def __init__(self, build: Json, snapshot: Path) -> None:
        if builds() != build:
            raise ValueError("build_mismatch")
        self.paths = [snapshot, Path(sys.executable), Path(second_brain.__file__), Path(second_brain_gateway.__file__)]
        self.build = build
        self.signature = self.stamps()

    def stamps(self) -> list[tuple[int, int, int]]:
        return [(s.st_ino, s.st_size, s.st_mtime_ns) for s in (path.stat() for path in self.paths)]

    def check(self, *, full: bool) -> None:
        if self.signature != self.stamps() or (full and builds() != self.build):
            raise ValueError("build_mismatch")
