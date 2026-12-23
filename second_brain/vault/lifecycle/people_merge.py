"""Canonical people card merging: aliases, facts, versions, and archive publication."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

from ...core import entry_matcher, link_sections, plan_transaction, state_store, storage
from ...people import api as people
from ...personalization import api as personalization_api
from .archive_delete import prepare_removal
from .common import (
    archive_target,
    rewrite_links_in_text,
    split_frontmatter,
    validate_bool,
    validate_revision,
    validate_single_line,
    vault_root,
)
from .merge_targets import (
    prepare_group_updates,
    prepare_owner_update,
    prepare_person_manager_updates,
    prepare_receipt_updates,
)


def _fact_versions(record: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    versions: dict[str, list[dict[str, Any]]] = {}
    lines = record["body"].splitlines()
    for i, line in enumerate(lines):
        if line.startswith(people.VERSION_MARKER):
            meta = people.parse_markup(line, people.VERSION_MARKER)
            versions.setdefault(meta["id"], []).append({
                "action": meta["action"],
                "text": lines[i + 1][2:],
            })
    return versions


def _direction_label_and_link(
    root: Path,
    direction_id: str,
    base_dir: Path,
    merge_record: Mapping[str, Any],
    fact: Mapping[str, Any],
) -> tuple[str, str | None]:
    try:
        direction_path = storage.find_record(root, direction_id)
        direction_record = storage.read_record(direction_path)
        if direction_record["type"] == "direction":
            rel_link = quote(os.path.relpath(direction_path, base_dir).replace(os.sep, "/"))
            return direction_record["title"], rel_link
    except (FileNotFoundError, ValueError):
        pass
    lines = merge_record["body"].splitlines()
    heading_idx = fact["cardLine"] - merge_record["body_start"] - 1
    if heading_idx >= 0 and lines[heading_idx].startswith("### "):
        parts = lines[heading_idx].split(" · ")
        if len(parts) >= 3:
            return " · ".join(parts[1:-1]), None
    return direction_id, None


def _combine_aliases(keep_record: Mapping[str, Any], merge_record: Mapping[str, Any]) -> list[str]:
    """Deduplicate aliases from keep and merge cards while excluding keep's canonical title."""
    seen_names: set[str] = {str(keep_record["title"]).strip().casefold()}
    combined: list[str] = []
    for candidate in [*keep_record["aliases"], merge_record["title"], *merge_record["aliases"]]:
        clean = candidate.strip()
        if not clean:
            continue
        folded = clean.casefold()
        if folded in seen_names:
            continue
        seen_names.add(folded)
        combined.append(clean)
    return combined


def _transfer_merge_facts(
    root: Path,
    keep_path: Path,
    keep_record: Mapping[str, Any],
    merge_record: Mapping[str, Any],
) -> tuple[list[tuple[str, str]], dict[str, dict[str, Any]], dict[str, str], int, int]:
    """Build fact blocks + state entries for merge_people and map old fact IDs to new ones."""
    keep_facts = people.parse_facts(keep_record, root=root)
    merge_facts = people.parse_facts(merge_record, root=root)
    merge_versions = _fact_versions(merge_record)
    merge_state_facts = people.load_state_facts(root, merge_record)
    keep_state_facts = people.load_state_facts(root, keep_record)
    keep_id = keep_record["id"]
    base_dir = keep_path.parent.relative_to(root).as_posix()
    base_dir = "" if base_dir == "." else base_dir

    additions: list[tuple[str, str]] = []  # (visibility, block_text)
    fact_id_map: dict[str, str] = {}
    transferred_count = 0
    skipped_count = 0

    for old_fid, fact in merge_facts.items():
        new_fid = people.fact_id(keep_id, fact["sourceId"], fact)
        fact_id_map[old_fid] = new_fid
        if new_fid in keep_facts:
            if keep_facts[new_fid]["visibility"] != fact["visibility"]:
                raise storage.ConflictError("Этот факт уже сохранён с другой областью видимости.")
            skipped_count += 1
            continue

        dir_title, dir_link = _direction_label_and_link(
            root, fact["direction"], keep_path.parent, merge_record, fact
        )
        role = people.FACT_KINDS[fact["kind"]]
        meta: dict[str, Any] = {
            "id": new_fid,
            "kind": fact["kind"],
            "direction": fact["direction"],
            "visibility": fact["visibility"],
            "sourceId": fact["sourceId"],
            "sourcePath": fact["sourcePath"],
            "line": fact["line"],
            "quote": fact["quote"],
        }
        orig_link = quote(os.path.relpath(root / fact["sourcePath"], keep_path.parent).replace(os.sep, "/"))
        links_row = (f"[Направление]({dir_link}) · " if dir_link else "") + f"[Источник, строка {fact['line']}]({orig_link})"
        old_state_versions = list((merge_state_facts.get(old_fid) or {}).get("versions", ()))
        combined_versions = [*merge_versions.get(old_fid, ()), *old_state_versions]

        block = people.format_clean_fact_block(role, dir_title, fact["text"], links_row)
        additions.append((fact["visibility"], block))
        known_latest = combined_versions[-1]["text"] if combined_versions else fact["quote"]
        keep_state_facts[new_fid] = {
            **meta,
            "textSnapshot": known_latest,
            "textDigest": entry_matcher.text_digest(known_latest),
            "footerLinks": entry_matcher.extract_footer_links(links_row, base_dir=base_dir),
            "versions": combined_versions,
        }
        keep_facts[new_fid] = {**meta, "text": fact["text"]}
        transferred_count += 1

    return additions, keep_state_facts, fact_id_map, transferred_count, skipped_count


