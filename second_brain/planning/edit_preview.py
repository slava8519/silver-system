"""Preview changes to an active plan with the same roll-up as the live board."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from pathlib import Path
from typing import Any

from ..core import state_store, storage
from ..okr import api as okr
from ..work import api as work
from .dependencies import Dependencies
from .plan_scope import scope_row_title, set_scope
from .schedule import payload_hash

Row = dict[str, Any]


def results(board: Row) -> dict[str, Row]:
    return {r["id"]: r for goal in board["objectives"] for r in goal["results"]}


def active_board(service: okr.KeyResults, plan_id: str, revision: str | None = None) -> Row:
    board = service.board(plan_id, metric_history=True)
    if board["historical"]:
        raise storage.ConflictError("План закрыт. Состав и расчёт сохранены в снимке.")
    if revision is not None and revision != board["plan"]["revision"]:
        raise storage.ConflictError("План изменился. Обновите данные и повторите предпросмотр.")
    return board


def board_version(board: Row) -> list[Any]:
    return [board["plan"]["revision"], [(r["id"], r.get("revision"))
            for r in (*board["items"], *board["objectives"], *results(board).values())]]


def task_context(root: Path, board: Row, task_id: str) -> Row:
    edges = Dependencies(root).links(task_id)
    parent = next((r.get("parentId") for r in board["items"] if r["id"] == task_id), None)
    children = [r for r in board["items"] if r.get("parentId") == task_id]
    return {"parentId": parent, "taskRevision": edges["revision"],
            **{name: [{"id": row["id"], "title": row["title"]} for row in rows] for name, rows in (
                ("children", children), ("predecessors", edges["predecessors"]), ("successors", edges["successors"]))}}


def _comparison(old: Row, new: Row, titles: dict[str, str], weight: str | None) -> Row:
    previous, current = old["progress"], new["progress"]
    before, after = previous.get("effectiveWeights", {}), current.get("effectiveWeights", {})
    return {"id": old["id"], "title": old["title"], "weight": weight,
            "before": previous["value"], "after": current["value"],
            "weightsBefore": before, "weightsAfter": after,
            "titles": {key: titles.get(key) or key for key in dict.fromkeys([*before, *after])},
            "missingWeights": current["missingWeights"], "missingValues": current["missingValues"]}


def impact(root: Path, board: Row, proposed: Row, task_id: str | None, *, result_id: str | None = None) -> Row:
    """Rebuild inherited exclusions and effective weights after changing the local links."""
    old, new = results(board), results(proposed)
    for row in (*proposed["items"], *proposed["objectives"], *new.values()):
        row.pop("exclusion", None)
    view = {**proposed["plan"], "items": proposed["items"]}
    okr.enrich_board(root, view, proposed)
    okr.add_board_shares(proposed)
    titles = {r["id"]: r["title"] for r in (*board["items"], *proposed["items"], *new.values())}
    changed = [_comparison(r, new[key], titles, r["taskWeights"].get(task_id))
               for key, r in old.items() if key == result_id or r["taskIds"] != new[key]["taskIds"]
               or r["progress"] != new[key]["progress"] or r.get("exclusion") != new[key].get("exclusion")]
    goals = [_comparison(g, updated, titles, old[result_id]["weight"] if result_id else None)
             for g, updated in zip(board["objectives"], proposed["objectives"])
             if g["progress"] != updated["progress"] or g.get("exclusion") != updated.get("exclusion")]
    return {"before": board["progress"]["value"], "after": proposed["progress"]["value"],
            "results": changed, "goals": goals}


def check_token(token: str | None, preview: Row) -> None:
    if token != preview["token"]:
        raise storage.ConflictError("Изменились условия или состав правки. Повторите предпросмотр.")


def _project_result(service: okr.KeyResults, board: Row, action: str, identifier: str,
                    revision: str, task_id: str | None, weight: Any) -> None:
    result = results(board)[identifier]
    if revision != result["revision"]:
        raise storage.ConflictError("Карточка КР изменилась. Откройте её ещё раз.")
    if action == "weight":
        value = okr.Progress(service.root).set_weight(
            identifier, weight=weight, task_id=task_id, revision=revision, preview=True,
        )["weight"]
        if task_id is None:
            result["weight"] = value
        elif result["taskWeights"].get(task_id) != value:
            result.pop("normalizeTaskWeights", None)
            if value is None:
                result["taskWeights"].pop(task_id, None)
            else:
                result["taskWeights"][task_id] = value
        return
    if not task_id:
        raise ValueError("Укажите ID работы.")
    present = action == "link"
    service.prepare_task_link(identifier, task_id, plan_id=board["plan"]["id"], revision=revision, present=present)
    okr.project_task_link(result, task_id, present=present)
    if present and not any(r["id"] == task_id for r in board["items"]):
        board["items"].append(service.planning.task(task_id))
    if not present and not any(task_id in r["taskIds"] for r in results(board).values()):
        path, plan = service.active_plan(board["plan"]["id"])
        if task_id not in work.membership(plan["body"], root=service.root, record=plan, card_path=path)[0]:
            board["items"] = [r for r in board["items"] if r["id"] != task_id]


def _project_parent(board: Row, task_id: str | None, parent_id: str | None) -> None:
    items = {r["id"]: r for r in board["items"] if not r.get("missing")}
    if not task_id or task_id not in items or (parent_id is not None and parent_id not in items):
        raise ValueError("Выберите существующие работы этого плана.")
    if parent_id is None:
        items[task_id].pop("parentId", None)
    elif items[task_id].get("parentId") != parent_id:
        parents = {key: row["parentId"] for key, row in items.items() if row.get("parentId")}
        linked = {tid for r in results(board).values() for tid in r["taskIds"]}
        work.attach_work(parents, task_id, parent_id, linked if board["objectives"] else None,
                         milestone=items[parent_id]["kind"] == "milestone")
        items[task_id]["parentId"] = parent_id


def plan_edit(
    root: Path, action: str, identifier: str, revision: str, *, task_id: str | None = None,
    parent_id: str | None = None, kind: str | None = None, row_id: str | None = None,
    reason: str | None = None, weight: Any = None, preview: bool = False,
    token: str | None = None, actor: str = "ai",
) -> Row:
    """Wrap existing single-record commands, retaining their original non-preview contracts."""
    if type(preview) is not bool or (preview and token is not None):
        raise ValueError("Передайте preview=true для проверки или token для записи.")
    service = okr.KeyResults(root)
    root = service.root
    if action not in ("set_scope", "set_parent", "link", "unlink", "weight"):
        raise ValueError("Неизвестная правка плана.")
    if action == "set_scope":
        if kind not in work.SCOPE_KINDS or not row_id:
            raise ValueError("Укажите вид и ID строки.")
        task_id = row_id if kind == "task" else None
    if action in ("set_parent", "link", "unlink") and not task_id:
        raise ValueError("Укажите ID работы.")
    with storage.vault_lock(root, write=False) if preview else storage.write_lock(root):
        if preview or token is not None:
            is_result = action in ("link", "unlink", "weight")
            plan_id = service.show(identifier)["planId"] if is_result else identifier
            if not plan_id:
                raise ValueError("Предпросмотр доступен для КР активного плана.")
            board = active_board(service, plan_id, None if is_result else revision)
            proposed = deepcopy(board)
            if is_result:
                _project_result(service, proposed, action, identifier, revision, task_id, weight)
            elif action == "set_parent":
                _project_parent(proposed, task_id, parent_id)
            elif kind and row_id:
                reason = work.normalize_reason(reason)
                current = proposed["plan"].get("exclusions", [])
                previous = next((r for r in current if (r["kind"], r["id"]) == (kind, row_id)), None)
                if reason is not None or not previous:
                    path, plan = service.active_plan(plan_id)
                    scope_row_title(service, path, plan, kind, row_id)
                if reason != (previous or {}).get("reason"):
                    rows = [r for r in current if r != previous]
                    if reason is not None:
                        rows.append({"kind": kind, "id": row_id, "reason": reason})
                    proposed["plan"]["exclusions"] = rows
            title = results(board)[identifier]["title"] if is_result else board["plan"]["title"]
            change = {"changed": board != proposed, "id": identifier, "taskId": task_id,
                "revision": revision, "title": title,
                **(task_context(root, board, task_id) if task_id else {}),
                **impact(root, board, proposed, task_id, result_id=identifier if is_result else None)}
            if action == "unlink":
                change["leavesPlan"] = len(proposed["items"]) < len(board["items"])
            change["token"] = payload_hash([action, actor, change, board_version(board), weight, kind,
                                            row_id, reason, parent_id])
            if preview:
                return change
            check_token(token, change)
        if action == "set_scope" and kind and row_id:
            return set_scope(root, identifier, kind, row_id, reason, revision, actor=actor)
        if action == "set_parent" and task_id:
            return work.set_parent(service.planning, identifier, task_id, parent_id, revision)
        if action == "weight":
            return okr.Progress(root).set_weight(identifier, task_id=task_id, weight=weight, revision=revision)
        if not task_id:
            raise ValueError("Укажите ID работы.")
        return (service.link if action == "link" else service.unlink)(identifier, task_id, revision)


def _scope_tx_entry(root: Path, path: Path, before: bytes | None, after: bytes | None, plan_id: str) -> Row:
    return {
        "rel_path": path.relative_to(root).as_posix(),
        "record_kind": "plan",
        "record_id": plan_id,
        "action": "create" if before is None else ("delete" if after is None else "update"),
        "before_bytes": before,
        "after_bytes": after,
        "paired_path": None,
    }


def _scope_tx_guards(entries: list[Row]) -> list[Row]:
    return [
        {
            "guard_type": "file_sha256",
            "target_kind": entry["record_kind"],
            "target_id": entry["record_id"],
            "rel_path": entry["rel_path"],
            "expected": {
                "sha256": hashlib.sha256(entry["after_bytes"]).hexdigest(),
                "byteLen": len(entry["after_bytes"]),
            },
        }
        for entry in entries if entry["after_bytes"] is not None
    ]


def _scope_preview(
    service: okr.KeyResults, identifier: str, revision: str, *, kind: str, row_id: str,
    reason: str | None, actor: str,
) -> Row:
    board = active_board(service, identifier, revision)
    proposed = deepcopy(board)
    norm_reason = work.normalize_reason(reason)
    current = proposed["plan"].get("exclusions", [])
    previous = next((r for r in current if (r["kind"], r["id"]) == (kind, row_id)), None)
    if norm_reason is not None or not previous:
        path, plan = service.active_plan(identifier)
        scope_row_title(service, path, plan, kind, row_id)
    if norm_reason != (previous or {}).get("reason"):
        rows = [r for r in current if r != previous]
        if norm_reason is not None:
            rows.append({"kind": kind, "id": row_id, "reason": norm_reason})
        proposed["plan"]["exclusions"] = rows
    change: Row = {
        "changed": board != proposed, "id": identifier, "taskId": row_id if kind == "task" else None,
        "revision": revision, "title": board["plan"]["title"],
        **(task_context(service.root, board, row_id) if kind == "task" else {}),
        **impact(service.root, board, proposed, row_id if kind == "task" else None, result_id=None),
    }
    change["token"] = payload_hash([
        "set_scope", actor, change, board_version(board), None, kind, row_id, norm_reason, None,
    ])
    return change


def prepare_plan_edit(
    root: Path | str, action: str, identifier: str, revision: str, *, task_id: str | None = None,
    parent_id: str | None = None, kind: str | None = None, row_id: str | None = None,
    reason: str | None = None, weight: Any = None, preview: bool = False,
    token: str | None = None, actor: str = "ai",
) -> Row:
    """Validate and stage plan.scope edit under caller's write_lock without writing to disk."""
    del parent_id, weight
    if type(preview) is not bool or (preview and token is not None):
        raise ValueError("Передайте preview=true для проверки или token для записи.")
    if action != "set_scope":
        raise ValueError("Журналируемая подготовка доступна только для действия set_scope.")
    if actor not in ("ai", "manual"):
        raise ValueError("Укажите автора изменения.")
    if kind not in work.SCOPE_KINDS or not row_id:
        raise ValueError("Укажите вид и ID строки.")
    okr.valid_revision(revision)
    clean_row_id = okr.require_line(row_id, "ID строки")
    norm_reason = work.normalize_reason(reason)
    service = okr.KeyResults(root)
    vault_root = service.root
    fp = payload_hash(["plan.scope", identifier, kind, clean_row_id, norm_reason, actor])
    lock = storage.vault_lock(vault_root, write=False) if preview else storage.write_lock(vault_root)
    with lock:
        if preview or token is not None:
            change = _scope_preview(
                service, identifier, revision, kind=kind, row_id=clean_row_id, reason=reason, actor=actor,
            )
            if preview:
                return {
                    "tx_ops": [], "entries": [], "guards": [],
                    "target_kind": "plan", "target_id": identifier,
                    "summary": {"action": "plan.scope", "planId": identifier, "kind": kind,
                                "rowId": clean_row_id, "reason": norm_reason, "actor": actor,
                                "preview": True, "entryCount": 0},
                    "result": change, "request_fingerprint": fp,
                }
            check_token(token, change)
        path, _, plan, _ = service.planning.find("plan", identifier)
        if work.closed_metadata(plan):
            raise storage.ConflictError("Участие строк зафиксировано в снимке закрытого плана.")
        events = work.scope_history(plan, root=vault_root)
        previous = next((e for e in reversed(events) if (e["kind"], e["id"]) == (kind, clean_row_id)), None)
        result: Row = {"id": identifier, "kind": kind, "rowId": clean_row_id,
                       "reason": norm_reason, "revision": plan["revision"]}
        if previous and previous["reason"] == norm_reason:
            return {
                "tx_ops": [], "entries": [], "guards": [], "target_kind": "plan", "target_id": identifier,
                "summary": {"action": "plan.scope", "planId": identifier, "kind": kind,
                            "rowId": clean_row_id, "reason": norm_reason, "actor": actor,
                            "updatedPaths": [], "entryCount": 0},
                "result": result, "request_fingerprint": fp,
            }
        if revision != plan["revision"]:
            raise storage.ConflictError("План изменился. Откройте его ещё раз перед изменением участия строки.")
        if norm_reason is None and previous:
            title = previous["title"]
        else:
            title = scope_row_title(service, path, plan, kind, clean_row_id)
            if norm_reason is None:
                return {
                    "tx_ops": [], "entries": [], "guards": [], "target_kind": "plan", "target_id": identifier,
                    "summary": {"action": "plan.scope", "planId": identifier, "kind": kind,
                                "rowId": clean_row_id, "reason": norm_reason, "actor": actor,
                                "updatedPaths": [], "entryCount": 0},
                    "result": result, "request_fingerprint": fp,
                }
        when = datetime.now(timezone.utc).isoformat(timespec="seconds")
        event = {"kind": kind, "id": clean_row_id, "title": title, "reason": norm_reason,
                 "updated": when, "actor": actor}
        s_path, s_before, s_after = state_store.prepare_domains(
            vault_root, "plan", identifier, {"scopeHistory": [*events, event]},
        )
        new_rev = state_store.effective_revision(
            vault_root, "plan", identifier, plan["md_revision"], state_bytes=s_after,
        )
        tx_ops = [(s_path, s_before, s_after)] if s_before != s_after else []
        entries = [_scope_tx_entry(vault_root, s_path, s_before, s_after, identifier)] if tx_ops else []
        return {
            "tx_ops": tx_ops,
            "entries": entries,
            "guards": _scope_tx_guards(entries),
            "target_kind": "plan",
            "target_id": identifier,
            "summary": {
                "action": "plan.scope", "planId": identifier, "kind": kind, "rowId": clean_row_id,
                "reason": norm_reason, "actor": actor,
                "updatedPaths": [e["rel_path"] for e in entries], "entryCount": len(entries),
            },
            "result": {**result, "revision": new_rev},
            "request_fingerprint": fp,
        }
