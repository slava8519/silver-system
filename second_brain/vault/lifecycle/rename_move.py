"""Card rename/move and incoming Markdown/state link rewriting."""

from __future__ import annotations

import hashlib
from itertools import count
import json
import os
from pathlib import Path
import re
from typing import Any, Mapping

from ...core import entry_matcher, link_sections, plan_transaction, state_store, storage
from ...core.types import PLAN_SCALARS
from ...okr import api as okr_api
from ...planning import api as planning
from .navigation import preview_links
from .gantt_links import rewrite_plan_paths
from .common import (
    ALL_TYPES,
    LINK_REWRITE_FOLDERS,
    MANAGED_KINDS,
    iter_md_files,
    locate_card_in_vault,
    locate_managed_card,
    rewrite_links_in_text,
    split_frontmatter,
    validate_bool,
    validate_revision,
    validate_single_line,
    validate_title,
    vault_root,
)


def _safe_id_suffix(record_id: str) -> str:
    if re.fullmatch(r"[\w.\-]+", record_id) and not record_id.startswith("."):
        return record_id
    return storage.safe_filename(record_id)


def rename_target(old_path: Path, new_title: str, record_id: str) -> Path:
    stem = storage.safe_filename(new_title)
    candidate = old_path.parent / f"{stem}.md"
    if candidate == old_path:
        return candidate
    if os.path.lexists(candidate):
        if not candidate.is_symlink() and candidate.exists() and os.path.samefile(old_path, candidate):
            return candidate
        safe_id = _safe_id_suffix(record_id)
        candidate = old_path.parent / f"{stem} ({safe_id}).md"
        if candidate == old_path:
            return candidate
        if os.path.lexists(candidate):
            if not candidate.is_symlink() and candidate.exists() and os.path.samefile(old_path, candidate):
                return candidate
            for n in count(2):
                candidate = old_path.parent / f"{stem} ({safe_id}-{n}).md"
                if not os.path.lexists(candidate):
                    return candidate
    return candidate


def _collect_markdown_link_rewrites(
    root: Path,
    old_path: Path,
    old_rel: str,
    new_path: Path,
) -> tuple[list[tuple[Path, bytes, bytes]], list[str], dict[str, tuple[Path, bytes]]]:
    pending_link_updates: list[tuple[Path, bytes, bytes]] = []
    updated_links: list[str] = []
    rewritten_cards_by_id: dict[str, tuple[Path, bytes]] = {}
    for ref_path in iter_md_files(root, LINK_REWRITE_FOLDERS):
        if ref_path == old_path or (old_path.exists() and os.path.samefile(ref_path, old_path)):
            continue
        ref_before = ref_path.read_bytes()
        try:
            ref_after, changed = rewrite_links_in_text(
                ref_before,
                root,
                ref_path.parent,
                ref_path.parent,
                old_target_rel=old_rel,
                old_target_path=old_path,
                new_target_path=new_path,
            )
        except UnicodeDecodeError:
            continue
        if changed:
            pending_link_updates.append((ref_path, ref_before, ref_after))
            updated_links.append(ref_path.relative_to(root).as_posix())
            try:
                ref_id = link_sections.read_card_id(
                    root,
                    ref_path.relative_to(root).as_posix(),
                    ("direction", "project", "task", "plan", "objective", "key_result", "gantt_group", "person"),
                )
                if ref_id:
                    rewritten_cards_by_id[ref_id] = (ref_path, ref_after)
            except ValueError:
                pass
    return pending_link_updates, updated_links, rewritten_cards_by_id


