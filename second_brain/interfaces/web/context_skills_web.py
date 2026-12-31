"""HTTP adapter for situational context skills under /api/personalization/context/*."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
from pathlib import Path
from typing import Any, Protocol

from ...vault import api as vault_api
from . import web_language


class _ContextPanel(Protocol):
    def issue_context_token(
        self,
        digest: bytes,
        reserved_ids: Mapping[str, str],
        target_fp: str | None,
    ) -> str: ...

    def consume_context_token(
        self,
        token: str,
        digest: bytes,
    ) -> tuple[dict[str, str], str | None]: ...

    def clear_context_tokens(self) -> None: ...


SHARED_ERROR_STATUS: dict[str, int] = {
    "disabled": 403,
    "stale_revision": 409,
    "review_required": 409,
    "conflict": 409,
    "needs_review": 409,
    "queue_full": 409,
    "damaged": 409,
    "invalid_fields": 400,
    "invalid_scope": 400,
    "invalid_transition": 400,
    "missing": 400,
    "gone": 400,
}

_ERROR_STATUS: dict[str, int] = {
    **SHARED_ERROR_STATUS,
    "incompatible": 409,
    "invalid_decisions": 400,
    "over_budget": 400,
    "ambiguous": 400,
}

_ERROR_MESSAGES: dict[str, str] = {
    "disabled": "Ситуативные навыки отключены для этого запроса или режима.",
    "stale_revision": "Состояние ситуативных навыков изменилось. Обновите страницу и повторите просмотр.",
    "review_required": "Требуется свежий предпросмотр перед применением изменения.",
    "conflict": "Конфликт идентификатора или квитанции ситуативного навыка.",
    "needs_review": "Карточка или связь требует сверки после внешней правки или смены области.",
    "incompatible": "Формат карточки ситуативного навыка несовместим с текущей версией.",
    "queue_full": "Достигнут предел открытых предложений или квитанций ситуативных навыков.",
    "damaged": "Реестр ситуативных навыков повреждён. Запустите диагностику хранилища.",
    "invalid_fields": "Проверьте поля запроса ситуативных навыков.",
    "invalid_decisions": "Укажите корректные оценки для всех условий с режимом when.",
    "invalid_scope": "Не удалось подтвердить целевой объект или его родительскую цепочку.",
    "invalid_transition": "Запрошенный переход статуса недопустим для текущей записи.",
    "missing": "Запрошенная карточка или версия ситуативного навыка не найдена.",
    "gone": "Выбранный снимок версии или запрос больше недоступен.",
    "over_budget": "Превышен допустимый размер выборки ситуативных навыков.",
    "ambiguous": "Найдено несколько совпадающих записей; выберите нужную по ID.",
}

_DETAIL_KEYS = frozenset({"id", "version"})
_PROPOSAL_KEYS = frozenset({"offset", "limit"})
_PREVIEW_KEYS = frozenset({"payload", "revision"})
_APPLY_KEYS = frozenset({"payload", "revision", "token"})
_PACKS_KEYS = frozenset({"lang"})
_CONTEXT_ROUTES = frozenset({"view", "detail", "proposals", "candidates", "resolve", "preview", "apply", "packs"})


def _has_cyrillic(text: str) -> bool:
    return any("А" <= ch <= "я" or ch in "Ёё" for ch in text)


def token_digest(
    root: Path,
    payload: Mapping[str, Any],
    revision: str,
    *,
    domain: str = "",
) -> bytes:
    """Compute SHA-256 token digest bound to vault path/inode, domain, payload, and revision."""
    stat = root.stat()
    parts: list[Any] = [str(root), stat.st_dev, stat.st_ino, payload, revision]
    if domain:
        parts.insert(0, domain)
    body = json.dumps(parts, sort_keys=True, allow_nan=False, ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).digest()


def format_error_payload(
    code: str,
    messages: Mapping[str, str],
    message: str | None = None,
) -> dict[str, Any]:
    """Build standard web error JSON envelope with code, error, and localized message."""
    return {"error": code, "code": code, "message": message or messages[code]}


def parse_preview_envelope(
    data: Mapping[str, Any],
    *,
    allowed_actions: frozenset[str] | None = None,
) -> tuple[dict[str, Any], str]:
    """Validate a personalization preview request envelope ({payload, revision})."""
    if set(data.keys()) != _PREVIEW_KEYS:
        raise ValueError("invalid_fields")
    payload, revision = data["payload"], data["revision"]
    if not isinstance(payload, dict) or not isinstance(revision, str):
        raise ValueError("invalid_fields")
    if allowed_actions is not None and payload.get("action") not in allowed_actions:
        raise ValueError("invalid_fields")
    return payload, revision


def parse_apply_envelope(
    data: Mapping[str, Any],
    *,
    allowed_actions: frozenset[str] | None = None,
) -> tuple[dict[str, Any], str, str]:
    """Validate a personalization apply request envelope ({payload, revision, token})."""
    if set(data.keys()) != _APPLY_KEYS:
        raise ValueError("invalid_fields")
    payload, revision, token = data["payload"], data["revision"], data["token"]
    if not isinstance(payload, dict) or not isinstance(revision, str):
        raise ValueError("invalid_fields")
    if allowed_actions is not None and payload.get("action") not in allowed_actions:
        raise ValueError("invalid_fields")
    if not isinstance(token, str):
        raise ValueError("review_required")
    return payload, revision, token


def _error_payload(code: str, message: str | None = None) -> dict[str, Any]:
    return format_error_payload(code, _ERROR_MESSAGES, message)


def _dispatch_context_route(
    panel: _ContextPanel,
    root: Path,
    route: str,
    data: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    if route == "view":
        res = vault_api.context_owner_view(root, data or None)
        issues = set(res.get("issues", ()))
        if "context.damaged" in issues:
            raise ValueError("damaged")
        if "context.incompatible" in issues and not res.get("items"):
            raise ValueError("incompatible")
        return 200, res
    if route == "detail":
        if "id" not in data or (set(data.keys()) - _DETAIL_KEYS):
            raise ValueError("invalid_fields")
        rec_id = data["id"]
        version = data.get("version")
        if not isinstance(rec_id, str):
            raise ValueError("invalid_fields")
        if version is not None and (type(version) is not int or version < 1):
            raise ValueError("invalid_fields")
        return 200, vault_api.context_owner_detail(root, rec_id, version=version)
    if route == "proposals":
        if set(data.keys()) - _PROPOSAL_KEYS:
            raise ValueError("invalid_fields")
        res = vault_api.context_owner_proposals(root, data or None)
        issues = set(res.get("issues", ()))
        if res.get("fatal"):
            raise ValueError(
                "incompatible"
                if "context.incompatible" in issues
                and not (issues & {"context.damaged", "context.missing_pair", "context.unpaired"})
                else "damaged"
            )
        if "context.damaged" in issues:
            raise ValueError("damaged")
        if "context.incompatible" in issues and not res.get("items"):
            raise ValueError("incompatible")
        return 200, res
    if route in ("candidates", "resolve"):
        sel = vault_api.context_candidates(root, data) if route == "candidates" else vault_api.context_resolve(root, data)
        sel_status = str(sel.get("status", ""))
        if sel_status in ("disabled", "over_budget", "damaged", "incompatible", "needs_review", "invalid_scope", "stale_revision"):
            return _ERROR_STATUS[sel_status], {**sel, **_error_payload(sel_status)}
        return 200, sel
    if route == "preview":
        payload, revision = parse_preview_envelope(data)
        preview_res = vault_api.context_owner_preview(root, payload, revision)
        digest = token_digest(root, payload, revision, domain="context")
        reserved_ids = preview_res.get("reservedIds") or {}
        target_fp = preview_res.get("targetFingerprint")
        token = panel.issue_context_token(digest, reserved_ids, target_fp)
        out = {k: v for k, v in preview_res.items() if k not in ("reservedIds", "targetFingerprint")}
        out["token"] = token
        return 200, out
    if route == "apply":
        payload, revision, token = parse_apply_envelope(data)
        digest = token_digest(root, payload, revision, domain="context")
        reserved_ids, target_fp = panel.consume_context_token(token, digest)
        result = vault_api.context_owner_apply(
            root,
            payload,
            revision,
            reserved_ids=reserved_ids,
            expected_target_fp=target_fp,
        )
        if result.get("changed", True):
            panel.clear_context_tokens()
        return 200, result
    if route == "packs":
        if set(data.keys()) - _PACKS_KEYS:
            raise ValueError("invalid_fields")
        lang = data.get("lang")
        if lang is not None and lang not in web_language.LANGUAGES:
            raise ValueError("invalid_fields")
        return 200, vault_api.context_starter_packs(root, language=lang)
    raise ValueError("invalid_fields")


def handle_context_request(
    panel: _ContextPanel,
    root: Path,
    route: str,
    data: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """Dispatch /api/personalization/context/<route> and map closed error codes to HTTP statuses."""
    if route not in _CONTEXT_ROUTES:
        return 400, _error_payload("invalid_fields", "Маршрут ситуативных навыков не найден.")
    try:
        return _dispatch_context_route(panel, root, route, data)
    except vault_api.ContextScopeError as exc:
        code = exc.code if exc.code in _ERROR_STATUS else "invalid_scope"
        raw_msg = str(exc)
        msg = raw_msg if _has_cyrillic(raw_msg) else _ERROR_MESSAGES[code]
        return _ERROR_STATUS[code], _error_payload(code, msg)
    except vault_api.ConflictError:
        return 409, _error_payload("conflict")
    except ValueError as exc:
        raw_code = str(exc)
        code = raw_code if raw_code in _ERROR_STATUS else "invalid_fields"
        return _ERROR_STATUS[code], _error_payload(code)