def merge_people(
    root: Path,
    keep_id: str,
    merge_id: str,
    keep_revision: str,
    merge_revision: str,
    *,
    dry_run: bool = False,
    channel: str = "cli",
) -> dict[str, Any]:
    """Merge two canonical People/ cards, updating facts, versions, groups, Owner.md, and receipts."""
    root = vault_root(root)
    keep_id = validate_single_line(keep_id, "ID основной карточки")
    merge_id = validate_single_line(merge_id, "ID объединяемой карточки")
    if keep_id == merge_id:
        raise ValueError("Укажите две разные карточки людей для объединения.")
    keep_revision = validate_revision(keep_revision)
    merge_revision = validate_revision(merge_revision)
    validate_bool(dry_run, "dry_run")
    if channel not in ("owner_web", "cli"):
        raise ValueError("invalid_fields")

    lock = storage.vault_lock(root, write=False) if dry_run else storage.write_lock(root)
    with lock:
        service = people.People(root)
        keep_path, keep_before, keep_record = service.locate(keep_id)
        merge_path, merge_before, merge_record = service.locate(merge_id)
        if keep_record["revision"] != keep_revision:
            raise storage.ConflictError(f"Основная карточка человека изменилась. Перечитайте её: {keep_path}")
        if merge_record["revision"] != merge_revision:
            raise storage.ConflictError(f"Объединяемая карточка человека изменилась. Перечитайте её: {merge_path}")

        combined_aliases = _combine_aliases(keep_record, merge_record)
        additions, keep_state_facts, fact_id_map, transferred_count, skipped_count = _transfer_merge_facts(
            root, keep_path, keep_record, merge_record
        )

        keep_header, keep_body_bytes = split_frontmatter(keep_before)
        newline = storage.header_newline(keep_header)
        header_patch = {"aliases": combined_aliases} if combined_aliases != keep_record["aliases"] else {}
        new_keep_header = storage.patch_header(keep_header, keep_record, header_patch)
        keep_body = keep_body_bytes.decode("utf-8")
        clear_keep_manager = False
        keep_mgr_id, _, _ = people.read_person_manager(root, keep_path, keep_record)
        if keep_mgr_id == merge_id:
            # Avoid creating a self-manager cycle when keep's manager is being merged into keep.
            kb_lines = keep_body.splitlines(keepends=True)
            link_sections.replace_section_content(kb_lines, people.MANAGER_HEADING, None, newline)
            keep_body = "".join(kb_lines)
            clear_keep_manager = True
        if additions:
            for vis, block in additions:
                keep_body = people.insert_fact_into_section(keep_body, vis, block, newline)
        if keep_body and not new_keep_header.endswith((b"\r", b"\n")):
            new_keep_header += newline.encode("ascii")
        keep_after = new_keep_header + keep_body.encode("utf-8")
        parsed_keep, _ = storage.parse_record(keep_path, keep_after, kinds={"person"})
        keep_state_ops: list[tuple[Any, ...]] = []
        keep_state_bytes: Any = state_store.UNSET
        keep_state_updates: dict[str, Any] = {}
        if keep_state_facts:
            keep_state_updates["facts"] = keep_state_facts
        if clear_keep_manager:
            keep_state_updates["manager"] = None
        if keep_state_updates:
            s_path, s_before, s_after = state_store.prepare_domains(
                root, "person", keep_id, keep_state_updates
            )
            if s_after != s_before:
                keep_state_ops.append((s_path, s_before, s_after, keep_path))
            keep_state_bytes = s_after
        state_store.apply_revision(root, parsed_keep, state_bytes=keep_state_bytes)

        keep_rel = keep_path.relative_to(root).as_posix()
        merge_rel = merge_path.relative_to(root).as_posix()
        archive_path = archive_target(root, merge_rel)
        archive_rel = archive_path.relative_to(root).as_posix()
        merge_archived_bytes, _ = rewrite_links_in_text(
            merge_before, root, merge_path.parent, archive_path.parent,
            old_target_rel=merge_rel, old_target_path=merge_path,
            new_target_path=archive_path, rewrite_all_relative=True,
        )

        group_updates, updated_groups = prepare_group_updates(root, keep_path, keep_record, merge_path, merge_record)
        manager_updates, updated_managers = prepare_person_manager_updates(root, keep_path, keep_record, merge_path, merge_record)
        owner_updates = prepare_owner_update(root, keep_path, keep_record, merge_path, merge_record)
        receipt_updates, updated_receipts = prepare_receipt_updates(
            root, keep_path, keep_id, merge_path, merge_id, fact_id_map
        )

        result: dict[str, Any] = {
            "action": "merge_people",
            "dryRun": dry_run,
            "keepId": keep_id,
            "mergeId": merge_id,
            "keepPath": keep_rel,
            "archivedFrom": merge_rel,
            "archivedTo": archive_rel,
            "aliases": combined_aliases,
            "transferredFacts": transferred_count,
            "skippedFacts": skipped_count,
            "updatedGroups": updated_groups,
            "updatedOwner": bool(owner_updates),
            "updatedReceipts": updated_receipts,
            "revision": parsed_keep["revision"],
        }
        if updated_managers:
            result["updatedManagers"] = updated_managers
        if dry_run:
            return result

        if os.path.lexists(archive_path):
            raise storage.ConflictError(f"Целевой файл уже существует: {archive_path.name}")
        removals, _ = prepare_removal(
            root, merge_path, merge_before, merge_record, destination=(archive_path, merge_archived_bytes),
        )
        tx_ops = [
            (keep_path, keep_before, keep_after),
            *keep_state_ops,
            *group_updates,
            *manager_updates,
            *owner_updates,
            *receipt_updates,
            *removals,
            *personalization_api.prepare_scope_break_changes(root, {merge_id}, channel=channel),
        ]
        plan_transaction.publish(root, tx_ops)
        return result
