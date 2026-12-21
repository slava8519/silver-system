"""HTTP adapters for the local operation journal (/api/ops/*)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
import sqlite3
from typing import Any

from ...core.api import ConflictError
from ...vault.api import (
    OpLogOutcomeUnknownError,
    OpLogStorageUnavailableError,
    OpLogVisibilityError,
    commit_draft,
    diff_draft,
    discard_draft,
    list_drafts,
    list_egress_audit,
    list_schedule_runs,
    ops_detach,
    ops_gc,
    ops_list,
    ops_recover,
    ops_show,
    ops_undo,
    resolve_draft_item,
    validate_draft,
)


def _flag_param(params: Mapping[str, str], name: str) -> bool:
    raw = params.get(name, "0")
    if raw not in ("0", "1"):
        raise ValueError("Логический параметр запроса должен принимать значение 0 или 1.")
    return raw == "1"


def _int_param(params: Mapping[str, str], name: str, default: int) -> int:
    if name not in params:
        return default
    try:
        return int(params[name])
    except ValueError as error:
        raise ValueError("Числовой параметр запроса должен быть целым числом.") from error


def _optional_int_param(params: Mapping[str, str], name: str) -> int | None:
    if name not in params or params[name] == "":
        return None
    try:
        return int(params[name])
    except ValueError as error:
        raise ValueError("Числовой параметр запроса должен быть целым числом.") from error


def _bool_field(data: Mapping[str, Any], name: str, default: bool = False) -> bool:
    if name not in data:
        return default
    value = data[name]
    if type(value) is not bool:
        raise ValueError(f"Параметр {name} должен быть логическим значением.")
    return bool(value)


def _nonempty_str(value: Any, message: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(message)
    return value.strip()


def _run_op_call(fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return fn()
    except (
        FileNotFoundError,
        OpLogVisibilityError,
        OpLogStorageUnavailableError,
        OpLogOutcomeUnknownError,
        ConflictError,
        ValueError,
    ):
        raise
    except (sqlite3.Error, OSError) as error:
        raise OpLogStorageUnavailableError(str(error)) from error
    except Exception as error:
        cls_name = type(error).__name__
        if cls_name in ("OpLogCorruptError", "OpLogIntegrityError", "OpLogPathError"):
            raise OpLogStorageUnavailableError(str(error)) from error
        if cls_name == "OpLogBindingError":
            raise ConflictError(str(error)) from error
        raise


def _drafts_get(root: Path, path: str, params: Mapping[str, str], *, session_scope: str) -> tuple[int, dict[str, Any]] | None:
    if path == "/api/drafts":
        if params.keys() - {"status", "kind", "limit", "offset", "lang"}:
            raise ValueError("Проверьте параметры списка черновиков.")
        limit = _int_param(params, "limit", 20)
        offset = _int_param(params, "offset", 0)
        status = params.get("status") or None
        kind = params.get("kind") or None
        result = _run_op_call(
            lambda: list_drafts(root, status=status, kind=kind, limit=limit, offset=offset, personal=True)
        )
        return 200, result
    if path == "/api/drafts/diff":
        if params.keys() - {"draftId", "generation", "limit", "offset", "diffLimit", "diffOffset", "lang"}:
            raise ValueError("Проверьте параметры сравнения черновика.")
        draft_id = _nonempty_str(params.get("draftId"), "Укажите идентификатор черновика draftId.")
        generation = _optional_int_param(params, "generation")
        limit = _int_param(params, "limit", 20)
        offset = _int_param(params, "offset", 0)
        diff_limit = _int_param(params, "diffLimit", 16384)
        diff_offset = _int_param(params, "diffOffset", 0)
        result = _run_op_call(
            lambda: diff_draft(
                root,
                draft_id,
                generation=generation,
                limit=limit,
                offset=offset,
                diff_limit=diff_limit,
                diff_offset=diff_offset,
                personal=True,
                session_scope=session_scope,
            )
        )
        return 200, result
    return None


def _drafts_post(root: Path, path: str, data: Mapping[str, Any], *, session_scope: str) -> tuple[int, dict[str, Any]] | None:
    if path == "/api/drafts/validate":
        if data.keys() - {"draftId", "generation", "persist"}:
            raise ValueError("Проверьте поля проверки черновика.")
        draft_id = _nonempty_str(data.get("draftId"), "Укажите идентификатор черновика draftId.")
        generation = data.get("generation")
        if generation is not None and type(generation) is not int:
            raise ValueError("Параметр generation должен быть целым числом.")
        persist = _bool_field(data, "persist", True)
        result = _run_op_call(
            lambda: validate_draft(root, draft_id, generation, persist=persist, session_scope=session_scope, personal=True)
        )
        return 200, result
    if path == "/api/drafts/commit":
        if data.keys() - {"draftId", "reviewRevision", "requestId"}:
            raise ValueError("Проверьте поля применения черновика.")
        draft_id = _nonempty_str(data.get("draftId"), "Укажите идентификатор черновика draftId.")
        review_rev = _nonempty_str(data.get("reviewRevision"), "Укажите корректный reviewRevision.")
        req_id = _nonempty_str(data.get("requestId"), "Для применения черновика требуется непустой requestId.")
        result = _run_op_call(
            lambda: commit_draft(
                root,
                draft_id,
                review_revision=review_rev,
                request_id=req_id,
                owner_session=session_scope or None,
                interactive_confirmed=bool(session_scope),
                interface="web",
                actor="manual",
            )
        )
        status_code = 202 if result.get("appliedPendingHistory") or result.get("status") == "applied_pending_history" else 200
        return status_code, result
    if path == "/api/drafts/discard":
        if data.keys() - {"draftId", "reviewRevision", "reason"}:
            raise ValueError("Проверьте поля отклонения черновика.")
        draft_id = _nonempty_str(data.get("draftId"), "Укажите идентификатор черновика draftId.")
        review_rev = _nonempty_str(data.get("reviewRevision"), "Укажите корректный reviewRevision.")
        raw_reason = data.get("reason", "")
        if raw_reason is None:
            raw_reason = ""
        if not isinstance(raw_reason, str):
            raise ValueError("Параметр reason должен быть строкой.")
        result = _run_op_call(
            lambda: discard_draft(
                root,
                draft_id,
                review_revision=review_rev,
                reason=raw_reason,
                owner_session=session_scope or None,
                interface="web",
                actor="manual",
            )
        )
        return 200, result
    if path == "/api/drafts/resolve-item":
        if data.keys() - {"draftId", "itemId", "status", "resolution"}:
            raise ValueError("Проверьте поля решения по пункту черновика.")
        draft_id = _nonempty_str(data.get("draftId"), "Укажите идентификатор черновика draftId.")
        item_id = _nonempty_str(data.get("itemId"), "Укажите идентификатор пункта itemId.")
        status = data.get("status", "resolved")
        if not isinstance(status, str):
            raise ValueError("Параметр status должен быть строкой.")
        resolution = data.get("resolution")
        if resolution is not None and not isinstance(resolution, Mapping):
            raise ValueError("Параметр resolution должен быть объектом.")
        result = _run_op_call(
            lambda: resolve_draft_item(root, draft_id, item_id, status=status, resolution=resolution)
        )
        return 200, result
    return None


def ops_get(root: Path, path: str, params: Mapping[str, str], *, session_scope: str = "") -> tuple[int, dict[str, Any]] | None:
    """Handle GET /api/ops*, and /api/drafts*."""
    draft_res = _drafts_get(root, path, params, session_scope=session_scope)
    if draft_res is not None:
        return draft_res
    if path == "/api/ops":
        if params.keys() - {"limit", "offset", "status", "personal", "lang"}:
            raise ValueError("Проверьте параметры запроса журнала операций.")
        limit = _int_param(params, "limit", 20)
        offset = _int_param(params, "offset", 0)
        status = params.get("status") or None
        personal = _flag_param(params, "personal")
        result = _run_op_call(lambda: ops_list(root, personal=personal, limit=limit, offset=offset, status=status))
        return 200, result
    if path == "/api/ops/show":
        if params.keys() - {"opId", "diff", "limit", "offset", "personal", "lang"}:
            raise ValueError("Проверьте параметры просмотра операции.")
        op_id = _nonempty_str(params.get("opId"), "Укажите идентификатор операции opId.")
        diff = _flag_param(params, "diff")
        personal = _flag_param(params, "personal")
        limit = _int_param(params, "limit", 16384)
        offset = _int_param(params, "offset", 0)
        result = _run_op_call(
            lambda: ops_show(root, op_id, personal=personal, diff=diff, limit=limit, offset=offset)
        )
        return 200, result
    if path == "/api/ops/schedule-runs":
        if params.keys() - {"job", "status", "limit", "offset", "lang"}:
            raise ValueError("Проверьте параметры запроса запусков расписания.")
        limit = _int_param(params, "limit", 20)
        offset = _int_param(params, "offset", 0)
        job = params.get("job") or None
        status = params.get("status") or None
        result = _run_op_call(
            lambda: list_schedule_runs(root, job=job, status=status, limit=limit, offset=offset)
        )
        return 200, result
    if path == "/api/ops/egress-audit":
        if params.keys() - {"limit", "offset", "lang"}:
            raise ValueError("Проверьте параметры запроса аудита передачи данных.")
        limit = _int_param(params, "limit", 20)
        offset = _int_param(params, "offset", 0)
        result = _run_op_call(lambda: list_egress_audit(root, limit=limit, offset=offset))
        return 200, result
    return None


def ops_post(root: Path, path: str, data: Mapping[str, Any], *, session_scope: str = "") -> tuple[int, dict[str, Any]] | None:
    """Handle POST /api/ops/* and /api/drafts/*."""
    draft_res = _drafts_post(root, path, data, session_scope=session_scope)
    if draft_res is not None:
        return draft_res
    if path == "/api/ops/undo":
        if data.keys() - {"opId", "applyRevision", "requestId"}:
            raise ValueError("Проверьте поля запроса отмены операции.")
        op_id = _nonempty_str(data.get("opId"), "Укажите идентификатор операции opId.")
        apply_rev = data.get("applyRevision")
        req_id = data.get("requestId")
        if apply_rev is not None:
            apply_rev = _nonempty_str(apply_rev, "Укажите корректный applyRevision.")
            req_id = _nonempty_str(req_id, "Для применения отмены требуется непустой requestId.")
        result = _run_op_call(
            lambda: ops_undo(
                root,
                op_id,
                apply_revision=apply_rev,
                request_id=req_id,
                personal=True,
                interface="web",
                actor="manual",
                owner_confirmed=True,
            )
        )
        status_code = 202 if result.get("appliedPendingHistory") or result.get("status") == "applied_pending_history" else 200
        return status_code, result

    if path == "/api/ops/recover":
        if data.keys() - {"apply", "resolution", "incidentId", "previewRevision", "opId"}:
            raise ValueError("Проверьте поля запроса восстановления журнала.")
        apply = _bool_field(data, "apply", False)
        resolution = data.get("resolution")
        incident_id = data.get("incidentId")
        preview_rev = data.get("previewRevision")
        raw_op_id = data.get("opId")
        if resolution is not None:
            if resolution != "keep_current":
                raise ValueError("Для ручного разрешения поддерживается только resolution='keep_current'.")
            incident_id = _nonempty_str(incident_id, "Для keep_current укажите непустой incidentId.")
            preview_rev = _nonempty_str(preview_rev, "Для keep_current укажите previewRevision.")
        target_op_id = _nonempty_str(raw_op_id, "Укажите корректный opId.") if raw_op_id is not None else None
        result = _run_op_call(
            lambda: ops_recover(
                root,
                apply=apply,
                resolution=resolution,
                incident_id=incident_id,
                preview_revision=preview_rev,
                op_id=target_op_id,
                personal=True,
            )
        )
        return 200, result

    if path == "/api/ops/detach":
        if data.keys() - {"apply"}:
            raise ValueError("Проверьте поля запроса отсоединения журнала.")
        apply = _bool_field(data, "apply", False)
        return 200, _run_op_call(lambda: ops_detach(root, apply=apply))

    if path == "/api/ops/gc":
        if data.keys() - {"applyRevision", "keepDays", "keepCount"}:
            raise ValueError("Проверьте поля запроса очистки журнала.")
        apply_rev = data.get("applyRevision")
        if apply_rev is not None:
            apply_rev = _nonempty_str(apply_rev, "Укажите корректный applyRevision.")
        keep_days = data.get("keepDays", 30)
        keep_count = data.get("keepCount", 200)
        if type(keep_days) is not int or type(keep_count) is not int:
            raise ValueError("Параметры keepDays и keepCount должны быть целыми числами.")
        return 200, _run_op_call(
            lambda: ops_gc(root, apply_revision=apply_rev, keep_days=keep_days, keep_count=keep_count)
        )

    return None