def _rewrite_compact_entry_state(
    s_data: dict[str, Any],
    root: Path,
    old_rel: str,
    new_rel: str,
    old_path: Path,
    new_path: Path,
    rewritten_cards_by_id: Mapping[str, tuple[Path, bytes]],
) -> bool:
    s_changed = False
    for entry_map_key, legacy_marker in (("entries", b"<!-- brain-entry:"), ("ganttEntries", b"<!-- brain-gantt:")):
        compact_entries = s_data.get(entry_map_key)
        if not isinstance(compact_entries, dict):
            continue
        owner_card_info = rewritten_cards_by_id.get(s_data["id"]) if isinstance(s_data.get("id"), str) else None
        owner_is_clean = False
        owner_dir = None
        if owner_card_info is not None:
            owner_dir = owner_card_info[0].parent
            owner_is_clean = legacy_marker not in owner_card_info[1]
        for entry in compact_entries.values():
            if not isinstance(entry, dict):
                continue
            refs = entry.get("sources")
            if isinstance(refs, list):
                for src in refs:
                    if isinstance(src, dict) and src.get("path") == old_rel:
                        src["path"] = new_rel
                        s_changed = True
            f_links = entry.get("footerLinks")
            if isinstance(f_links, list) and old_rel in f_links:
                entry["footerLinks"] = sorted(new_rel if x == old_rel else x for x in f_links)
                s_changed = True
            if owner_is_clean and owner_dir is not None and isinstance(entry.get("footer"), str) and entry["footer"]:
                rewritten_f, f_changed = rewrite_links_in_text(
                    entry["footer"].encode("utf-8"),
                    root,
                    owner_dir,
                    owner_dir,
                    old_target_rel=old_rel,
                    old_target_path=old_path,
                    new_target_path=new_path,
                )
                if f_changed:
                    new_footer = rewritten_f.decode("utf-8")
                    entry["footer"] = new_footer
                    base_dir = owner_dir.relative_to(root).as_posix()
                    entry["footerLinks"] = entry_matcher.extract_footer_links(
                        new_footer, base_dir="" if base_dir == "." else base_dir
                    )
                    snap = entry.get("textSnapshot")
                    if isinstance(snap, str):
                        entry["digest"] = hashlib.sha256(f"{snap}\0{new_footer}".encode("utf-8")).hexdigest()
                        entry["textDigest"] = entry_matcher.text_digest(snap, new_footer)
                    if "footerDigest" in entry:
                        entry["footerDigest"] = hashlib.sha256(new_footer.encode("utf-8")).hexdigest()
                    s_changed = True
    return s_changed


def rewrite_single_state_doc(
    s_data: dict[str, Any],
    root: Path,
    old_rel: str,
    new_rel: str,
    old_path: Path,
    new_path: Path,
    rewritten_cards_by_id: Mapping[str, tuple[Path, bytes]],
) -> bool:
    s_changed = rewrite_plan_paths(s_data, old_rel, new_rel)
    for single_domain in ("readiness", "measurements", "criteriaEvents"):
        rows = s_data.get(single_domain)
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                src = row.get("source")
                if isinstance(src, dict) and src.get("path") == old_rel:
                    src["path"] = new_rel
                    s_changed = True
                srcs = row.get("sources")
                if isinstance(srcs, list):
                    for item in srcs:
                        if isinstance(item, dict) and item.get("path") == old_rel:
                            item["path"] = new_rel
                            s_changed = True
    for list_domain, keys in (("ganttHistory", ("sources", "beforeSources")), ("scheduleHistory", ("sources",)), ("dueHistory", ("sources",))):
        entries = s_data.get(list_domain)
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                for key in keys:
                    refs = entry.get(key)
                    if isinstance(refs, list):
                        for src in refs:
                            if isinstance(src, dict) and src.get("path") == old_rel:
                                src["path"] = new_rel
                                s_changed = True
    brief_entries = s_data.get("briefHistory")
    if isinstance(brief_entries, list):
        for entry in brief_entries:
            prev = entry.get("before") if isinstance(entry, dict) else None
            refs = prev.get("sources") if isinstance(prev, dict) else None
            if isinstance(refs, list):
                for src in refs:
                    if isinstance(src, dict) and src.get("path") == old_rel:
                        src["path"] = new_rel
                        s_changed = True
    if _rewrite_compact_entry_state(s_data, root, old_rel, new_rel, old_path, new_path, rewritten_cards_by_id):
        s_changed = True
    person_facts = s_data.get("facts")
    if isinstance(person_facts, dict):
        for fact_meta in person_facts.values():
            if not isinstance(fact_meta, dict):
                continue
            if fact_meta.get("sourcePath") == old_rel:
                fact_meta["sourcePath"] = new_rel
                s_changed = True
            f_links = fact_meta.get("footerLinks")
            if isinstance(f_links, list) and old_rel in f_links:
                fact_meta["footerLinks"] = sorted(new_rel if x == old_rel else x for x in f_links)
                s_changed = True
    res_entry = s_data.get("resolution")
    if isinstance(res_entry, dict):
        res_src = res_entry.get("source")
        if isinstance(res_src, dict) and res_src.get("path") == old_rel:
            res_src["path"] = new_rel
            s_changed = True
    for rel_domain in ("members", "contextProjects", "includedProjects", "predecessors"):
        rel_items = s_data.get(rel_domain)
        if isinstance(rel_items, list):
            for item in rel_items:
                if isinstance(item, dict) and item.get("path") == old_rel:
                    item["path"] = new_rel
                    s_changed = True
    for single_rel in ("owner", "team"):
        rel_obj = s_data.get(single_rel)
        if isinstance(rel_obj, dict) and rel_obj.get("path") == old_rel:
            rel_obj["path"] = new_rel
            s_changed = True
    return s_changed


