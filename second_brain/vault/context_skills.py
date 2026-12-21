"""Vault-level orchestration for situational context skills (locks, scope resolution, and transactions)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping

from ..core import storage
from ..personalization import api as personalization_api
from . import context_targets

_VIEW_FILTER_KEYS = frozenset({"target", "skillId", "skill_id", "status", "query", "offset", "limit"})
_PROPOSAL_FILTER_KEYS = frozenset({"offset", "limit"})
_VALID_VIEW_STATUSES = frozenset({"active", "paused", "revoked", "expired", "needs_review"})


def _vault_root(root: str | Path) -> Path:
    return Path(root).expanduser().resolve()


def _resolve_target(root: Path, target: object) -> dict[str, Any]:
    try:
        return context_targets.resolve_target_chain(root, target, use_lock=False)
    except context_targets.ContextScopeError as exc:
        raise context_targets.ContextScopeError(exc.code, code=exc.code) from exc


def _make_scope_checker(root: Path) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    def _check(target_or_binding: Mapping[str, Any]) -> dict[str, Any]:
        target = (
            target_or_binding["target"]
            if "target" in target_or_binding and "kind" not in target_or_binding
            else target_or_binding
        )
        return _resolve_target(root, target)

    return _check


def _card_for_binding(
    book: personalization_api.ContextBook,
    rec_id: str,
    *,
    version: int | None = None,
) -> dict[str, Any] | None:
    if version is None and rec_id in book.cards:
        return book.cards[rec_id]
    item = book.items.get(rec_id)
    if item is None or item["kind"] != "context_binding":
        return None
    ver = int(item["version"]) if version is None else version
    entry = next((v for v in item["versions"] if v["version"] == ver), None)
    if entry is None or entry.get("unavailable"):
        return None
    vp = book.root / "Settings" / "Workflows" / "Context" / "Versions" / rec_id / f"{ver}.md"
    raw = book.changes.get(vp, book.raw.get(vp))
    if not isinstance(raw, bytes) or personalization_api.context_digest(raw) != entry["digest"]:
        return None
    try:
        return personalization_api.parse_context_card(
            raw, expected_kind="context_binding", expected_id=rec_id, expected_version=ver,
        )
    except ValueError:
        return None


def _resolve_action_scopes(
    root: Path,
    book: personalization_api.ContextBook,
    payload: Mapping[str, Any],
    *,
    need_target_fp: bool,
) -> tuple[str | None, str | None]:
    """Return (scope_fingerprint_for_action, target_fp_for_verification)."""
    action = payload["action"]
    if action == "save_binding":
        raw_change = payload.get("change")
        change: Mapping[str, Any] = raw_change if isinstance(raw_change, Mapping) else payload
        raw_binding = change.get("binding")
        bd: Mapping[str, Any] = raw_binding if isinstance(raw_binding, Mapping) else change
        if "target" not in bd:
            raise ValueError("invalid_fields")
        fp = str(_resolve_target(root, bd["target"])["scopeFingerprint"])
        return fp, fp
    if action == "save_pair":
        raw_change = payload.get("change")
        change = raw_change if isinstance(raw_change, Mapping) else payload
        raw_binding = change.get("binding")
        if not isinstance(raw_binding, Mapping) or "target" not in raw_binding:
            raise ValueError("invalid_fields")
        fp = str(_resolve_target(root, raw_binding["target"])["scopeFingerprint"])
        return fp, fp
    if action == "restore":
        rec_id = payload.get("id")
        ver = payload.get("version")
        if isinstance(rec_id, str) and type(ver) is int and ver >= 1:
            card = _card_for_binding(book, rec_id, version=ver)
            if card is not None and "target" in card:
                fp = str(_resolve_target(root, card["target"])["scopeFingerprint"])
                return fp, fp
        return None, None
    if action == "reconcile":
        mode = payload.get("mode")
        rec_id = payload.get("id")
        if mode in ("accept_edit", "confirm_scope") and isinstance(rec_id, str):
            card = _card_for_binding(book, rec_id)
            if card is not None and "target" in card:
                fp = str(_resolve_target(root, card["target"])["scopeFingerprint"])
                return fp, fp
        elif need_target_fp and isinstance(rec_id, str):
            card = _card_for_binding(book, rec_id)
            if card is not None and "target" in card:
                return None, str(_resolve_target(root, card["target"])["scopeFingerprint"])
        return None, None
    if action == "accept":
        pid = payload.get("id")
        edited = payload.get("change")
        if isinstance(pid, str) and pid in book.items:
            p_item = book.items[pid]
            if p_item["kind"] == "context_proposal" and book.status(p_item) == "proposed":
                p_card = book.cards.get(pid)
                raw_change = edited if edited is not None else (p_card.get("change") if p_card else None)
                if isinstance(raw_change, Mapping) and raw_change.get("action") in ("save_binding", "save_pair"):
                    bd_raw = raw_change.get("binding")
                    if not isinstance(bd_raw, Mapping) or "target" not in bd_raw:
                        raise ValueError("invalid_fields")
                    fp = str(_resolve_target(root, bd_raw["target"])["scopeFingerprint"])
                    return fp, fp
        return None, None
    if need_target_fp and action in ("fork", "pause", "resume", "revoke"):
        rec_id = payload.get("id")
        if isinstance(rec_id, str):
            card = _card_for_binding(book, rec_id)
            if card is not None and "target" in card:
                return None, str(_resolve_target(root, card["target"])["scopeFingerprint"])
    return None, None


def _validate_view_filters(filters: Mapping[str, Any] | None) -> dict[str, Any]:
    if filters is None:
        return {"target": None, "skill_id": None, "status": None, "query": None, "offset": 0, "limit": 20}
    if not isinstance(filters, Mapping) or (set(filters.keys()) - _VIEW_FILTER_KEYS):
        raise ValueError("invalid_fields")
    if "skillId" in filters and "skill_id" in filters:
        raise ValueError("invalid_fields")
    skill_id = filters.get("skillId", filters.get("skill_id"))
    if skill_id is not None and not isinstance(skill_id, str):
        raise ValueError("invalid_fields")
    status = filters.get("status")
    if status is not None and (not isinstance(status, str) or status not in _VALID_VIEW_STATUSES):
        raise ValueError("invalid_fields")
    query = filters.get("query")
    if query is not None and not isinstance(query, str):
        raise ValueError("invalid_fields")
    return {
        "target": filters.get("target"),
        "skill_id": skill_id,
        "status": status,
        "query": query,
        "offset": filters.get("offset", 0),
        "limit": filters.get("limit", 20),
    }


def _empty_selection_result(action: str, status: str) -> dict[str, Any]:
    if action == "candidates":
        return {"status": status, "candidates": []}
    return {"status": status, "selected": [], "omitted": []}


def _run_context_selection(
    root: str | Path,
    query: Mapping[str, Any],
    *,
    action: str,
    now: str | None = None,
) -> dict[str, Any]:
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        if action == "candidates":
            norm = personalization_api.validate_candidates_query(query)
        else:
            norm = personalization_api.validate_resolve_query(query)
        if norm["audience"] != "owner" or norm["withoutPersonalization"]:
            return _empty_selection_result(action, "disabled")
        ctrl_status = personalization_api.read_context_control_status(vault_root, use_lock=False)
        status = ctrl_status.get("status")
        if status in ("damaged", "incompatible"):
            return _empty_selection_result(action, str(status))
        if not ctrl_status.get("enabled", False):
            return _empty_selection_result(action, "disabled")
        try:
            target_resolution = _resolve_target(vault_root, norm["target"])
        except context_targets.ContextScopeError:
            return _empty_selection_result(action, "invalid_scope")
        book = personalization_api.load_context_book(
            vault_root,
            now=now,
            scope_checker=_make_scope_checker(vault_root),
            require_scopes=True,
            use_lock=False,
        )
        if action == "candidates":
            return personalization_api.context_candidates(book, norm, target_resolution)
        if action == "resolve":
            return personalization_api.context_resolve(book, norm, target_resolution, include_bodies=True)
        return personalization_api.context_verify(book, norm, target_resolution)


def context_candidates(root: str | Path, query: Mapping[str, Any], *, now: str | None = None) -> dict[str, Any]:
    """Return paginated situational context skill candidates under a shared vault read lock."""
    return _run_context_selection(root, query, action="candidates", now=now)


def context_resolve(root: str | Path, query: Mapping[str, Any], *, now: str | None = None) -> dict[str, Any]:
    """Resolve and return verified situational context skill bodies under a shared vault read lock."""
    return _run_context_selection(root, query, action="resolve", now=now)


def context_verify(root: str | Path, query: Mapping[str, Any], *, now: str | None = None) -> dict[str, Any]:
    """Re-verify selected situational context skills without bodies under a shared vault read lock."""
    return _run_context_selection(root, query, action="verify", now=now)


def context_check(root: str | Path) -> dict[str, Any]:
    """Run full situational context integrity diagnostics under a shared vault read lock."""
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        return personalization_api.check_context_issues(
            vault_root,
            scope_checker=_make_scope_checker(vault_root),
            use_lock=False,
        )


def context_apply_owner_action(
    root: str | Path,
    payload: Mapping[str, Any],
    *,
    expected_revision: str | None = None,
    reserved_ids: Mapping[str, str] | None = None,
    expected_target_fp: str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """Validate revisions and target scopes under write_lock, apply owner action, and publish atomically."""
    if not isinstance(payload, Mapping) or not isinstance(payload.get("action"), str):
        raise ValueError("invalid_fields")
    vault_root = _vault_root(root)
    with storage.write_lock(vault_root):
        book = personalization_api.load_context_book(
            vault_root,
            now=now,
            scope_checker=_make_scope_checker(vault_root),
            require_scopes=True,
            use_lock=False,
        )
        if book.fatal:
            raise ValueError("damaged")
        if expected_revision is not None and expected_revision != book.revision():
            raise ValueError("stale_revision")
        scope_fp, verified_target_fp = _resolve_action_scopes(
            vault_root,
            book,
            payload,
            need_target_fp=expected_target_fp is not None,
        )
        if expected_target_fp is not None and verified_target_fp != expected_target_fp:
            raise ValueError("stale_revision")
        result = personalization_api.context_apply_owner_action(
            book,
            payload,
            scope_fingerprint=scope_fp,
            reserved_ids=reserved_ids,
            scope_resolver=_make_scope_checker(vault_root),
            channel="owner_web",
        )
        book.publish()
        return {**result, "revision": book.revision()}


def context_owner_apply(
    root: str | Path,
    payload: Mapping[str, Any],
    revision: str,
    *,
    reserved_ids: Mapping[str, str] | None = None,
    expected_target_fp: str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """Apply an owner action with explicit registry revision matching SPEC § 3.2.5."""
    if not isinstance(revision, str):
        raise ValueError("stale_revision")
    return context_apply_owner_action(
        root,
        payload,
        expected_revision=revision,
        reserved_ids=reserved_ids,
        expected_target_fp=expected_target_fp,
        now=now,
    )


def context_owner_view(
    root: str | Path,
    filters: Mapping[str, Any] | None = None,
    *,
    now: str | None = None,
) -> dict[str, Any]:
    """Return paginated owner library projection under a shared vault read lock."""
    flt = _validate_view_filters(filters)
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        chain = (
            _resolve_target(vault_root, flt["target"])["chain"]
            if flt["target"] is not None
            else None
        )
        book = personalization_api.load_context_book(
            vault_root,
            now=now,
            scope_checker=_make_scope_checker(vault_root),
            require_scopes=True,
            use_lock=False,
        )
        return personalization_api.context_owner_view_data(
            book,
            chain=chain,
            skill_id=flt["skill_id"],
            status=flt["status"],
            query=flt["query"],
            offset=flt["offset"],
            limit=flt["limit"],
        )


def context_owner_detail(
    root: str | Path,
    identifier: str,
    *,
    version: int | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """Return full owner detail view for a context record under a shared vault read lock."""
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        book = personalization_api.load_context_book(
            vault_root,
            now=now,
            scope_checker=_make_scope_checker(vault_root),
            require_scopes=True,
            use_lock=False,
        )
        return personalization_api.context_owner_detail_data(book, identifier, version=version)


def context_owner_proposals(
    root: str | Path,
    filters: Mapping[str, Any] | None = None,
    *,
    now: str | None = None,
) -> dict[str, Any]:
    """Return paginated Inbox proposals projection for context skills under a shared vault read lock."""
    if filters is None:
        offset, limit = 0, 20
    else:
        if not isinstance(filters, Mapping) or (set(filters.keys()) - _PROPOSAL_FILTER_KEYS):
            raise ValueError("invalid_fields")
        offset = filters.get("offset", 0)
        limit = filters.get("limit", 20)
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        book = personalization_api.load_context_book(
            vault_root,
            now=now,
            scope_checker=_make_scope_checker(vault_root),
            require_scopes=True,
            use_lock=False,
        )
        return personalization_api.context_owner_proposals_data(book, offset=offset, limit=limit)
