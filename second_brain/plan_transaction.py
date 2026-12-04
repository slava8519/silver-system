"""Publish related Markdown edits under the vault lock.

While a transaction is pending, planning readers see the previous generation.
After a process interruption the next writer restores that generation. The
journal exists only until every replacement has succeeded.
"""

import hashlib
import json
from pathlib import Path
import re

from . import storage


_PENDING = ".second-brain-forecast-pending.json"


def _journal(root):
    return storage._inside(root, _PENDING)


def _allowed_path(rel: Path) -> bool:
    if rel.is_absolute() or ".." in rel.parts:
        return False
    if rel.parts[:2] == ("Settings", "State") and rel.suffix.lower() == ".json":
        return True
    if rel.suffix.lower() != ".md":
        return False
    return rel.parts[:1] in (("Tasks",), ("People",)) or rel.as_posix() == "Settings/Owner.md"


def _read_journal(root):
    journal = _journal(root)
    if not journal.exists():
        return {}, {}
    try:
        entries = json.loads(journal.read_bytes())
        versions = {}
        paired = {}
        if not isinstance(entries, list) or not entries:
            raise ValueError
        for entry in entries:
            rel = Path(entry["path"])
            if not _allowed_path(rel) or not re.fullmatch("[0-9a-f]{64}", entry["afterHash"]):
                raise ValueError
            path = storage._inside(root, rel)
            if path in versions:
                raise ValueError
            raw_before = entry["before"]
            if raw_before is None:
                if rel.parts[:2] != ("Settings", "State"):
                    raise ValueError
                before_bytes = None
            elif isinstance(raw_before, str):
                before_bytes = raw_before.encode("utf-8")
            else:
                raise ValueError
            versions[path] = (before_bytes, entry["afterHash"])
            raw_paired = entry.get("pairedPath")
            if raw_paired is not None:
                if not isinstance(raw_paired, str) or rel.parts[:2] != ("Settings", "State"):
                    raise ValueError
                p_rel = Path(raw_paired)
                if not _allowed_path(p_rel) or p_rel.parts[:2] == ("Settings", "State"):
                    raise ValueError
                paired[path] = storage._inside(root, p_rel)
        if any(target not in versions for target in paired.values()):
            raise ValueError
        rel_paths = [path.relative_to(root) for path in versions]
        is_task_tx = all(p.parts[:1] == ("Tasks",) or p.parts[:2] == ("Settings", "State") for p in rel_paths)
        is_owner_tx = sorted(p.parts[0] for p in rel_paths) == ["People", "Settings"] and all(
            p.parts[:2] != ("Settings", "State") for p in rel_paths
        )
        if not (is_task_tx or is_owner_tx):
            raise ValueError
        return versions, paired
    except (TypeError, KeyError, AttributeError, ValueError) as error:
        raise storage.ConflictError(f"Повреждён журнал незавершённого сценария {journal.name}.") from error


def previous_versions(root):
    return _read_journal(root)[0]


def recover(root):
    """Restore only our published bytes. Leave an external editor's version intact."""
    versions, paired = _read_journal(root)
    if not versions:
        return
    external = []
    external_paths = set()

    def _restore_one(path, before, after_hash):
        if before is None:
            if not path.exists():
                return
            if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == after_hash:
                path.unlink()
                return
            external.append(path.name)
            external_paths.add(path)
            return
        if path.is_file():
            current = path.read_bytes()
            if current == before:
                return
            if hashlib.sha256(current).hexdigest() == after_hash:
                storage.replace_bytes(path, current, before)
                return
        external.append(path.name)
        external_paths.add(path)

    for path, (before, after_hash) in versions.items():
        if path not in paired:
            _restore_one(path, before, after_hash)
    for path, (before, after_hash) in versions.items():
        if path in paired:
            # If the paired Markdown card kept our new version plus an owner's external edit,
            # keep its matching structured state on the same generation too.
            if paired[path] in external_paths:
                continue
            _restore_one(path, before, after_hash)
    _journal(root).unlink()
    if external:
        raise storage.ConflictError("При отмене сценария сохранены внешние правки: " + ", ".join(external))


def publish(root, changes):
    """Caller holds the exclusive lock and has verified the full scenario."""
    if not changes:
        return
    journal = _journal(root)
    entries = []
    normalized = []
    for item in changes:
        if len(item) == 4:
            path, before, after, paired_path = item
        else:
            path, before, after = item
            paired_path = None
        entry = {
            "path": path.relative_to(root).as_posix(),
            "before": None if before is None else before.decode("utf-8"),
            "afterHash": hashlib.sha256(after).hexdigest(),
        }
        if paired_path is not None:
            entry["pairedPath"] = paired_path.relative_to(root).as_posix()
        entries.append(entry)
        normalized.append((path, before, after))
    storage.replace_bytes(journal, None, json.dumps(entries, ensure_ascii=False).encode())
    try:
        for path, before, after in normalized:
            path.parent.mkdir(parents=True, exist_ok=True)
            storage.replace_bytes(path, before, after)
        journal.unlink()
    except BaseException:
        recover(root)
        raise