def _collect_state_path_rewrites(
    root: Path,
    old_rel: str,
    new_rel: str,
    old_path: Path,
    new_path: Path,
    rewritten_cards_by_id: dict[str, tuple[Path, bytes]],
) -> tuple[list[tuple[Path, bytes, bytes]], list[str]]:
    pending_updates: list[tuple[Path, bytes, bytes]] = []
    updated_paths: list[str] = []
    for s_kind, s_path in state_store.iter_state_files(root, include_captures=False):
        try:
            s_before = s_path.read_bytes()
            s_data: dict[str, Any] = dict(state_store.parse_state(root, s_path, s_before, expected_kind=s_kind))
        except (OSError, storage.ConflictError):
            continue
        if rewrite_single_state_doc(s_data, root, old_rel, new_rel, old_path, new_path, rewritten_cards_by_id):
            s_after = state_store.serialize(s_kind, str(s_data["id"]), s_data)
            pending_updates.append((s_path, s_before, s_after))
            updated_paths.append(s_path.relative_to(root).as_posix())
    return pending_updates, updated_paths


def _check_open_for_rename(root: Path, record: Mapping[str, Any]) -> None:
    kind = record["type"]
    if kind == "plan":
        if planning.closed_metadata(record, root=root) is not None:
            raise storage.ConflictError("Закрытый план нельзя переименовать.")
        return
    plan_id: str | None = None
    if kind == "objective":
        raw_pid = record.get("plan_id")
        plan_id = str(raw_pid) if raw_pid else None
    elif kind == "key_result":
        raw_oid = record.get("objective_id")
        if raw_oid:
            objs = locate_card_in_vault(root, str(raw_oid), folders=("Plans",))
            if objs:
                raw_pid = objs[0][2].get("plan_id")
                plan_id = str(raw_pid) if raw_pid else None
    if plan_id:
        plans = locate_card_in_vault(root, plan_id, folders=("Plans",))
        if plans and planning.closed_metadata(plans[0][2], root=root) is not None:
            raise storage.ConflictError("План закрыт. Переименование карточек закрытого плана запрещено.")


def _sync_okr_heading(
    body_bytes: bytes, record_type: str, old_title: str, new_title: str, newline: str,
) -> bytes:
    if record_type not in ("plan", "objective", "key_result") or new_title == old_title or not body_bytes:
        return body_bytes
    text = body_bytes.decode("utf-8")
    lines = text.splitlines(keepends=True)
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    if first is not None and lines[first].rstrip("\r\n") in (
        "# " + old_title,
        "# " + storage.markdown_label(old_title),
    ):
        ending = lines[first][len(lines[first].rstrip("\r\n")):] or newline
        lines[first] = "# " + storage.markdown_label(new_title) + ending
        return "".join(lines).encode("utf-8")
    return body_bytes


