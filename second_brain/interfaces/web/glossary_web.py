"""HTTP adapter for glossary operations under /api/glossary/*."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
from pathlib import Path
from typing import Any, Protocol, cast

from ...core.api import ConflictError
from ...vault import api as vault_api


class _GlossaryPanel(Protocol):
    def issue_glossary_token(self, digest: bytes) -> str: ...

    def consume_glossary_token(self, token: str, digest: bytes) -> None: ...

    def clear_glossary_tokens(self) -> None: ...


_ERROR_STATUS: dict[str, int] = {
    "disabled": 403,
    "gone": 400,
    "missing": 400,
    "invalid_fields": 400,
    "invalid_scope": 400,
    "invalid_transition": 400,
    "stale_revision": 409,
    "review_required": 409,
    "alias_exists": 409,
    "duplicate": 409,
    "needs_review": 409,
    "broken_scope": 409,
    "damaged": 409,
    "queue_full": 409,
    "conflict": 409,
}

_ERROR_MESSAGES: dict[str, str] = {
    "disabled": "Словарь отключён для этого запроса или режима.",
    "gone": "Запрошенная запись или квитанция словаря больше недоступна.",
    "missing": "Запрошенный термин или квитанция словаря не найдены.",
    "invalid_fields": "Проверьте поля запроса словаря.",
    "invalid_scope": "Указанная область словаря не найдена или недоступна.",
    "invalid_transition": "Запрошенное действие недопустимо для текущего статуса термина.",
    "stale_revision": "Состояние словаря изменилось. Обновите страницу и повторите просмотр.",
    "review_required": "Требуется свежий предпросмотр перед применением изменения.",
    "alias_exists": "Такой алиас или термин уже используется в выбранной области.",
    "duplicate": "Термин с таким каноническим именем уже есть в выбранной области.",
    "needs_review": "Карточка термина была изменена вручную и требует сверки перед изменением.",
    "broken_scope": "Связанное направление или проект в архиве; сначала уточните область или архивируйте термин.",
    "damaged": "Реестр словаря повреждён. Запустите диагностику хранилища.",
    "queue_full": "Достигнут предел открытых предложений словаря.",
    "conflict": "Конфликт идентификатора или квитанции словаря.",
}

_GLOSSARY_ROUTES = frozenset({"view", "proposals", "lookup", "preview", "apply"})
_OWNER_ACTIONS = frozenset({"save", "accept", "merge_alias", "archive", "restore", "reconcile", "forget", "configure"})
_VIEW_KEYS = frozenset({"id", "query", "scope", "scopeId", "status", "offset", "limit"})
_PROPOSAL_KEYS = frozenset({"offset", "limit"})
_LOOKUP_KEYS = frozenset({"terms", "term", "directionId", "projectId", "includeProposed"})
_PREVIEW_KEYS = frozenset({"payload", "revision"})
_APPLY_KEYS = frozenset({"payload", "revision", "token"})


def _call_vault_glossary(fn_name: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    fn = getattr(vault_api, fn_name)
    return cast("dict[str, Any]", fn(*args, **kwargs))


def _token_digest(root: Path, payload: Mapping[str, Any], revision: str) -> bytes:
    stat = root.stat()
    body = json.dumps(
        [str(root), stat.st_dev, stat.st_ino, payload, revision],
        sort_keys=True,
        allow_nan=False,
        ensure_ascii=False,
    )
    return hashlib.sha256(body.encode("utf-8")).digest()


def _error_payload(code: str, message: str | None = None) -> dict[str, Any]:
    return {"error": code, "code": code, "message": message or _ERROR_MESSAGES[code]}


def _normalize_lookup_payload(data: dict[str, Any]) -> dict[str, Any]:
    if set(data.keys()) - _LOOKUP_KEYS:
        raise ValueError("invalid_fields")
    has_terms = "terms" in data
    has_term = "term" in data
    if has_terms == has_term:
        raise ValueError("invalid_fields")
    payload = dict(data)
    if has_term:
        term = payload.pop("term")
        if not isinstance(term, str):
            raise ValueError("invalid_fields")
        payload["terms"] = [term]
    return payload


def _issue_codes(raw_issues: Any) -> set[str]:
    codes: set[str] = set()
    if not isinstance(raw_issues, (list, tuple)):
        return codes
    for item in raw_issues:
        if isinstance(item, str):
            codes.add(item)
        elif isinstance(item, dict) and isinstance(item.get("code"), str):
            codes.add(item["code"])
    return codes


def _dispatch_glossary_route(
    panel: _GlossaryPanel,
    root: Path,
    route: str,
    data: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    if route == "view":
        if set(data.keys()) - _VIEW_KEYS:
            raise ValueError("invalid_fields")
        res = _call_vault_glossary("glossary_owner_view", root, data or None)
        if "glossary.damaged" in _issue_codes(res.get("issues")):
            raise ValueError("damaged")
        return 200, res
    if route == "proposals":
        if set(data.keys()) - _PROPOSAL_KEYS:
            raise ValueError("invalid_fields")
        res = _call_vault_glossary("glossary_owner_proposals", root, data or None)
        if res.get("fatal") or "glossary.damaged" in _issue_codes(res.get("issues")):
            raise ValueError("damaged")
        return 200, res
    if route == "lookup":
        res = _call_vault_glossary("glossary_lookup", root, _normalize_lookup_payload(data))
        sel_status = str(res.get("status", ""))
        if sel_status in ("disabled", "invalid_scope", "needs_review", "damaged"):
            return _ERROR_STATUS[sel_status], {**res, **_error_payload(sel_status)}
        return 200, res
    if route == "preview":
        if set(data.keys()) != _PREVIEW_KEYS:
            raise ValueError("invalid_fields")
        payload, revision = data["payload"], data["revision"]
        if not isinstance(payload, dict) or not isinstance(revision, str):
            raise ValueError("invalid_fields")
        if payload.get("action") not in _OWNER_ACTIONS:
            raise ValueError("invalid_fields")
        preview_res = _call_vault_glossary("glossary_owner_preview", root, payload, revision)
        if preview_res.get("revision") and preview_res["revision"] != revision:
            raise ValueError("stale_revision")
        token = panel.issue_glossary_token(_token_digest(root, payload, revision))
        return 200, {**preview_res, "token": token, "expiresIn": 300}
    if route == "apply":
        if set(data.keys()) != _APPLY_KEYS:
            raise ValueError("invalid_fields")
        payload, revision, token = data["payload"], data["revision"], data["token"]
        if not isinstance(payload, dict) or not isinstance(revision, str):
            raise ValueError("invalid_fields")
        if payload.get("action") not in _OWNER_ACTIONS:
            raise ValueError("invalid_fields")
        if not isinstance(token, str):
            raise ValueError("review_required")
        panel.consume_glossary_token(token, _token_digest(root, payload, revision))
        result = _call_vault_glossary("glossary_owner_apply", root, payload, revision)
        if result.get("changed", True):
            panel.clear_glossary_tokens()
        return 200, result
    raise ValueError("invalid_fields")


def handle_glossary_request(
    panel: _GlossaryPanel,
    root: Path,
    route: str,
    data: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """Dispatch /api/glossary/<route> and map closed error codes to HTTP statuses."""
    if route not in _GLOSSARY_ROUTES:
        return 400, _error_payload("invalid_fields", "Маршрут словаря не найден.")
    try:
        return _dispatch_glossary_route(panel, root, route, data)
    except ConflictError:
        return 409, _error_payload("conflict")
    except ValueError as exc:
        raw_code = str(exc).split(":", 1)[0].strip()
        code = raw_code if raw_code in _ERROR_STATUS else "invalid_fields"
        return _ERROR_STATUS[code], _error_payload(code)
