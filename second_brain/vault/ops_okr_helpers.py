"""Helpers for journaled OKR and plan filename-sync / case-only rename operations."""

from __future__ import annotations

import hashlib
from itertools import count
import os
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Sequence

from ..core import op_log, state_store, storage
from ..core.types import PLAN_SCALARS
from ..okr import api as okr_api
from ..planning import api as planning_api
from . import ops_recovery
from .lifecycle import gantt_links
from .lifecycle.common import (
    ALL_TYPES,
    LINK_REWRITE_FOLDERS,
    MANAGED_KINDS,
    iter_md_files,
    locate_managed_card,
    rewrite_links_in_text,
)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _rewrite_state_source_paths(obj: Any, old_rel: str, new_rel: str) -> bool:
    changed = False
    if isinstance(obj, dict):
        if obj.get("path") == old_rel:
            obj["path"] = new_rel
            changed = True
        for val in obj.values():
            if isinstance(val, (dict, list)) and _rewrite_state_source_paths(val, old_rel, new_rel):
                changed = True
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)) and _rewrite_state_source_paths(item, old_rel, new_rel):
                changed = True
    return changed


def _entry_dict(
    rel: str, kind: str | None, rec_id: str | None, action: str,
    before: bytes | None, after: bytes | None, paired: str | None = None,
) -> dict[str, Any]:
    return {
        "rel_path": rel, "record_kind": kind, "record_id": rec_id, "action": action,
        "before_bytes": before, "after_bytes": after, "paired_path": paired,
    }


def rename_target(old_path: Path, new_title: str, record_id: str) -> Path:
    stem = storage.safe_filename(new_title)
    candidate = old_path.parent / f"{stem}.md"
    if candidate == old_path:
        return candidate
    if os.path.lexists(candidate):
        if not candidate.is_symlink() and candidate.exists() and os.path.samefile(old_path, candidate):
            return candidate
        safe_id = record_id if (re.fullmatch(r"[\w.\-]+", record_id) and not record_id.startswith(".")) else storage.safe_filename(record_id)
        candidate = old_path.parent / f"{stem} ({safe_id}).md"
        if candidate == old_path or (os.path.lexists(candidate) and not candidate.is_symlink() and candidate.exists() and os.path.samefile(old_path, candidate)):
            return candidate
        if os.path.lexists(candidate):
            for n in count(2):
                nxt = old_path.parent / f"{stem} ({safe_id}-{n}).md"
                if not os.path.lexists(nxt):
                    return nxt
    return candidate


def validate_okr_sync_filename(
    root: Path, service: okr_api.KeyResults, *, kind: str, target_id: str, result_id: str | None = None,
) -> str:
    if kind not in ("objective", "key_result"):
        raise ValueError("Синхронизация имени файла доступна только для целей и КР в черновом плане.")
    resolved_id = service.objective(target_id)["id"] if kind == "objective" else (result_id or service.show(target_id)["id"])
    plan_id = service.objective(resolved_id).get("planId") if kind == "objective" else service.show(resolved_id).get("planId")
    if plan_id is not None:
        status = next((p.get("status") for p in planning_api.plan_list(root) if p["id"] == plan_id), None)
        if status == "closed":
            raise storage.ConflictError("План закрыт. Переименование карточек закрытого плана запрещено.")
        if status != "draft":
            raise storage.ConflictError("Синхронизация имени файла для целей и КР разрешена только в черновом плане (draft).")
    return resolved_id


def rewrite_state_paths_for_sync(
    root: Path, old_rel: str, new_rel: str, staged_state_after: Mapping[Path, bytes],
) -> tuple[list[tuple[Path, bytes | None, bytes]], list[str]]:
    updates: list[tuple[Path, bytes | None, bytes]] = []
    updated_paths: list[str] = []
    for s_kind, s_path in state_store.iter_state_files(root, include_captures=False):
        try:
            disk_before = s_path.read_bytes()
            s_data: dict[str, Any] = dict(state_store.parse_state(root, s_path, staged_state_after.get(s_path, disk_before), expected_kind=s_kind))
        except (OSError, storage.ConflictError):
            continue
        changed = gantt_links.rewrite_plan_paths(s_data, old_rel, new_rel)
        for domain in ("readiness", "measurements", "criteriaEvents", "ganttHistory", "scheduleHistory", "dueHistory"):
            if domain in s_data and _rewrite_state_source_paths(s_data[domain], old_rel, new_rel):
                changed = True
        if changed:
            updates.append((s_path, disk_before, state_store.serialize(s_kind, str(s_data["id"]), s_data)))
            updated_paths.append(s_path.relative_to(root).as_posix())
    return updates, updated_paths