def _execute_rename(
    root: Path,
    record_id: str,
    revision: str,
    new_title: str | None,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    root = vault_root(root)
    record_id = validate_single_line(record_id, "ID записи")
    revision = validate_revision(revision)
    if new_title is not None:
        new_title = validate_title(new_title)
    validate_bool(dry_run, "dry_run")

    lock = storage.vault_lock(root, write=False) if dry_run else storage.write_lock(root)
    with lock:
        old_path, old_bytes, record, header = locate_managed_card(root, record_id)
        if record["revision"] != revision:
            raise storage.ConflictError(f"Файл изменился. Перечитайте запись: {old_path}")
        _check_open_for_rename(root, record)
        target_title = new_title if new_title is not None else record["title"]
        old_rel = old_path.relative_to(root).as_posix()
        new_path = rename_target(old_path, target_title, record_id)
        new_rel = new_path.relative_to(root).as_posix()

        metadata = {"title": target_title} if target_title != record["title"] else {}
        new_header = storage.patch_header(header, record, metadata)
        _, body_bytes = split_frontmatter(old_bytes)
        newline = storage.header_newline(new_header)
        body_bytes = _sync_okr_heading(body_bytes, record["type"], record["title"], target_title, newline)
        if body_bytes and not new_header.endswith((b"\r", b"\n")):
            new_header += newline.encode("ascii")
        new_bytes = new_header + body_bytes

        self_links_changed = False
        if old_rel != new_rel:
            new_bytes, self_links_changed = rewrite_links_in_text(
                new_bytes,
                root,
                old_path.parent,
                new_path.parent,
                old_target_rel=old_rel,
                old_target_path=old_path,
                new_target_path=new_path,
            )

        if record["type"] == "key_result":
            okr_api.parse_key_result(new_path, new_bytes)
        else:
            optional = PLAN_SCALARS if record["type"] == "plan" else ALL_TYPES.get(record["type"], ())
            storage.parse_record(new_path, new_bytes, kinds=MANAGED_KINDS, optional_scalars=optional)
        own_state = state_store.UNSET
        pending_link_updates: list[tuple[Any, ...]] = []
        state_owners: dict[Path, Path] = {}
        updated_links: list[str] = []
        if old_rel != new_rel:
            md_updates, md_paths, rewritten_cards_by_id = _collect_markdown_link_rewrites(
                root, old_path, old_rel, new_path
            )
            # The incoming-link scan excludes the renamed card. Its own
            # citations still need the same footer and digest updates.
            if self_links_changed:
                rewritten_cards_by_id[record_id] = (new_path, new_bytes)
            state_updates, state_paths = _collect_state_path_rewrites(
                root, old_rel, new_rel, old_path, new_path, rewritten_cards_by_id
            )
            if state_updates and record["type"] in state_store.REVISION_KINDS:
                own_path = state_store.state_path(root, record["type"], record_id)
                own_state = next((after for path, _, after in state_updates if path == own_path), state_store.UNSET)
            pending_link_updates.extend(md_updates)
            for path, before, after in state_updates:
                # Only pair state with a card participating in this same transaction.
                state_id = json.loads(after)["id"]
                if state_id == record_id:
                    state_owners[path] = new_path
                elif state_id in rewritten_cards_by_id:
                    state_owners[path] = rewritten_cards_by_id[state_id][0]
                pending_link_updates.append((path, before, after))
            updated_links.extend(md_paths)
            updated_links.extend(state_paths)

        new_rev = state_store.effective_revision(
            root, record["type"], record_id, hashlib.sha256(new_bytes).hexdigest(), state_bytes=own_state,
        )
        result: dict[str, Any] = {
            "action": "rename",
            "dryRun": dry_run,
            "id": record_id,
            "title": target_title,
            "from": old_rel,
            "to": new_rel,
            "updatedLinks": updated_links,
            "revision": new_rev,
        }
        if dry_run:
            result["affectedLinks"] = preview_links(root, old_rel, new_rel)
            return result
        case_only = False
        tx_ops: list[tuple[Any, ...]]
        if old_rel == new_rel:
            if new_bytes == old_bytes and not pending_link_updates:
                return result
            tx_ops = [(old_path, old_bytes, new_bytes), *pending_link_updates]
        elif os.path.lexists(new_path):
            if (
                not new_path.is_symlink()
                and not old_path.is_symlink()
                and new_path.exists()
                and os.path.samefile(old_path, new_path)
            ):
                case_only = True
                tx_ops = [(old_path, old_bytes, new_bytes), *pending_link_updates]
            else:
                raise storage.ConflictError(f"Целевой файл уже существует: {new_path.name}")
        else:
            tx_ops = [(new_path, None, new_bytes), *pending_link_updates, (old_path, old_bytes, None)]
        if len(tx_ops) > 1 or case_only:
            for index, row in enumerate(tx_ops):
                owner = state_owners.get(row[0])
                if owner is not None:
                    tx_ops[index] = (*row, old_path if case_only and owner == new_path else owner)
            plan_transaction.publish(root, tx_ops, case_name=new_path.name if case_only else None)
        else:
            storage.replace_bytes(*tx_ops[0])
        return result


def rename_record(
    root: Path,
    record_id: str,
    revision: str,
    new_title: str,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Rename a managed card (including Plans/ and Plans/OKR/) and update incoming links."""
    return _execute_rename(root, record_id, revision, new_title, dry_run=dry_run)


def sync_card_filename(
    root: Path,
    record_id: str,
    revision: str,
    *,
    new_title: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Sync a card's .md filename to new_title (or its current YAML title) and rewrite all links."""
    return _execute_rename(root, record_id, revision, new_title, dry_run=dry_run)
