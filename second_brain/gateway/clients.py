"""Offline inspection hints, restricted to standard project files. Never launch client commands."""

from __future__ import annotations

import importlib
import json
import shutil
from pathlib import Path
from typing import Any

from .store import binding_current, profile, transaction, vault_key

_PROJECT = {
    "Codex": ".codex/config.toml",
    "Claude Code": ".mcp.json",
    "Antigravity": ".agents/mcp_config.json",
}


def _entry(name: str, data: dict[str, Any], revision: str, legacy: bool) -> str:
    if data.get("disabled") is True or data.get("enabled") is False:
        return ""
    args = data.get("args", [])
    command = data.get("command", "")
    if type(args) is not list or type(command) is not str or any(type(arg) is not str for arg in args):
        return "unchecked"
    binary = Path(command).name.removesuffix(".exe")
    launcher = (binary == "uv" and (args[:1] == ["run"] or args[:2] == ["tool", "run"]))
    if (name == "second-brain" or binary == "second-brain-mcp" or "second_brain.mcp_server" in args
            or (launcher and ("second-brain-mcp" in args or ("second-brain" in args and "mcp" in args)))
            or ((binary == "second-brain" or "second_brain" in args) and "mcp" in args)):
        return "direct"
    if (name == "second-brain-gateway" or binary == "second-brain-gateway" or "second_brain_gateway" in args
            or (launcher and "second-brain-gateway" in args)):
        if any(arg == "--vault" or arg.startswith("--vault=") for arg in args):
            return "legacy"
        versions = [value for flag, value in zip(args, args[1:]) if flag == "--revision"]
        versions.extend(arg.partition("=")[2] for arg in args if arg.startswith("--revision="))
        if not revision or len(versions) != 1 or args[-1:] == ["--revision"]:
            return "unchecked"
        if versions != [revision]:
            return "stale"
        return "legacy" if legacy else "gateway"
    return ""


def _project_status(path: Path, revision: str, legacy: bool) -> str:
    try:
        if path.parent.is_symlink() or path.is_symlink():
            return "unchecked"
        if not path.exists():
            return "absent"
        if not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size > 1024 * 1024:
            return "unchecked"
        raw = path.read_text(encoding="utf-8")
        if path.suffix == ".toml":
            config = importlib.import_module("tomllib").loads(raw)
            entries = config.get("mcp_servers", {})
        else:
            entries = json.loads(raw).get("mcpServers", {})
        states = [_entry(name, item, revision, legacy) for name, item in entries.items()]
    except (ImportError, ValueError, TypeError, RecursionError, AttributeError, OSError):
        return "unchecked"
    if "direct" in states:
        return "direct"
    if "legacy" in states:
        return "legacy"
    if "stale" in states:
        return "stale"
    if "unchecked" in states or states.count("gateway") > 1:
        return "unchecked"
    return "gateway" if "gateway" in states else "absent"


def project_checks(home: Path, root: Path) -> dict[str, Any]:
    """Report only a fixed set of labels. Client trust, plugins and personal overrides remain unknown."""
    revision = ""
    legacy = False
    try:
        with transaction(home, read_only=True) as db:
            vault, _, manifest = profile(db)
            if vault == vault_key(root) and binding_current(db, vault):
                revision = manifest["revision"]
                legacy = "local" in manifest
    except (FileNotFoundError, ValueError):
        pass
    return {
        "onPath": shutil.which("second-brain-gateway") is not None,
        "project": {client: _project_status(root / relative, revision, legacy) for client, relative in _PROJECT.items()},
    }
