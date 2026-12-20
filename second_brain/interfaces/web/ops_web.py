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
    ops_detach,
    ops_gc,
    ops_list,
    ops_recover,
    ops_show,
    ops_undo,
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


def ops_get(root: Path, path: str, params: Mapping[str, str]) -> tuple[int, dict[str, Any]] | None:
    """Handle GET /api/ops and GET /api/ops/show."""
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
    return None


def ops_post(root: Path, path: str, data: Mapping[str, Any]) -> tuple[int, dict[str, Any]] | None:
    """Handle POST /api/ops/undo, /recover, /detach, and /gc."""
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
