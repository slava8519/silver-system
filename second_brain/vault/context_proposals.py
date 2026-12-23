"""Vault-level orchestration for situational context skill proposals (preview, propose, receipt)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping

from ..core import storage
from ..personalization import api as personalization_api
from . import context_targets

_AUDIENCE_VALUES = frozenset({"owner", "third_party", "unknown"})


def _vault_root(root: str | Path) -> Path:
    return Path(root).expanduser().resolve()


def _resolve_target(root: Path, target: object) -> dict[str, Any]:
    return context_targets.resolve_target_chain(root, target, use_lock=False)


def _make_scope_checker(root: Path) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    def _check(target_or_binding: Mapping[str, Any]) -> dict[str, Any]:
        target = (
            target_or_binding["target"]
            if "target" in target_or_binding and "kind" not in target_or_binding
            else target_or_binding
        )
        return _resolve_target(root, target)

    return _check


def _load_book(vault_root: Path, now: str | None, *, require_scopes: bool) -> personalization_api.ContextBook:
    return personalization_api.load_context_book(
        vault_root,
        now=now,
        scope_checker=_make_scope_checker(vault_root) if require_scopes else None,
        require_scopes=require_scopes,
        use_lock=False,
    )


def _parse_common(payload: Any, required: frozenset[str], optional: frozenset[str]) -> tuple[str, bool]:
    if not isinstance(payload, Mapping):
        raise ValueError("invalid_fields")
    keys = set(payload.keys())
    if required - keys or keys - (required | optional):
        raise ValueError("invalid_fields")
    audience = payload["audience"]
    if not isinstance(audience, str) or audience not in _AUDIENCE_VALUES:
        raise ValueError("invalid_fields")
    without_p = payload.get("withoutPersonalization", False)
    if type(without_p) is not bool:
        raise ValueError("invalid_fields")
    return audience, without_p


def _parse_preview_payload(payload: Any) -> tuple[str, bool, str]:
    if not isinstance(payload, Mapping):
        raise ValueError("invalid_fields")
    keys = set(payload.keys())
    has_lookup = "lookup" in keys
    has_change = "change" in keys
    if has_lookup == has_change:
        raise ValueError("invalid_fields")
    mode = "lookup" if has_lookup else "change"
    audience, without_p = _parse_common(payload, frozenset({"audience", mode}), frozenset({"withoutPersonalization"}))
    return audience, without_p, mode


def _check_control_enabled(vault_root: Path) -> bool:
    ctrl_status = personalization_api.read_context_control_status(vault_root, use_lock=False)
    status = ctrl_status.get("status")
    if status in ("damaged", "incompatible"):
        raise ValueError(str(status))
    return bool(ctrl_status.get("enabled", False)) and bool(ctrl_status.get("proposals", False))


def context_preview(
    root: str | Path,
    payload: Mapping[str, Any],
    *,
    now: str | None = None,
) -> dict[str, Any]:
    """Preview an agent proposal or lookup a skill/binding reference under read lock."""
    audience, without_p, mode = _parse_preview_payload(payload)
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        if audience != "owner" or without_p:
            return {"status": "disabled"}
        if not _check_control_enabled(vault_root):
            return {"status": "disabled"}
        book = _load_book(vault_root, now, require_scopes=True)
        if book.fatal:
            raise ValueError("damaged")
        if mode == "lookup":
            return personalization_api.context_lookup_reference(
                book,
                payload["lookup"],
                audience=audience,
                without_personalization=without_p,
            )
        try:
            norm_change = personalization_api.validate_proposal_change(
                payload["change"],
                allow_existing_id=True,
                require_record_revision=True,
                now=book.now,
                require_future=True,
            )
            if norm_change["action"] in ("save_binding", "save_pair"):
                _resolve_target(vault_root, norm_change["binding"]["target"])
            return personalization_api.context_preview_proposal(
                book,
                change=payload["change"],
                audience=audience,
                without_personalization=without_p,
                scope_resolver=_make_scope_checker(vault_root),
            )
        except (context_targets.ContextScopeError, ValueError) as exc:
            if isinstance(exc, context_targets.ContextScopeError) or str(exc) == "invalid_scope":
                return {"status": "invalid_scope"}
            raise


def context_propose(
    root: str | Path,
    payload: Mapping[str, Any],
    *,
    channel: str = "cli",
    now: str | None = None,
) -> dict[str, Any]:
    """Submit an agent proposal idempotently under write_lock and publish on proposed status."""
    audience, without_p = _parse_common(
        payload,
        frozenset({"audience", "change", "revision", "requestId"}),
        frozenset({"withoutPersonalization"}),
    )
    if channel != "cli":
        raise ValueError("invalid_fields")
    vault_root = _vault_root(root)
    with storage.write_lock(vault_root):
        if audience != "owner" or without_p:
            return {"status": "disabled"}
        if not _check_control_enabled(vault_root):
            return {"status": "disabled"}
        book = _load_book(vault_root, now, require_scopes=True)
        try:
            res = personalization_api.context_propose_change(
                book,
                change=payload["change"],
                revision=payload["revision"],
                request_id=payload["requestId"],
                audience=audience,
                without_personalization=without_p,
                scope_resolver=_make_scope_checker(vault_root),
                channel=channel,
            )
        except (context_targets.ContextScopeError, ValueError) as exc:
            if isinstance(exc, context_targets.ContextScopeError) or str(exc) == "invalid_scope":
                return {"status": "invalid_scope"}
            raise
        if res.get("status") == "proposed":
            book.publish()
        return res


def context_receipt(
    root: str | Path,
    payload: Mapping[str, Any],
    *,
    now: str | None = None,
) -> dict[str, Any]:
    """Check an agent proposal receipt under read lock without resolving target scopes."""
    audience, without_p = _parse_common(
        payload,
        frozenset({"audience", "requestId"}),
        frozenset({"withoutPersonalization"}),
    )
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        if audience != "owner" or without_p:
            return {"status": "disabled"}
        personalization_api.validate_uuidv4(payload["requestId"])
        if not _check_control_enabled(vault_root):
            return {"status": "disabled"}
        book = _load_book(vault_root, now, require_scopes=False)
        return personalization_api.context_read_receipt(
            book,
            request_id=payload["requestId"],
            audience=audience,
            without_personalization=without_p,
        )
