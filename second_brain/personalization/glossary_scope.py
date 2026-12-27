"""Targeted Directions/ and Projects/ header-only scope resolution for Glossary v2."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping

from ..core import storage
from .glossary_model import scope_fingerprint

ScopeResolver = Callable[[Mapping[str, Any]], Mapping[str, Any]]


def _need(ok: bool) -> None:
    if not ok:
        raise ValueError("invalid_scope")


def _nonempty_str(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() and value.splitlines() == [value] else None


def _scan_scopes(root: Path) -> tuple[dict[str, str], dict[str, tuple[str, str | None]], set[str]]:
    dirs: dict[str, str] = {}
    projs: dict[str, tuple[str, str | None]] = {}
    ambiguous: set[str] = set()
    seen: set[str] = set()
    try:
        ver = storage.previous_versions(root)
        paths = list(storage.versioned_paths(root, ("Directions", "Projects"), ver))
    except (OSError, ValueError) as exc:
        raise ValueError("invalid_scope") from exc
    for path in paths:
        if path.is_symlink():
            continue
        try:
            raw = storage.read_version(path, ver) if path in ver else storage.read_header(path)
            rec, header = storage.parse_record(path, raw, kinds=("direction", "project"))
        except (ValueError, OSError, storage.UnmanagedMarkdown, storage.UnsupportedSchema):
            continue
        if (rid := _nonempty_str(rec.get("id"))) is None:
            continue
        if rid in seen:
            ambiguous.add(rid)
            dirs.pop(rid, None)
            projs.pop(rid, None)
            continue
        seen.add(rid)
        if rec["type"] == "direction":
            dirs[rid] = str(rec["title"])
            continue
        parent_dir: str | None = None
        if "direction" in rec.get("field_lines", {}):
            try:
                storage.editable_scalar(rec, header, "direction")
            except ValueError:
                ambiguous.add(rid)
                continue
            if (parent_dir := _nonempty_str(rec.get("direction"))) is None:
                ambiguous.add(rid)
                continue
        projs[rid] = (str(rec["title"]), parent_dir)
    return dirs, projs, ambiguous


def list_vault_scopes(vault_root: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return sorted direction and project metadata from Directions/ and Projects/ headers only."""
    dirs, projs, _ = _scan_scopes(Path(vault_root).expanduser().resolve())
    directions: list[dict[str, Any]] = [{"id": rid, "title": title} for rid, title in dirs.items()]
    projects: list[dict[str, Any]] = [
        {"id": rid, "title": title, "directionId": parent_dir} for rid, (title, parent_dir) in projs.items()
    ]
    directions.sort(key=lambda d: (str(d["title"]).casefold(), str(d["id"])))
    projects.sort(key=lambda p: (str(p["title"]).casefold(), str(p["id"])))
    return directions, projects


def make_vault_scope_resolver(vault_root: Path) -> ScopeResolver:
    """Create a lazy, cached scope resolver backed by Directions/ and Projects/ headers only."""
    root = Path(vault_root).expanduser().resolve()
    cached: tuple[dict[str, str], dict[str, tuple[str, str | None]], set[str]] | None = None

    def _ensure() -> tuple[dict[str, str], dict[str, tuple[str, str | None]], set[str]]:
        nonlocal cached
        if cached is None:
            cached = _scan_scopes(root)
        return cached

    def _resolve(req: Mapping[str, Any]) -> Mapping[str, Any]:
        mode = req.get("mode", "scope")
        if mode == "context":
            dir_id, proj_id = req.get("directionId"), req.get("projectId")
            if dir_id is None and proj_id is None:
                return {"directionId": None, "projectId": None}
            dirs, projs, ambiguous = _ensure()
            if proj_id is not None:
                _need(isinstance(proj_id, str) and proj_id in projs and proj_id not in ambiguous)
                _, parent_dir = projs[proj_id]
                _need(parent_dir is None or (parent_dir in dirs and parent_dir not in ambiguous))
                _need(dir_id is None or dir_id == parent_dir)
                return {"directionId": parent_dir, "projectId": proj_id}
            _need(isinstance(dir_id, str) and dir_id in dirs and dir_id not in ambiguous)
            return {"directionId": dir_id, "projectId": None}
        _need(mode == "scope")
        scope, scope_id, req_dir = req.get("scope", "vault"), req.get("scopeId"), req.get("directionId")
        if scope == "vault":
            _need(scope_id is None and req_dir is None)
            return {"scope": "vault", "scopeId": None, "directionId": None, "scopeFingerprint": scope_fingerprint("vault", None)}
        dirs, projs, ambiguous = _ensure()
        if scope == "direction" and isinstance(scope_id, str) and scope_id in dirs and scope_id not in ambiguous:
            _need(req_dir is None or req_dir == scope_id)
            return {"scope": "direction", "scopeId": scope_id, "directionId": scope_id, "title": dirs[scope_id], "scopeFingerprint": scope_fingerprint("direction", scope_id)}
        if scope == "project" and isinstance(scope_id, str) and scope_id in projs and scope_id not in ambiguous:
            title, parent_dir = projs[scope_id]
            _need(parent_dir is None or (parent_dir in dirs and parent_dir not in ambiguous))
            _need(req_dir is None or req_dir == parent_dir)
            return {"scope": "project", "scopeId": scope_id, "directionId": parent_dir, "title": title, "scopeFingerprint": scope_fingerprint("project", scope_id)}
        raise ValueError("invalid_scope")

    return _resolve
