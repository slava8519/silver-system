"""Safe archive and delete operations for managed vault cards."""

from __future__ import annotations

from contextlib import suppress
import os
from pathlib import Path
from typing import Any

from ...core import state_store, storage
from .common import (
    archive_target,
    locate_managed_card,
    rewrite_links_in_text,
    validate_bool,
    validate_revision,
    validate_single_line,
    vault_root,
)
from .references import find_references


def _move_file(old_path: Path, old_bytes: bytes, new_path: Path, new_bytes: bytes) -> None:
    if old_path == new_path:
        storage.replace_bytes(old_path, old_bytes, new_bytes)
        return
    if os.path.lexists(new_path):
        if (
            not new_path.is_symlink()
            and not old_path.is_symlink()
            and new_path.exists()
            and os.path.samefile(old_path, new_path)
        ):
            storage.replace_bytes(old_path, old_bytes, new_bytes)
            os.replace(old_path, new_path)
            return
        raise storage.ConflictError(f"Целевой файл уже существует: {new_path.name}")
    if old_path.is_symlink() or not old_path.is_file() or old_path.read_bytes() != old_bytes:
        raise storage.ConflictError(f"Файл изменился. Перечитайте запись: {old_path}")
    new_path.parent.mkdir(parents=True, exist_ok=True)
    with storage.staged_write(new_path, new_bytes) as staged:
        storage.link_exclusive(staged, new_path)
    if old_path.is_symlink() or not old_path.is_file() or old_path.read_bytes() != old_bytes:
        with suppress(OSError):
            new_path.unlink()
        raise storage.ConflictError(f"Файл изменился во время переноса: {old_path}")
    old_path.unlink()


def archive_record(
    root: Path,
    record_id: str,
    revision: str,
    *,
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Safely archive a managed card in Directions/, Notes/, Projects/, or Tasks/ to Archive/."""
    root = vault_root(root)
    record_id = validate_single_line(record_id, "ID записи")
    revision = validate_revision(revision)
    validate_bool(force, "force")
    validate_bool(dry_run, "dry_run")

    lock = storage.vault_lock(root, write=False) if dry_run else storage.write_lock(root)
    with lock:
        old_path, old_bytes, record, _ = locate_managed_card(root, record_id)
        if record["revision"] != revision:
            raise storage.ConflictError(f"Файл изменился. Перечитайте запись: {old_path}")
        old_rel = old_path.relative_to(root).as_posix()
        references = find_references(root, record_id)
        if references and not force and not dry_run:
            raise storage.ConflictError(
                f"Невозможно архивировать запись: найдены входящие ссылки ({len(references)}). "
                "Используйте force=True для принудительного архивирования."
            )
        target_path = archive_target(root, old_rel)
        target_rel = target_path.relative_to(root).as_posix()
        result: dict[str, Any] = {
            "action": "archive",
            "dryRun": dry_run,
            "id": record_id,
            "from": old_rel,
            "to": target_rel,
            "references": references,
        }
        if dry_run:
            result["blocked"] = bool(references and not force)
            return result
        updated_bytes, _ = rewrite_links_in_text(
            old_bytes,
            root,
            old_path.parent,
            target_path.parent,
            old_target_rel=old_rel,
            old_target_path=old_path,
            new_target_path=target_path,
            rewrite_all_relative=True,
        )
        _move_file(old_path, old_bytes, target_path, updated_bytes)
        if record["type"] in state_store.BUCKETS:
            archived_state = state_store.archive_state(root, record["type"], record_id)
            if archived_state is not None:
                result["archivedState"] = archived_state.relative_to(root).as_posix()
        return result


def delete_record(
    root: Path,
    record_id: str,
    revision: str,
    *,
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Safely delete a managed card in Directions/, Notes/, Projects/, or Tasks/."""
    root = vault_root(root)
    record_id = validate_single_line(record_id, "ID записи")
    revision = validate_revision(revision)
    validate_bool(force, "force")
    validate_bool(dry_run, "dry_run")

    lock = storage.vault_lock(root, write=False) if dry_run else storage.write_lock(root)
    with lock:
        old_path, old_bytes, record, _ = locate_managed_card(root, record_id)
        if record["revision"] != revision:
            raise storage.ConflictError(f"Файл изменился. Перечитайте запись: {old_path}")
        old_rel = old_path.relative_to(root).as_posix()
        references = find_references(root, record_id)
        if references and not force and not dry_run:
            raise storage.ConflictError(
                f"Невозможно удалить запись: найдены входящие ссылки ({len(references)}). "
                "Используйте force=True для принудительного удаления."
            )
        result: dict[str, Any] = {
            "action": "delete",
            "dryRun": dry_run,
            "id": record_id,
            "path": old_rel,
            "references": references,
        }
        if dry_run:
            result["blocked"] = bool(references and not force)
            return result
        if old_path.is_symlink() or not old_path.is_file() or old_path.read_bytes() != old_bytes:
            raise storage.ConflictError(f"Файл изменился перед удалением: {old_path}")
        old_path.unlink()
        if record["type"] in state_store.BUCKETS:
            state_store.delete_state(root, record["type"], record_id)
        return result
