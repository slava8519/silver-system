"""Safe archive and delete operations for managed vault cards."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ...core import state_store, storage
from ...core.types import Record
from ...personalization import api as personalization_api
from ..context_targets import resolve_target_chain
from .navigation import preview_links
from .common import (
    archive_target,
    locate_managed_card,
    rewrite_links_in_text,
    validate_bool,
    validate_revision,
    validate_single_line,
    vault_root,
)
from .okr_lifecycle import OKR_LIFECYCLE_KINDS, handle_okr_archive_delete
from .references import find_references


def prepare_removal(
    root: Path, path: Path, data: bytes, record: Record, *, destination: tuple[Path, bytes] | None = None,
) -> tuple[list[tuple[Any, ...]], Path | None]:
    """Stage both archive copies before unlinking the originals under one journal."""
    kind, identifier = record["type"], record["id"]
    changes: list[tuple[Any, ...]] = []
    if destination:
        changes.append((destination[0], None, destination[1]))
    archived = None
    state = state_store.read_bytes(root, kind, identifier)
    revision = state_store.effective_revision(root, kind, identifier, record["md_revision"], state_bytes=state)
    if revision != record["revision"]:
        raise storage.ConflictError("Состояние карточки изменилось. Перечитайте запись.")
    if state is not None and destination:
        archived = state_store.archive_destination(root, kind, identifier)
        changes.append((archived, None, state))
    changes.append((path, data, None))
    if state is not None:
        state_path = state_store.state_path(root, kind, identifier)
        state_store.parse_state(root, state_path, state, expected_kind=kind, expected_id=identifier)
        changes.append((state_path, state, None, path))
    return changes, archived


def _archive_or_delete_record(
    root: Path,
    record_id: str,
    revision: str,
    *,
    mode: str,
    force: bool = False,
    dry_run: bool = False,
    channel: str = "cli",
) -> dict[str, Any]:
    root = vault_root(root)
    record_id = validate_single_line(record_id, "ID записи")
    revision = validate_revision(revision)
    validate_bool(force, "force")
    validate_bool(dry_run, "dry_run")
    if channel not in ("owner_web", "cli"):
        raise ValueError("invalid_fields")

    is_archive = mode == "archive"
    lock = storage.vault_lock(root, write=False) if dry_run else storage.write_lock(root)
    with lock:
        old_path, old_bytes, record, _ = locate_managed_card(root, record_id)
        if record["revision"] != revision:
            raise storage.ConflictError(f"Файл изменился. Перечитайте запись: {old_path}")
        if record["type"] in OKR_LIFECYCLE_KINDS:
            return handle_okr_archive_delete(
                root, record_id, revision, mode=mode, force=force, dry_run=dry_run, channel=channel,
            )
        old_rel = old_path.relative_to(root).as_posix()
        references = find_references(root, record_id)
        if references and not force and not dry_run:
            verb, noun = ("архивировать", "архивирования") if is_archive else ("удалить", "удаления")
            raise storage.ConflictError(
                f"Невозможно {verb} запись: найдены входящие ссылки ({len(references)}). "
                f"Используйте force=True для принудительного {noun}."
            )
        target_path = archive_target(root, old_rel) if is_archive else None
        target_rel = target_path.relative_to(root).as_posix() if target_path is not None else None
        result: dict[str, Any] = {
            "action": mode,
            "dryRun": dry_run,
            "id": record_id,
            **({"from": old_rel, "to": target_rel} if is_archive else {"path": old_rel}),
            "references": references,
        }
        if dry_run:
            if is_archive and target_rel is not None:
                result["affectedLinks"] = preview_links(root, old_rel, target_rel)
            result["blocked"] = bool(references and not force)
            return result
        destination: tuple[Path, bytes] | None = None
        if is_archive and target_path is not None:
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
            destination = (target_path, updated_bytes)
        changes, archived_state = prepare_removal(root, old_path, old_bytes, record, destination=destination)
        changes.extend(
            personalization_api.prepare_scope_break_changes(
                root,
                {record_id},
                scope_resolver=lambda target: resolve_target_chain(root, target, use_lock=False),
                channel=channel,
            ),
        )
        changes.extend(
            personalization_api.prepare_glossary_scope_break_changes(
                root,
                {record_id},
                channel=channel,
            ),
        )
        storage.publish_transaction(root, changes)
        if archived_state is not None:
            result["archivedState"] = archived_state.relative_to(root).as_posix()
        return result


def archive_record(
    root: Path,
    record_id: str,
    revision: str,
    *,
    force: bool = False,
    dry_run: bool = False,
    channel: str = "cli",
) -> dict[str, Any]:
    """Safely archive a managed card in Directions/, Notes/, Projects/, or Tasks/ to Archive/."""
    return _archive_or_delete_record(
        root, record_id, revision, mode="archive", force=force, dry_run=dry_run, channel=channel,
    )


def delete_record(
    root: Path,
    record_id: str,
    revision: str,
    *,
    force: bool = False,
    dry_run: bool = False,
    channel: str = "cli",
) -> dict[str, Any]:
    """Safely delete a managed card in Directions/, Notes/, Projects/, or Tasks/."""
    return _archive_or_delete_record(
        root, record_id, revision, mode="delete", force=force, dry_run=dry_run, channel=channel,
    )