def stage_sync_filename_on_prepared(
    root: Path, prepared: dict[str, Any], *, record_kind: str, target_id: str, target_title: str,
) -> dict[str, Any]:
    tx_ops = list(prepared.get("tx_ops") or ())
    card_op = next((op for op in tx_ops if op[0].suffix == ".md" and op[0].relative_to(root).parts[0] == "Plans"), None)
    if card_op is not None:
        old_path, orig_bytes, card_bytes = card_op[0], card_op[1], card_op[2]
    else:
        old_path, orig_bytes, _, _ = locate_managed_card(root, target_id)
        card_bytes = orig_bytes
    old_rel, new_path = old_path.relative_to(root).as_posix(), rename_target(old_path, target_title, target_id)
    if new_path == old_path:
        return prepared
    new_rel = new_path.relative_to(root).as_posix()
    case_only = False
    if os.path.lexists(new_path):
        if not new_path.is_symlink() and not old_path.is_symlink() and new_path.exists() and os.path.samefile(old_path, new_path):
            case_only = True
        else:
            raise storage.ConflictError(f"Целевой файл уже существует: {new_path.name}")

    new_bytes, _ = rewrite_links_in_text(
        card_bytes, root, old_path.parent, new_path.parent, old_target_rel=old_rel, old_target_path=old_path, new_target_path=new_path,
    )
    if record_kind == "key_result":
        okr_api.parse_key_result(new_path, new_bytes)
    else:
        storage.parse_record(new_path, new_bytes, kinds=MANAGED_KINDS, optional_scalars=PLAN_SCALARS if record_kind == "plan" else ALL_TYPES.get(record_kind, ()))

    other_ops = [op for op in tx_ops if op is not card_op]
    md_updates: list[tuple[Path, bytes, bytes]] = []
    updated_links: list[str] = []
    for ref_path in iter_md_files(root, LINK_REWRITE_FOLDERS):
        if ref_path == old_path or (old_path.exists() and os.path.samefile(ref_path, old_path)):
            continue
        ref_before = ref_path.read_bytes()
        try:
            ref_after, changed = rewrite_links_in_text(
                ref_before, root, ref_path.parent, ref_path.parent, old_target_rel=old_rel, old_target_path=old_path, new_target_path=new_path,
            )
        except UnicodeDecodeError:
            continue
        if changed:
            md_updates.append((ref_path, ref_before, ref_after))
            updated_links.append(ref_path.relative_to(root).as_posix())
    state_updates, state_paths = rewrite_state_paths_for_sync(
        root, old_rel, new_rel, {op[0]: op[2] for op in other_ops if op[2] is not None and op[0].suffix == ".json"},
    )
    updated_links.extend(state_paths)
    merged_state: dict[Path, tuple[Path, bytes | None, bytes]] = {op[0]: (op[0], op[1], op[2]) for op in other_ops if op[2] is not None}
    for sp, sb, sa in state_updates:
        merged_state[sp] = (sp, merged_state[sp][1] if sp in merged_state else sb, sa)
    own_sp = state_store.state_path(root, record_kind, target_id) if record_kind in state_store.REVISION_KINDS else None
    new_rev = state_store.effective_revision(
        root, record_kind, target_id, _sha256_bytes(new_bytes), state_bytes=merged_state[own_sp][2] if own_sp in merged_state else state_store.UNSET,
    )
    if case_only:
        new_tx_ops: list[tuple[Any, ...]] = [(new_path, orig_bytes, new_bytes)]
        entries = [_entry_dict(new_rel, record_kind, target_id, "update", orig_bytes, new_bytes)]
    else:
        new_tx_ops = [(new_path, None, new_bytes)]
        entries = [_entry_dict(new_rel, record_kind, target_id, "create", None, new_bytes, old_rel)]
    for m_path, m_before, m_after in md_updates:
        new_tx_ops.append((m_path, m_before, m_after))
        entries.append(_entry_dict(m_path.relative_to(root).as_posix(), "markdown", None, "update", m_before, m_after))
    for sp, s_before, s_after in merged_state.values():
        is_own = own_sp is not None and sp == own_sp
        owner = new_path if is_own else None
        new_tx_ops.append((sp, s_before, s_after, owner) if owner is not None else (sp, s_before, s_after))
        entries.append(_entry_dict(
            sp.relative_to(root).as_posix(), record_kind if is_own else "state", target_id if is_own else None,
            "create" if s_before is None else "update", s_before, s_after, new_rel if is_own else None,
        ))
    if not case_only:
        new_tx_ops.append((old_path, orig_bytes, None))
        entries.append(_entry_dict(old_rel, record_kind, target_id, "delete", orig_bytes, None, new_rel))
    guards = [
        {"guard_type": "file_absent", "target_kind": e["record_kind"], "target_id": e["record_id"], "rel_path": e["rel_path"], "expected": {"absent": True}}
        if e["after_bytes"] is None else
        {"guard_type": "file_sha256", "target_kind": e["record_kind"], "target_id": e["record_id"], "rel_path": e["rel_path"],
         "expected": {"sha256": _sha256_bytes(e["after_bytes"]), "byteLen": len(e["after_bytes"])}}
        for e in entries
    ]
    res = {**prepared["result"], "path": new_rel, "revision": new_rev, "from": old_rel, "to": new_rel, "updatedLinks": updated_links, "syncFilename": True}
    summary = {**prepared.get("summary", {}), "syncFilename": True, "updatedPaths": [e["rel_path"] for e in entries]}
    out = {**prepared, "tx_ops": new_tx_ops, "entries": entries, "guards": guards, "summary": summary, "result": res}
    if case_only:
        out["case_rename"] = (old_path, new_path)
    return out


def prepare_case_rename(
    root: Path,
    old_path: Path,
    new_path: Path,
    entries: Sequence[Mapping[str, Any]],
    verify_paths_fn: Callable[[Path, Sequence[Mapping[str, Any]]], None],
) -> None:
    """Validate exact case on disk before a case-only rename."""
    old_rel = old_path.relative_to(root).as_posix()
    new_rel = new_path.relative_to(root).as_posix()
    pre_entries = [{**e, "rel_path": old_rel} if e["rel_path"] == new_rel else e for e in entries]
    verify_paths_fn(root, pre_entries)
    if (
        old_path.is_symlink()
        or new_path.is_symlink()
        or not old_path.exists()
        or not os.path.samefile(old_path, new_path)
        or new_path.name in os.listdir(new_path.parent)
    ):
        raise op_log.OpLogConflictError(f"Целевой путь уже занят или изменён: {new_rel}")


def apply_case_rename(old_path: Path, new_path: Path) -> None:
    """Atomically update filename casing on disk and sync parent directory."""
    os.replace(old_path, new_path)
    ops_recovery.sync_dir_path(new_path)
