"""Local-LLM friendly windowed Inbox triage: prepare_chunk -> apply_chunk."""

from __future__ import annotations

from pathlib import Path
import secrets
import time
from typing import Any, Mapping

from . import batch, inbox, inbox_chunk_budget, inbox_chunk_plan, inbox_chunk_session, inbox_core
from .receipt_visibility import response_mask
from ..core import storage


DEFAULT_WINDOW_SIZE = 40
MIN_INBOX_BUDGET = 1000
# Size the structured packet, leaving room for MCP's additional text copy and JSON escaping.
MAX_INBOX_BUDGET = 1024 * 1024


_PROTOCOL_HINT = (
    "Вызови inbox_manage(action='apply_chunk', chunk_id=chunkId, actions=[...]). "
    "Используй коды D1../P1../U1../K1.., line (или line_start+line_end) и короткий anchor (2–4 слова из строки). "
    "Для новой проектной инициативы (вне OKR по умолчанию) добавь kind='suggest_project', "
    "для дополнительной задачи к существующему КР — kind='suggest_okr_task'."
)
_REUSE_HINT = (
    "Справочник D1../P1../U1../K1.. переиспользован из предыдущего окна (см. catalogChunkId и catalogDelta). "
    "Вызови inbox_manage(action='apply_chunk', chunk_id=chunkId, actions=[...])."
)


