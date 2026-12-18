"""Owner decisions about which rows count in one period's readiness."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from datetime import datetime, timezone

from ..core import state_store, storage
from .cycle_snapshots import closed_metadata
from ..okr.api import KeyResults, require_line, valid_revision
from .plan_scope_rules import (
    SCOPE_HEADING,
    SCOPE_KINDS,
    SCOPE_MARKER,
    last_decisions,
    legacy_events,
    normalize_reason,
    validate_event,
    decisions,
    mark_rows,
    propagate_exclusions,
    scope_history,
)
from .plan_tree_core import group_title, outline


def scope_row_title(service: KeyResults, path: Path, plan: Mapping[str, Any], kind: str, identifier: str) -> str:
    if kind == "task":
        if identifier in service.planning.member_ids(plan):
            try:
                return str(service.planning.task(identifier)["title"])
            except FileNotFoundError:
                return identifier  # The membership remains visible for a missing card.
    elif kind == "group":
        if identifier == "outside":
            board = service.board(plan["id"])
            return group_title(identifier, board["items"], any(row["kind"] == "outside" for row in outline(board)))
        view = service.planning.plan_view(path, plan)
        service.planning.group_titles(view)
        return group_title(identifier, view["items"], False)
    else:
        goals = {g["id"]: g for g in service.iter_objectives({plan["id"]})}
        if kind == "objective" and identifier in goals:
            return goals[identifier]["title"]
        if kind == "key_result":
            for _, _, kr, _ in service.entries(goals):
                if kr["id"] == identifier:
                    return kr["title"]
    raise ValueError("Выберите строку этого плана.")


def set_scope(root: Path, plan_id: str, kind: str, row_id: str, reason: str | None, revision: str, *,
              actor: str = "manual") -> dict[str, Any]:
    valid_revision(revision)
    if actor not in ("ai", "manual"):
        raise ValueError("Укажите автора изменения.")
    if kind not in SCOPE_KINDS:
        raise ValueError("Выберите работу, КР, цель или группу плана.")
    row_id = require_line(row_id, "ID строки")
    reason = normalize_reason(reason)
    service = KeyResults(root)
    with storage.write_lock(service.root):
        path, original, plan, header = service.planning.find("plan", plan_id)
        if closed_metadata(plan):
            raise storage.ConflictError("Участие строк зафиксировано в снимке закрытого плана.")
        events = scope_history(plan, root=service.root)
        previous = next((e for e in reversed(events) if (e["kind"], e["id"]) == (kind, row_id)), None)
        result = {"id": plan_id, "kind": kind, "rowId": row_id, "reason": reason, "revision": plan["revision"]}
        if previous and previous["reason"] == reason:
            return result
        if revision != plan["revision"]:
            raise storage.ConflictError("План изменился. Откройте его ещё раз перед изменением участия строки.")
        if reason is None and previous:
            # The last project task may have moved since exclusion. Restoration is still valid.
            title = previous["title"]
        else:
            title = scope_row_title(service, path, plan, kind, row_id)
            if reason is None:
                return result
        when = datetime.now(timezone.utc).isoformat(timespec="seconds")
        event = {"kind": kind, "id": row_id, "title": title, "reason": reason, "updated": when, "actor": actor}
        updated_events = [*events, event]
        _, state_bytes = state_store.write_domain(service.root, "plan", plan_id, "scopeHistory", updated_events)
        new_rev = state_store.effective_revision(
            service.root, "plan", plan_id, plan["md_revision"], state_bytes=state_bytes
        )
        return {**result, "revision": new_rev}
