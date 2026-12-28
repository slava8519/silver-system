"""Attributed wording changes on the original cards and creation of linked initiatives."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping
import uuid

from . import okr_links
from .contracts import CardEntry, ResultService
from ..core import plan_transaction, state_store, storage
from ..work import api as plan_core
from .okr_core import require_line, valid_revision
from ..people.api import marker_bounds, ensure_section


_HISTORY = ("<!-- okr-wording-history -->", "<!-- /okr-wording-history -->")
_MANUAL_MARK = " <!-- okr-wording: manual -->"
_AI_MARK = " <!-- okr-wording: ai -->"


def _legacy_wording_entries(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Parse explicitly attributed legacy wording entries inside the history block."""
    if _MANUAL_MARK not in record["body"] and _AI_MARK not in record["body"]:
        return []
    lines = record["body"].splitlines()
    bounds = marker_bounds(lines, _HISTORY)
    if not bounds:
        return []
    entries = []
    for n in range(bounds[0] + 1, bounds[1]):
        line = lines[n]
        if line.endswith(_MANUAL_MARK):
            entries.append({"line": record["body_start"] + n, "actor": "manual", "text": line[:-len(_MANUAL_MARK)]})
        elif line.endswith(_AI_MARK):
            entries.append({"line": record["body_start"] + n, "actor": "ai", "text": line[:-len(_AI_MARK)]})
    return entries


def wording_history(record: Mapping[str, Any], *, root: Path | None = None) -> list[dict[str, Any]]:
    """Return attributed wording changes, oldest first."""
    kind = record["type"]
    present, raw = state_store.get_domain(root, kind, record.get("id"), "wordingHistory")
    if present and root is not None:
        state_rel = state_store.relative_path(root, kind, record["id"])
        if not isinstance(raw, list):
            raise storage.ConflictError(f"Проверьте историю формулировок в {state_rel}.")
        entries = []
        for item in raw:
            if (not isinstance(item, dict) or item.get("actor") not in ("manual", "ai")
                    or not isinstance(item.get("text"), str) or not item["text"]):
                raise storage.ConflictError(f"Проверьте историю формулировок в {state_rel}.")
            entries.append({**item, "line": 0})
        return entries
    return _legacy_wording_entries(record)


def manual_wording(record: Mapping[str, Any], *, root: Path | None = None) -> list[tuple[int, str]]:
    """Older unmarked entries labelled every writer as the owner; their actor is unknown."""
    return [(entry["line"], entry["text"]) for entry in wording_history(record, root=root) if entry["actor"] == "manual"]


def _active_result(service: ResultService, result_id: str) -> CardEntry:
    entry = service.find(result_id)
    parent = entry[2].get("objective_id")
    if parent:
        service.active_plan(service.objective(parent)["planId"])
    return entry


