"""Local-LLM friendly windowed Inbox triage: prepare_chunk -> apply_chunk."""

from __future__ import annotations

from pathlib import Path
import secrets
import time
from typing import Any, Mapping

from . import batch, inbox, inbox_chunk_plan, inbox_chunk_session, inbox_core
from ..core import storage


_PROTOCOL_HINT = (
    "Вызови inbox_manage(action='apply_chunk', chunk_id=chunkId, actions=[...]). "
    "Используй коды D1../P1../U1../K1.., line (или line_start+line_end) и короткий anchor (2–4 слова из строки). "
    "Для новой проектной инициативы (вне OKR по умолчанию) добавь kind='suggest_project', "
    "для дополнительной задачи к существующему КР — kind='suggest_okr_task'."
)


def _format_prepare_response(
    chunk_id: str,
    target: Mapping[str, Any],
    window_data: Mapping[str, Any],
    *,
    owner: dict[str, Any] | None,
    directions: list[dict[str, Any]],
    projects: list[dict[str, Any]],
    people_list: list[dict[str, Any]],
    key_results: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    remaining_after = window_data["remaining_after"]
    return {
        "status": "ready",
        "chunkId": chunk_id,
        "file": {
            "path": target["path"],
            "totalLines": len(target["lines"]),
            "window": {"start": window_data["win_start"], "end": window_data["win_end"]},
            "reviewLines": window_data["window_review"],
            "remainingBefore": len(target["remaining_lines"]),
            "remainingAfter": len(remaining_after),
            "nextStart": remaining_after[0] if remaining_after else None,
        },
        **({"owner": owner} if owner else {}),
        "directions": directions,
        "projects": projects,
        "people": people_list,
        **({"keyResults": key_results} if key_results is not None else {}),
        "contextBefore": window_data["context_before"],
        "lines": window_data["window_lines"],
        "protocolHint": _PROTOCOL_HINT,
    }


def _format_apply_response(
    chunk_id: str,
    win_start: int,
    win_end: int,
    batch_result: Mapping[str, Any],
    expanded: Mapping[str, Any],
) -> dict[str, Any]:
    anchor_adjustments = expanded["anchor_adjustments"]
    anchor_mismatches = expanded["anchor_mismatches"]
    resolved_suggestions = expanded["resolved_suggestions"]
    return {
        "chunkId": chunk_id,
        "path": batch_result["path"],
        "processedPath": batch_result["processedPath"],
        "window": [win_start, win_end],
        "appliedCount": len(batch_result["applied"]),
        "triageCount": len(batch_result["triage"]),
        "contextCount": batch_result["context"],
        "applied": batch_result["applied"],
        "triage": batch_result["triage"],
        "remainingLines": batch_result.get("remainingLines", 0),
        "nextStart": batch_result.get("nextStart"),
        "fileComplete": batch_result.get("fileComplete", False),
        "check": {"status": (batch_result.get("check") or {}).get("status")},
        **({"anchorAdjustments": anchor_adjustments} if anchor_adjustments else {}),
        **({"anchorMismatches": anchor_mismatches} if anchor_mismatches else {}),
        **({"suggestions": resolved_suggestions} if resolved_suggestions else {}),
        **({"archiveIssue": batch_result["archiveIssue"]} if batch_result.get("archiveIssue") else {}),
    }


def prepare_chunk(
    root: Path | str,
    *,
    path: str | None = None,
    start_line: int | None = None,
    window_size: int = 40,
    overlap: int = 5,
    direction: str | None = None,
    include_krs: bool = True,
) -> dict[str, Any]:
    """Build a compact Local-LLM friendly prompt packet with short aliases (D/P/U/K) for one Inbox window."""
    if type(window_size) is not int or not 10 <= window_size <= 60:
        raise ValueError("Параметр window_size должен быть целым числом от 10 до 60.")
    if type(overlap) is not int or not 0 <= overlap <= 10:
        raise ValueError("Параметр overlap должен быть целым числом от 0 до 10.")
    if start_line is not None and (type(start_line) is not int or start_line < 1):
        raise ValueError("Параметр start_line должен быть положительным целым числом.")
    if type(include_krs) is not bool:
        raise ValueError("Параметр include_krs должен быть логическим значением.")

    root = Path(inbox_core.ensure_inbox_folders(root))
    with storage.vault_lock(root, write=False):
        target = inbox_chunk_session.select_target(root, path)
        if target["status"] != "ok":
            return target

        lines = target["lines"]
        total_lines = len(lines)
        remaining_lines = target["remaining_lines"]
        if not remaining_lines:
            return {
                "status": "complete",
                "path": target["path"],
                "revision": target["revision"],
                "totalLines": total_lines,
                "remainingLines": 0,
                "openQuestions": target["open_questions"],
            }

        window_data = inbox_chunk_plan.compute_window(
            lines,
            remaining_lines,
            start_line=start_line,
            window_size=window_size,
            overlap=overlap,
        )
        chunk_norm = window_data["chunk_norm"]

        directions_data, raw_projects = inbox_chunk_session.collect_directions_and_projects(root, direction)
        dir_code_by_id, session_dirs, prompt_dirs = inbox_chunk_plan.build_direction_maps(directions_data)

        selected_projects = inbox_chunk_plan.rank_projects(raw_projects, chunk_norm, limit=30)
        enriched_projects = inbox_chunk_session.enrich_selected_projects(root, selected_projects)
        proj_code_by_id, session_projects, prompt_projects = inbox_chunk_plan.build_project_maps(
            enriched_projects, dir_code_by_id,
        )

        people_records, owner_id, team_member_ids, owner_ctx = inbox_chunk_session.collect_people_context(root)
        session_people, prompt_people, compact_owner = inbox_chunk_plan.build_people_maps(
            people_records, chunk_norm, owner_id, team_member_ids, owner_ctx, limit=30,
        )

        session_krs: dict[str, dict[str, Any]] = {}
        prompt_krs: list[dict[str, Any]] | None = None
        if include_krs:
            kr_items = inbox_chunk_session.collect_active_krs(root, direction, raw_projects)
            session_krs, prompt_krs = inbox_chunk_plan.build_kr_maps(
                kr_items, dir_code_by_id, proj_code_by_id, limit=25,
            )

        chunk_id = "chk_" + secrets.token_hex(6)
        session = {
            "chunkId": chunk_id,
            "createdAt": time.time(),
            "path": target["path"],
            "revision": target["revision"],
            "window": [window_data["win_start"], window_data["win_end"]],
            "totalLines": total_lines,
            "markdown": target["is_markdown"],
            "directions": session_dirs,
            "projects": session_projects,
            "people": session_people,
            "keyResults": session_krs,
        }
        inbox_chunk_session.save_session(root, session)

        return _format_prepare_response(
            chunk_id,
            target,
            window_data,
            owner=compact_owner,
            directions=prompt_dirs,
            projects=prompt_projects,
            people_list=prompt_people,
            key_results=prompt_krs,
        )


def apply_chunk(
    root: Path | str,
    *,
    chunk_id: str,
    actions: list[dict[str, Any]],
    default_context: bool = False,
    suggestions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Resolve short aliases and coordinate+anchor links from a chunk session and apply via Batch."""
    if not isinstance(actions, list):
        raise ValueError("Параметр actions должен быть списком действий.")
    if type(default_context) is not bool:
        raise ValueError("Параметр default_context должен быть логическим значением.")
    if suggestions is not None and not isinstance(suggestions, list):
        raise ValueError("Параметр suggestions должен быть списком предложений.")

    root = Path(inbox_core.ensure_inbox_folders(root))
    session = inbox_chunk_session.load_session(root, chunk_id)
    win_start, win_end = session["window"]
    digest = str(session["revision"])

    lines = inbox_chunk_session.read_verified_lines(
        inbox.Inbox(root),
        str(session["path"]),
        digest,
        changed_incoming_msg="Входящий файл изменился после prepare_chunk. Вызовите prepare_chunk заново.",
    )
    expanded = inbox_chunk_plan.expand_chunk_plan(session, lines, actions, suggestions)

    batch_result = batch.Batch(root).apply({
        "path": session["path"],
        "revision": digest,
        "window": [win_start, win_end],
        "default_context": default_context,
        "actions": expanded["expanded_actions"],
    })
    return _format_apply_response(chunk_id, win_start, win_end, batch_result, expanded)