def _format_prepare_response(
    chunk_id: str,
    target: Mapping[str, Any],
    window_data: Mapping[str, Any],
    *,
    owner: dict[str, Any] | None,
    directions: list[dict[str, Any]] | None,
    projects: list[dict[str, Any]] | None,
    people_list: list[dict[str, Any]] | None,
    key_results: list[dict[str, Any]] | None,
    catalog_reused: bool = False,
    catalog_chunk_id: str | None = None,
    catalog_delta: Mapping[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    remaining_after = window_data["remaining_after"]
    win_end = int(window_data["win_end"])
    next_after = next((n for n in remaining_after if n > win_end), None)
    out: dict[str, Any] = {
        "status": "ready",
        "chunkId": chunk_id,
        "file": {
            "path": target["path"],
            "totalLines": len(target["lines"]),
            "window": {"start": window_data["win_start"], "end": win_end},
            "reviewLines": window_data["window_review"],
            "remainingBefore": len(target["remaining_lines"]),
            "remainingAfter": len(remaining_after),
            "nextStart": next_after if next_after is not None else (remaining_after[0] if remaining_after else None),
        },
    }
    if catalog_reused:
        out["catalogReused"] = True
        if catalog_chunk_id:
            out["catalogChunkId"] = catalog_chunk_id
        if catalog_delta:
            out["catalogDelta"] = dict(catalog_delta)
    else:
        if owner:
            out["owner"] = owner
        if directions is not None:
            out["directions"] = directions
        if projects is not None:
            out["projects"] = projects
        if people_list is not None:
            out["people"] = people_list
        if key_results is not None:
            out["keyResults"] = key_results
    out["contextBefore"] = window_data["context_before"]
    out["lines"] = window_data["window_lines"]
    out["protocolHint"] = _REUSE_HINT if catalog_reused else _PROTOCOL_HINT
    return out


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
        "source": batch_result["source"],
        "processedPath": batch_result["processedPath"],
        "window": [win_start, win_end],
        "appliedCount": len(batch_result["applied"]),
        **({"sync": batch_result["sync"]} if "sync" in batch_result else {}),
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


def _normalize_include_catalog(value: Any) -> str:
    if value is True or value == "full":
        return "full"
    if value is False or value == "none":
        return "none"
    if value == "auto":
        return "auto"
    raise ValueError("Параметр include_catalog должен быть 'auto', true или false.")


def _collect_fresh_catalog(
    root: Path,
    *,
    direction: str | None,
    include_krs: bool,
    chunk_norm: str,
) -> dict[str, Any]:
    directions_data, raw_projects = inbox_chunk_session.collect_directions_and_projects(root, direction)
    dir_code_by_id, session_dirs, prompt_dirs = inbox_chunk_plan.build_direction_maps(directions_data)

    mentioned_proj_ids = {
        str(p_rec["id"])
        for _, p_rec in raw_projects
        if inbox_chunk_plan.text_mentions(chunk_norm, [str(p_rec["title"]), *(p_rec.get("aliases") or ())])
    }
    selected_projects = inbox_chunk_plan.rank_projects(raw_projects, chunk_norm, limit=30)
    enriched_projects = inbox_chunk_session.enrich_selected_projects(root, selected_projects)
    proj_code_by_id, session_projects, prompt_projects = inbox_chunk_plan.build_project_maps(
        enriched_projects, dir_code_by_id,
    )

    people_records, owner_id, team_member_ids, owner_ctx, unit_by_person = (
        inbox_chunk_session.collect_people_context(root)
    )
    mentioned_person_ids = {
        str(p_rec["id"])
        for p_rec in people_records
        if inbox_chunk_plan.text_mentions(chunk_norm, [str(p_rec["title"]), *(p_rec.get("aliases") or ())])
    }
    session_people, prompt_people, compact_owner = inbox_chunk_plan.build_people_maps(
        people_records,
        chunk_norm,
        owner_id,
        team_member_ids,
        owner_ctx,
        unit_by_person=unit_by_person,
        limit=30,
    )

    session_krs: dict[str, dict[str, Any]] = {}
    prompt_krs: list[dict[str, Any]] | None = None
    if include_krs:
        kr_items = inbox_chunk_session.collect_active_krs(root, direction, raw_projects)
        session_krs, prompt_krs = inbox_chunk_plan.build_kr_maps(
            kr_items, dir_code_by_id, proj_code_by_id, limit=25,
        )

    return {
        "session_dirs": session_dirs,
        "prompt_dirs": prompt_dirs,
        "session_projects": session_projects,
        "prompt_projects": prompt_projects,
        "session_people": session_people,
        "prompt_people": prompt_people,
        "compact_owner": compact_owner,
        "session_krs": session_krs,
        "prompt_krs": prompt_krs,
        "mentioned_proj_ids": mentioned_proj_ids,
        "mentioned_person_ids": mentioned_person_ids,
    }


def _build_chunk_response(
    chunk_id: str,
    target: Mapping[str, Any],
    window_data: dict[str, Any],
    cat: Mapping[str, Any],
    prev: Mapping[str, Any] | None,
    *,
    catalog_mode: str,
    max_chars: int | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if prev is not None:
        prompt_proj_by_id = {
            str(cat["session_projects"][p["code"]]["id"]): p for p in cat["prompt_projects"]
        }
        prompt_people_by_id = {
            str(cat["session_people"][u["code"]]["id"]): u for u in cat["prompt_people"]
        }
        session_dirs, session_projects, session_people, session_krs, catalog_delta = (
            inbox_chunk_budget.reuse_catalog(
                prev,
                fresh_dirs=cat["session_dirs"],
                fresh_projects=cat["session_projects"],
                fresh_people=cat["session_people"],
                fresh_krs=cat["session_krs"],
                prompt_projects_by_id=prompt_proj_by_id,
                prompt_people_by_id=prompt_people_by_id,
                mentioned_project_ids=cat["mentioned_proj_ids"],
                mentioned_person_ids=cat["mentioned_person_ids"],
            )
        )
        response = _format_prepare_response(
            chunk_id,
            target,
            window_data,
            owner=None,
            directions=None,
            projects=None,
            people_list=None,
            key_results=None,
            catalog_reused=True,
            catalog_chunk_id=str(prev["chunkId"]),
            catalog_delta=catalog_delta,
        )
    else:
        session_dirs = cat["session_dirs"]
        session_projects = cat["session_projects"]
        session_people = cat["session_people"]
        session_krs = cat["session_krs"]
        omit_cat = catalog_mode == "none"
        response = _format_prepare_response(
            chunk_id,
            target,
            window_data,
            owner=None if omit_cat else cat["compact_owner"],
            directions=None if omit_cat else cat["prompt_dirs"],
            projects=None if omit_cat else cat["prompt_projects"],
            people_list=None if omit_cat else cat["prompt_people"],
            key_results=None if omit_cat else cat["prompt_krs"],
            catalog_reused=omit_cat,
        )
        if max_chars is not None and not omit_cat:
            mentioned_proj_codes = {
                code for code, item in session_projects.items() if str(item["id"]) in cat["mentioned_proj_ids"]
            }
            mentioned_person_codes = {
                code for code, item in session_people.items() if str(item["id"]) in cat["mentioned_person_ids"]
            }
            inbox_chunk_budget.shrink_catalog_for_budget(
                response,
                max_chars=max_chars,
                mentioned_proj_codes=mentioned_proj_codes,
                mentioned_person_codes=mentioned_person_codes,
            )
            emitted_p = {p["code"] for p in response.get("projects") or ()}
            emitted_u = {u["code"] for u in response.get("people") or ()}
            session_projects = {c: v for c, v in session_projects.items() if c in emitted_p}
            session_people = {c: v for c, v in session_people.items() if c in emitted_u}

    catalog_maps = {
        "directions": session_dirs,
        "projects": session_projects,
        "people": session_people,
        "keyResults": session_krs,
    }
    return response, catalog_maps


def prepare_chunk(
    root: Path | str,
    *,
    path: str | None = None,
    start_line: int | None = None,
    window_size: int = DEFAULT_WINDOW_SIZE,
    overlap: int = 5,
    direction: str | None = None,
    include_krs: bool = True,
    include_catalog: str | bool = "auto",
    max_chars: int | None = None,
) -> dict[str, Any]:
    """Build a compact Local-LLM friendly prompt packet with short aliases (D/P/U/K) for one Inbox window."""
    if type(window_size) is not int or window_size < 1:
        raise ValueError("Параметр window_size должен быть положительным целым числом.")
    if type(overlap) is not int or not 0 <= overlap <= 10:
        raise ValueError("Параметр overlap должен быть целым числом от 0 до 10.")
    if start_line is not None and (type(start_line) is not int or start_line < 1):
        raise ValueError("Параметр start_line должен быть положительным целым числом.")
    if type(include_krs) is not bool:
        raise ValueError("Параметр include_krs должен быть логическим значением.")
    if max_chars is not None and (type(max_chars) is not int or not MIN_INBOX_BUDGET <= max_chars <= MAX_INBOX_BUDGET):
        raise ValueError(f"Параметр max_chars должен быть целым числом от {MIN_INBOX_BUDGET} до {MAX_INBOX_BUDGET}.")
    catalog_mode = _normalize_include_catalog(include_catalog)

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
            max_bytes=max_chars,
        )
        cat = _collect_fresh_catalog(
            root,
            direction=direction,
            include_krs=include_krs,
            chunk_norm=window_data["chunk_norm"],
        )
        prev = (
            inbox_chunk_session.find_reusable_session(
                root,
                str(target["path"]),
                str(target["revision"]),
                direction=direction,
                include_krs=include_krs,
            )
            if catalog_mode in ("auto", "none")
            else None
        )
        chunk_id = "chk_" + secrets.token_hex(6)
        response, catalog_maps = _build_chunk_response(
            chunk_id,
            target,
            window_data,
            cat,
            prev,
            catalog_mode=catalog_mode,
            max_chars=max_chars,
        )
        if max_chars is not None:
            inbox_chunk_budget.fit_window_to_budget(
                response,
                window_data,
                remaining_lines,
                max_chars=max_chars,
            )

        session = {
            "chunkId": chunk_id,
            "createdAt": time.time(),
            "path": target["path"],
            "revision": target["revision"],
            "directionFilter": direction,
            "includeKrs": include_krs,
            "window": [window_data["win_start"], window_data["win_end"]],
            "partialLine": next((row["n"] for row in response["lines"] if row.get("nextColumn")), None),
            "totalLines": total_lines,
            "markdown": target["is_markdown"],
            **catalog_maps,
        }
        inbox_chunk_session.save_session(root, session)
        return response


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
    # Older sessions did not persist the cursor. Never auto-complete an
    # unverified final row, including a partial row after a gap.
    partial = session.get("partialLine", win_end)
    if partial is not None and not any(action.get("line") == partial for action in expanded["expanded_actions"]):
        if "partialLine" not in session:
            raise ValueError("Старое окно без сведений о конце строки. Повторите prepare_chunk.")
        raise ValueError(
            f"Строка {partial} показана не полностью. Дочитайте её через read с start={partial}, "
            "column=nextColumn и limit=1, затем задайте явное действие для строки или запросите полное окно."
        )

    batch_result = batch.Batch(root).apply({
        "path": session["path"],
        "revision": digest,
        "window": [win_start, win_end],
        "default_context": default_context,
        "actions": expanded["expanded_actions"],
    })
    if expanded["resolved_suggestions"] or expanded["anchor_mismatches"]:
        protected = response_mask(root, digest)
        for key in ("resolved_suggestions", "anchor_mismatches"):
            expanded[key] = [item for item in expanded[key] if protected is not None and item["line"] not in protected]
    return _format_apply_response(chunk_id, win_start, win_end, batch_result, expanded)
