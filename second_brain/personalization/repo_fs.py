"""Shared no-symlink/no-hardlink filesystem walk, sealed control publish, and P5 scan helpers."""

from __future__ import annotations

import os
from pathlib import Path
import re
import stat
from typing import Any, Mapping
import unicodedata
import uuid

from ..core import storage
from .primitives import UUIDV4_LOWER_RE, digest_value, need, serialize_pretty_json

IGNORED_NAMES = frozenset({".DS_Store"})
VERSION_FILE_RE = re.compile(r"^[1-9][0-9]*\.md$")
_ORIG_PATH_ITERDIR = Path.iterdir


class ContextUnreadableError(ValueError):
    """Damaged directory/symlink/non-directory structure that also makes personalization unreadable."""


def record_unique_name(name: str, seen: set[str]) -> None:
    """Reject case/NFC-colliding sibling filenames inside a personalization directory."""
    folded = name if (name.isascii() and name.islower()) else unicodedata.normalize("NFC", name).casefold()
    if folded in seen:
        raise ValueError("damaged")
    seen.add(folded)


def read_bytes_fast(path: Path, versions: storage.PreviousVersions) -> bytes:
    """Read raw file bytes directly or from pending transaction versions."""
    if not versions:
        with open(path, "rb") as stream:
            return stream.read()
    return storage.read_version(path, versions)


def lstat_optional(path: Path) -> os.stat_result | None:
    """Return lstat result or None when path does not exist."""
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def safe_inside_vault(root: Path, relative: str) -> Path:
    """Resolve relative path inside vault rejecting any symlink component."""
    cur = root
    for part in Path(relative).parts:
        cur = cur / part
        info = lstat_optional(cur)
        if info is not None and stat.S_ISLNK(info.st_mode):
            raise ContextUnreadableError("damaged")
    return storage.inside_vault(root, relative)


def check_safe_dir_entry(entry: Path) -> bool:
    """Return True if entry is a safe directory, False if regular nlink==1 file; raise on links/specials."""
    info = entry.lstat()
    if stat.S_ISLNK(info.st_mode):
        raise ContextUnreadableError("damaged")
    if stat.S_ISDIR(info.st_mode):
        return True
    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
        return False
    if stat.S_ISREG(info.st_mode):
        raise ValueError("damaged")
    raise ContextUnreadableError("damaged")


def check_scandir_file(entry: os.DirEntry[str]) -> None:
    """Verify a scandir entry is a regular non-symlink, non-hardlinked file."""
    if entry.is_symlink():
        raise ContextUnreadableError("damaged")
    if not entry.is_file(follow_symlinks=False):
        raise ValueError("damaged") if entry.is_dir(follow_symlinks=False) else ContextUnreadableError("damaged")
    if entry.stat(follow_symlinks=False).st_nlink != 1:
        raise ValueError("damaged")


def validate_flat_name(
    name: str,
    expected_suffix: str,
    suf_len: int,
    require_uuid_stem: bool,
    allow_control: bool,
    seen_folded: set[str],
) -> bool:
    """Validate one filename in a flat personalization directory; return False for ignored files."""
    record_unique_name(name, seen_folded)
    if name in IGNORED_NAMES:
        return False
    if name.startswith(".") or not name.endswith(expected_suffix):
        raise ValueError("damaged")
    if (
        not (allow_control and name == "control.json")
        and require_uuid_stem
        and UUIDV4_LOWER_RE.fullmatch(name[:-suf_len]) is None
    ):
        raise ValueError("damaged")
    return True


def walk_flat_dir(
    folder: Path,
    versions: storage.PreviousVersions,
    *,
    expected_suffix: str,
    require_uuid_stem: bool = True,
    allow_control: bool = False,
) -> list[Path]:
    """List validated regular non-hardlinked files in a flat personalization directory."""
    disk_files: list[Path] = []
    if lstat_optional(folder) is not None:
        if not check_safe_dir_entry(folder):
            raise ContextUnreadableError("damaged")
        seen_folded: set[str] = set()
        suf_len = len(expected_suffix)
        if Path.iterdir is _ORIG_PATH_ITERDIR:
            with os.scandir(folder) as stream:
                for entry in stream:
                    check_scandir_file(entry)
                    if validate_flat_name(
                        entry.name, expected_suffix, suf_len, require_uuid_stem, allow_control, seen_folded,
                    ):
                        disk_files.append(folder / entry.name)
        else:
            for p in folder.iterdir():
                if check_safe_dir_entry(p):
                    raise ValueError("damaged")
                if validate_flat_name(
                    p.name, expected_suffix, suf_len, require_uuid_stem, allow_control, seen_folded,
                ):
                    disk_files.append(p)
    return disk_files if not versions else list(storage.visible_paths(disk_files, versions, (folder,)))