def _receipt(root: Path, path: Path, record: Mapping[str, Any]) -> dict[str, Any]:
    return {"id": record["id"], "title": record["title"], "path": path.relative_to(root).as_posix(),
            "revision": record["revision"], "titleLine": record["field_lines"]["title"]}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _rename_fingerprint(
    *,
    kind: str,
    target_id: str,
    title: str,
    revision: str,
    result_id: str | None,
    actor: str,
    sync_filename: bool,
) -> str:
    payload = {
        "command": "okr.rename",
        "kind": kind,
        "targetId": target_id,
        "title": title,
        "revision": revision,
        "resultId": result_id,
        "actor": actor,
        "syncFilename": sync_filename,
    }
    return _sha256_bytes(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def prepare_rename(
    service: ResultService,
    identifier: str,
    *,
    kind: str,
    title: str,
    revision: str,
    result_id: str | None = None,
    actor: str = "manual",
    sync_filename: bool = False,
) -> dict[str, Any]:
    """Validate and stage an OKR card wording rename under caller's write_lock without writing to disk."""
    if actor not in ("manual", "ai"):
        raise ValueError("Укажите автора изменения формулировки.")
    if type(sync_filename) is not bool:
        raise ValueError("Параметр sync_filename должен быть логическим значением.")
    title = require_line(title, "новую формулировку")
    valid_revision(revision)
    with storage.write_lock(service.root):
        if kind == "objective":
            goal = service.objective(identifier)
            service.active_plan(goal["planId"])
            path = storage.inside_vault(service.root, goal["path"])
            original = path.read_bytes()
            record, header = storage.parse_record(path, original, kinds=("objective",))
            state_store.apply_revision(service.root, record)
        elif kind == "key_result":
            path, original, record, header = _active_result(service, identifier)
        elif kind == "task":
            res_entry = _active_result(service, require_line(result_id, "ID ключевого результата"))
            result = res_entry[2]
            if identifier not in plan_core.membership(result["body"], root=service.root, record=result, card_path=res_entry[0])[0]:
                raise ValueError("Выберите инициативу этого КР.")
            path, original, record, header = service.planning.find("task", identifier)
        else:
            raise ValueError("Выберите цель, КР или инициативу.")
        fp = _rename_fingerprint(
            kind=kind,
            target_id=record["id"],
            title=title,
            revision=revision,
            result_id=result_id,
            actor=actor,
            sync_filename=sync_filename,
        )
        old = record["title"]
        if sync_filename and revision != record["revision"]:
            raise storage.ConflictError("Формулировка или карточка изменилась. Перечитайте её.")
        if old == title:
            receipt = _receipt(service.root, path, record)
            if sync_filename:
                receipt["syncFilenameRequested"] = True
            return {
                "tx_ops": [],
                "entries": [],
                "guards": [],
                "target_kind": kind,
                "target_id": record["id"],
                "summary": {
                    "action": "okr.rename",
                    "kind": kind,
                    "targetTitle": title,
                    "oldTitle": old,
                    "actor": actor,
                    "syncFilename": sync_filename,
                    "updatedPaths": [],
                    "entryCount": 0,
                },
                "result": receipt,
                "request_fingerprint": fp,
            }
        if revision != record["revision"]:
            raise storage.ConflictError("Формулировка или карточка изменилась. Перечитайте её.")
        newline = storage.markdown_newline(record["body"], header)
        lines = record["body"].splitlines(keepends=True)
        # Update the generated heading only when the owner kept it in sync with the title.
        first = next((i for i, line in enumerate(lines) if line.strip()), None)
        if first is not None and lines[first].rstrip("\r\n") in ("# " + old, "# " + storage.markdown_label(old)):
            lines[first] = "# " + storage.markdown_label(title) + newline
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        author = "Владелец" if actor == "manual" else "ИИ"
        text = f"- {stamp} · {author} · {storage.markdown_label(old)} → {storage.markdown_label(title)}"
        existing = [{k: v for k, v in e.items() if k != "line"} for e in wording_history(record, root=service.root)]
        existing.append({"updated": stamp, "actor": actor, "old": old, "title": title, "text": text})
        s_path, s_before, s_after = state_store.prepare_domains(
            service.root, kind, record["id"], {"wordingHistory": existing}
        )
        updated = storage.patch_header(header, record, {"title": title}) + "".join(lines).encode()
        saved, _ = storage.parse_record(path, updated, kinds=(kind,))
        state_store.apply_revision(service.root, saved, state_bytes=s_after)
        path_rel = path.relative_to(service.root).as_posix()
        s_rel = s_path.relative_to(service.root).as_posix()
        tx_ops: list[tuple[Any, ...]] = [(path, original, updated), (s_path, s_before, s_after, path)]
        entries = [
            {
                "rel_path": path_rel,
                "record_kind": kind,
                "record_id": record["id"],
                "action": "update",
                "before_bytes": original,
                "after_bytes": updated,
                "paired_path": None,
            },
            {
                "rel_path": s_rel,
                "record_kind": kind,
                "record_id": record["id"],
                "action": "create" if s_before is None else "update",
                "before_bytes": s_before,
                "after_bytes": s_after,
                "paired_path": path_rel,
            },
        ]
        guards = [
            {
                "guard_type": "file_sha256",
                "target_kind": kind,
                "target_id": record["id"],
                "rel_path": rel,
                "expected": {"sha256": _sha256_bytes(after_bytes), "byteLen": len(after_bytes)},
            }
            for rel, after_bytes in ((path_rel, updated), (s_rel, s_after))
        ]
        receipt = _receipt(service.root, path, saved)
        if sync_filename:
            receipt["syncFilenameRequested"] = True
        return {
            "tx_ops": tx_ops,
            "entries": entries,
            "guards": guards,
            "target_kind": kind,
            "target_id": record["id"],
            "summary": {
                "action": "okr.rename",
                "kind": kind,
                "targetTitle": title,
                "oldTitle": old,
                "actor": actor,
                "syncFilename": sync_filename,
                "updatedPaths": [path_rel, s_rel],
                "entryCount": len(entries),
            },
            "result": receipt,
            "request_fingerprint": fp,
        }


def rename(
    service: ResultService, identifier: str, *, kind: str, title: str, revision: str, result_id: str | None = None,
    actor: str = "manual", sync_filename: bool = False,
) -> dict[str, Any]:
    with storage.write_lock(service.root):
        prepared = prepare_rename(
            service, identifier, kind=kind, title=title, revision=revision,
            result_id=result_id, actor=actor, sync_filename=sync_filename,
        )
        tx_ops = prepared["tx_ops"]
        if tx_ops:
            storage.publish_transaction(service.root, tx_ops)
        return dict(prepared["result"])


def create_initiative(
    service: ResultService, result_id: str, *, title: str, revision: str, request_id: str,
    project: str | None = None,
) -> dict[str, Any]:
    """Atomically create a task card and link it to the key result; safe across retries."""
    title = require_line(title, "название инициативы")
    valid_revision(revision)
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
        raise ValueError("Укажите ключ запроса на создание инициативы.")
    result_id = require_line(result_id, "ID ключевого результата")
    key = str(uuid.uuid5(uuid.NAMESPACE_URL, "second-brain/initiative/" + result_id + "/" + request_id))
    with storage.write_lock(service.root):
        entry = _active_result(service, result_id)
        record = entry[2]
        options = {"project": project, "direction": None if project else record["direction"]}
        identifier, task_path, task_data, task_record = service.planning.prepare_create("task", title, options, key)
        # prepare_connection checks the membership and revision together and accepts an exact retry.
        linked_override = {
            "id": identifier,
            "title": task_record["title"],
            "path": task_path.relative_to(service.root).as_posix(),
        }
        prepared_link = okr_links.prepare_connection(
            service, entry, identifier, kind="task", present=True, revision=revision, linked_override=linked_override
        )
        changes: list[tuple[Path, bytes | None, bytes] | tuple[Path, bytes | None, bytes, Path]] = []
        if task_data is not None:
            changes.append((task_path, None, task_data))
        if prepared_link is not None:
            link_path, link_before, link_after, saved_kr, state_update = prepared_link
            changes.append((link_path, link_before, link_after))
            if state_update is not None:
                s_path, s_before, s_after = state_update
                changes.append((s_path, s_before, s_after, link_path))
                state_store.apply_revision(service.root, saved_kr, state_bytes=s_after)
            else:
                state_store.apply_revision(service.root, saved_kr)
            result_revision = saved_kr["revision"]
        else:
            result_revision = record["revision"]
        if len(changes) > 1:
            plan_transaction.publish(service.root, changes)
        elif len(changes) == 1:
            p, before, after = changes[0][:3]
            storage.replace_bytes(p, before, after)
        task = service.planning.task(identifier)
        return {"id": task["id"], "title": task["title"], "path": task["path"], "revision": task["revision"],
                "resultId": result_id, "resultRevision": result_revision}