def walk_versions_metadata(versions_root: Path, versions: storage.PreviousVersions) -> set[Path]:
    """List validated snapshot version paths under Settings/Workflows/Context/Versions."""
    found_files: list[Path] = []
    if lstat_optional(versions_root) is not None:
        if not check_safe_dir_entry(versions_root):
            raise ContextUnreadableError("damaged")
        seen_dirs: set[str] = set()
        with os.scandir(versions_root) as top_stream:
            for entry in top_stream:
                if entry.is_symlink():
                    raise ContextUnreadableError("damaged")
                if not entry.is_dir(follow_symlinks=False):
                    if entry.name in IGNORED_NAMES and entry.is_file(follow_symlinks=False):
                        if entry.stat(follow_symlinks=False).st_nlink != 1:
                            raise ValueError("damaged")
                        continue
                    raise ValueError("damaged") if entry.is_file(follow_symlinks=False) else ContextUnreadableError("damaged")
                if UUIDV4_LOWER_RE.fullmatch(entry.name) is None or entry.name in seen_dirs:
                    raise ValueError("damaged")
                seen_dirs.add(entry.name)
                seen_files: set[str] = set()
                entry_dir = versions_root / entry.name
                with os.scandir(entry.path) as ver_stream:
                    for ver_entry in ver_stream:
                        check_scandir_file(ver_entry)
                        if ver_entry.name in IGNORED_NAMES:
                            continue
                        if VERSION_FILE_RE.fullmatch(ver_entry.name) is None or ver_entry.name in seen_files:
                            raise ValueError("damaged")
                        seen_files.add(ver_entry.name)
                        found_files.append(entry_dir / ver_entry.name)
    if not versions:
        return set(found_files)
    visible: set[Path] = set()
    for vp in storage.visible_paths(found_files, versions, (versions_root,)):
        if (
            vp.parent.parent != versions_root
            or UUIDV4_LOWER_RE.fullmatch(vp.parent.name) is None
            or VERSION_FILE_RE.fullmatch(vp.name) is None
        ):
            raise ValueError("damaged")
        visible.add(vp)
    return visible


def prepare_sealed_publish(
    root: Path,
    control: dict[str, Any],
    control_rel_path: str,
    changes: Mapping[Path, bytes | None],
    raw: Mapping[Path, bytes],
    *,
    fatal: bool,
) -> list[tuple[Path, bytes | None, bytes | None]]:
    """Bump generation, seal control.json with SHA-256, and return atomic publish_transaction updates."""
    need(not fatal, "damaged")
    ctrl_path = storage.inside_vault(root, control_rel_path)
    if not changes:
        return []
    ctrl = {k: v for k, v in control.items() if k != "seal"}
    new_gen = str(uuid.uuid4())
    ctrl["generation"] = control["generation"] = new_gen
    ctrl["seal"] = control["seal"] = digest_value(ctrl)
    staged = dict(changes)
    staged[ctrl_path] = serialize_pretty_json(ctrl)
    updates: list[tuple[Path, bytes | None, bytes | None]] = []
    for path, after in staged.items():
        safe = storage.inside_vault(root, path.relative_to(root))
        before = raw.get(path)
        if before != after:
            updates.append((safe, before, after))
    return updates


def scan_non_glossary_p5(root: Path) -> dict[str, list[str]]:
    """List legacy P5 files under Settings/Preferences and Settings/Workflows (excluding Context)."""
    found: dict[str, list[str]] = {"preferences": [], "workflows": []}
    for key, rel, skip in (("preferences", "Settings/Preferences", None), ("workflows", "Settings/Workflows", "Context")):
        folder = root / rel
        if lstat_optional(folder) is not None and not folder.is_symlink() and folder.is_dir():
            try:
                with os.scandir(folder) as stream:
                    names = sorted(
                        entry.name
                        for entry in stream
                        if entry.name not in IGNORED_NAMES and not entry.name.startswith(".") and entry.name != skip
                    )
                found[key] = [f"{rel}/{name}" for name in names]
            except OSError:
                pass
    return found
