"""Vault-level orchestration for situational context skills (locks, scope resolution, and transactions)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
import uuid

from ..core import storage
from ..personalization import api as personalization_api
from . import context_targets
from .context_proposals import (
    context_preview as context_preview,
    context_propose as context_propose,
    context_receipt as context_receipt,
)

_VIEW_FILTER_KEYS = frozenset({"target", "skillId", "skill_id", "status", "query", "offset", "limit"})
_PROPOSAL_FILTER_KEYS = frozenset({"offset", "limit"})
_VALID_VIEW_STATUSES = frozenset({"active", "paused", "revoked", "expired", "needs_review"})


def _vault_root(root: str | Path) -> Path:
    return Path(root).expanduser().resolve()


def _resolve_target(session: context_targets.TargetResolverSession, target: object) -> dict[str, Any]:
    try:
        return session.resolve(target)
    except context_targets.ContextScopeError as exc:
        raise context_targets.ContextScopeError(exc.code, code=exc.code) from exc


def _make_scope_checker(session: context_targets.TargetResolverSession) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    def _check(target_or_binding: Mapping[str, Any]) -> dict[str, Any]:
        target = (
            target_or_binding["target"]
            if "target" in target_or_binding and "kind" not in target_or_binding
            else target_or_binding
        )
        return _resolve_target(session, target)

    return _check


def _snapshot_card(
    book: personalization_api.ContextBook,
    rec_id: str,
    *,
    kind: str = "context_binding",
    version: int | None = None,
) -> dict[str, Any] | None:
    if version is None and rec_id in book.cards:
        return book.cards[rec_id]
    item = book.items.get(rec_id)
    if item is None or item["kind"] != kind:
        return None
    if kind in ("context_skill", "context_binding"):
        ver = int(item["version"]) if version is None else version
        entry = next((v for v in item["versions"] if v["version"] == ver), None)
        if entry is not None and not entry.get("unavailable"):
            vp = book.root / "Settings" / "Workflows" / "Context" / "Versions" / rec_id / f"{ver}.md"
            raw = book.changes.get(vp, book.raw.get(vp))
            if isinstance(raw, bytes) and personalization_api.context_digest(raw) == entry["digest"]:
                try:
                    return personalization_api.parse_context_card(raw, expected_kind=kind, expected_id=rec_id, expected_version=ver)
                except ValueError:
                    pass
    insp = book.inspected.get(rec_id)
    return dict(insp["fields"]) if version is None and insp and isinstance(insp.get("fields"), dict) else None


def _target_fp_from_binding(
    session: context_targets.TargetResolverSession,
    book: personalization_api.ContextBook,
    rec_id: object,
    *,
    allow_broken: bool = False,
) -> str | None:
    if not isinstance(rec_id, str):
        return None
    card = _snapshot_card(book, rec_id)
    if card is None or "target" not in card:
        return None
    try:
        return str(_resolve_target(session, card["target"])["scopeFingerprint"])
    except context_targets.ContextScopeError:
        if allow_broken:
            return "broken"
        raise


def _resolve_action_scopes(
    session: context_targets.TargetResolverSession,
    book: personalization_api.ContextBook,
    payload: Mapping[str, Any],
    *,
    need_target_fp: bool,
) -> tuple[str | None, str | None]:
    """Return (scope_fingerprint_for_action, target_fp_for_verification)."""
    action = payload["action"]
    if action in ("save_binding", "save_pair"):
        raw_change = payload.get("change")
        change: Mapping[str, Any] = raw_change if isinstance(raw_change, Mapping) else payload
        raw_binding = change.get("binding")
        bd: Mapping[str, Any] = raw_binding if isinstance(raw_binding, Mapping) else (change if action == "save_binding" else {})
        if "target" not in bd:
            raise ValueError("invalid_fields")
        fp = str(_resolve_target(session, bd["target"])["scopeFingerprint"])
        return fp, fp
    if action == "restore":
        if need_target_fp:
            rec_id, ver = payload.get("id"), payload.get("version")
            if isinstance(rec_id, str) and type(ver) is int and ver >= 1:
                card = _snapshot_card(book, rec_id, version=ver)
                if card is not None and "target" in card:
                    try:
                        return None, str(_resolve_target(session, card["target"])["scopeFingerprint"])
                    except context_targets.ContextScopeError:
                        return None, "broken"
        return None, None
    if action == "reconcile":
        mode, rec_id = payload.get("mode"), payload.get("id")
        if mode == "confirm_scope":
            rec_fp = _target_fp_from_binding(session, book, rec_id)
            return rec_fp, rec_fp
        if need_target_fp and mode in ("accept_edit", "return_approved"):
            return None, _target_fp_from_binding(session, book, rec_id, allow_broken=True)
        return None, None
    if action == "accept":
        pid, edited = payload.get("id"), payload.get("change")
        if isinstance(pid, str) and pid in book.items:
            p_item = book.items[pid]
            if p_item["kind"] == "context_proposal" and book.status(p_item) == "proposed":
                p_card = book.cards.get(pid)
                raw_change = edited if edited is not None else (p_card.get("change") if p_card else None)
                if isinstance(raw_change, Mapping) and raw_change.get("action") in ("save_binding", "save_pair"):
                    bd_raw = raw_change.get("binding")
                    if not isinstance(bd_raw, Mapping) or "target" not in bd_raw:
                        raise ValueError("invalid_fields")
                    fp = str(_resolve_target(session, bd_raw["target"])["scopeFingerprint"])
                    return fp, fp
        return None, None
    if need_target_fp and action in ("fork", "pause", "resume", "revoke"):
        return None, _target_fp_from_binding(session, book, payload.get("id"), allow_broken=(action == "revoke"))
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


def _load_book(
    vault_root: Path, now: str | None, *, session: context_targets.TargetResolverSession,
) -> personalization_api.ContextBook:
    return personalization_api.load_context_book(
        vault_root, now=now, scope_checker=_make_scope_checker(session), require_scopes=True, use_lock=False,
    )


def _run_context_selection(
    root: str | Path, query: Mapping[str, Any], *, action: str, now: str | None = None,
) -> dict[str, Any]:
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        norm = personalization_api.validate_candidates_query(query) if action == "candidates" else personalization_api.validate_resolve_query(query)
        if norm["audience"] != "owner" or norm["withoutPersonalization"]:
            return _empty_selection_result(action, "disabled")
        ctrl_status = personalization_api.read_context_control_status(vault_root, use_lock=False)
        status = ctrl_status.get("status")
        if status in ("damaged", "incompatible"):
            return _empty_selection_result(action, str(status))
        if not ctrl_status.get("enabled", False):
            return _empty_selection_result(action, "disabled")
        session = context_targets.TargetResolverSession(vault_root)
        try:
            target_resolution = _resolve_target(session, norm["target"])
        except context_targets.ContextScopeError:
            return _empty_selection_result(action, "invalid_scope")
        book = personalization_api.load_context_book(
            vault_root, now=now, scope_checker=session.scope_checker(), require_scopes=False, use_lock=False, fast=True,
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
        session = context_targets.TargetResolverSession(vault_root)
        return personalization_api.check_context_issues(vault_root, scope_checker=_make_scope_checker(session), use_lock=False)


def context_apply_owner_action(
    root: str | Path, payload: Mapping[str, Any], *, expected_revision: str | None = None,
    reserved_ids: Mapping[str, str] | None = None, expected_target_fp: str | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Validate revisions and target scopes under write_lock, apply owner action, and publish atomically."""
    if not isinstance(payload, Mapping) or not isinstance(payload.get("action"), str):
        raise ValueError("invalid_fields")
    vault_root = _vault_root(root)
    with storage.write_lock(vault_root):
        session = context_targets.TargetResolverSession(vault_root)
        book = _load_book(vault_root, now, session=session)
        if book.fatal:
            raise ValueError("damaged")
        if expected_revision is not None and expected_revision != book.revision():
            raise ValueError("stale_revision")
        scope_fp, verified_target_fp = _resolve_action_scopes(session, book, payload, need_target_fp=expected_target_fp is not None)
        if expected_target_fp is not None and verified_target_fp != expected_target_fp:
            raise ValueError("stale_revision")
        result = personalization_api.context_apply_owner_action(
            book, payload, scope_fingerprint=scope_fp, reserved_ids=reserved_ids,
            scope_resolver=_make_scope_checker(session), channel="owner_web",
        )
        book.publish()
        return {**result, "revision": book.revision()}


def context_owner_apply(
    root: str | Path, payload: Mapping[str, Any], revision: str, *,
    reserved_ids: Mapping[str, str] | None = None, expected_target_fp: str | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Apply an owner action with explicit registry revision matching SPEC § 3.2.5."""
    if not isinstance(revision, str):
        raise ValueError("stale_revision")
    return context_apply_owner_action(
        root, payload, expected_revision=revision, reserved_ids=reserved_ids,
        expected_target_fp=expected_target_fp, now=now,
    )


def _summarize_item(book: personalization_api.ContextBook, rec_id: str) -> dict[str, Any]:
    item = book.items[rec_id]
    kind = str(item["kind"])
    card = _snapshot_card(book, rec_id, kind=kind)
    summary: dict[str, Any] = {"kind": kind, "id": rec_id, "status": book.status(item), "lifecycleStatus": item["status"]}
    if kind in ("context_skill", "context_binding"):
        summary["version"] = item["version"]
    if kind == "context_skill" and card is not None:
        summary["title"] = card.get("title")
    elif kind == "context_binding" and card is not None:
        for k in ("skillId", "target", "coverage", "match", "group"):
            summary[k] = card.get(k)
    elif kind == "context_proposal" and card is not None and isinstance(card.get("change"), Mapping):
        summary["action"] = card["change"].get("action")
    return summary


def _bindings_for_skill(book: personalization_api.ContextBook, skill_id: str) -> list[dict[str, Any]]:
    return [
        _summarize_item(book, bid)
        for bid in sorted(book.items)
        if book.items[bid]["kind"] == "context_binding"
        and (_snapshot_card(book, bid) or {}).get("skillId") == skill_id
    ]


def _target_step_key(target: Mapping[str, Any]) -> tuple[Any, ...]:
    kind = target.get("kind")
    if kind == "vault":
        return ("vault",)
    if kind == "source":
        return ("source", target.get("id"), target.get("sourceKey"))
    if kind == "report_template":
        return ("report_template", target.get("id"), target.get("version"))
    return (kind, target.get("id"), None)


def _binding_group_key(bd: Mapping[str, Any], *, skill_id: str | None = None) -> tuple[str, str]:
    grp = bd.get("group")
    if isinstance(grp, str) and grp.strip():
        return ("explicit", personalization_api.normalize_group_key(grp))
    return ("skill", str(skill_id or bd.get("skillId") or ""))


def _broader_rules_for_binding(
    session: context_targets.TargetResolverSession, book: personalization_api.ContextBook, *, target: Mapping[str, Any],
    purpose: str, operations: Sequence[str], group_key: tuple[str, str], exclude_id: str | None = None,
) -> list[dict[str, Any]]:
    try:
        chain = _resolve_target(session, target)["chain"]
    except context_targets.ContextScopeError:
        return []
    ancestor_depths = {_target_step_key(step): idx for idx, step in enumerate(chain) if idx > 0}
    if not ancestor_depths:
        return []
    op_set = set(operations)
    broader: list[dict[str, Any]] = []
    for bid in sorted(book.items):
        b_item = book.items[bid]
        b_card = book.cards.get(bid)
        if (bid == exclude_id or b_item["kind"] != "context_binding" or book.status(b_item) != "active"
                or b_card is None or b_card.get("coverage") != "subtree" or b_card.get("purpose") != purpose):
            continue
        b_target, b_ops = b_card.get("target"), b_card.get("operations")
        depth = ancestor_depths.get(_target_step_key(b_target)) if isinstance(b_target, Mapping) else None
        if depth is None or not isinstance(b_ops, list) or ("*" not in op_set and "*" not in b_ops and not (op_set & set(b_ops))):
            continue
        s_id = str(b_card.get("skillId", ""))
        s_item = book.items.get(s_id)
        if s_item is None or book.status(s_item) != "active" or _binding_group_key(b_card, skill_id=s_id) != group_key:
            continue
        broader.append({"id": bid, "skillId": s_id, "target": b_target, "depth": depth, "version": b_item["version"], "group": b_card.get("group")})
    broader.sort(key=lambda row: (int(row["depth"]), str(row["id"])))
    return broader


def _proposal_refs_any(book: personalization_api.ContextBook, pid: str, target_ids: set[str]) -> bool:
    p_item = book.items.get(pid)
    if p_item is not None and any(aid in target_ids for aid in (p_item.get("affectedIds") or ())):
        return True
    card = _snapshot_card(book, pid, kind="context_proposal")
    change = card.get("change") if isinstance(card, Mapping) else None
    if not isinstance(change, Mapping):
        return False
    sk, bd = change.get("skill"), change.get("binding")
    return (isinstance(sk, Mapping) and sk.get("id") in target_ids) or (
        isinstance(bd, Mapping) and (bd.get("id") in target_ids or bd.get("skillId") in target_ids)
    )


def _preview_reserved_ids(
    book: personalization_api.ContextBook, payload: Mapping[str, Any], reserved_ids: Mapping[str, str] | None,
) -> dict[str, str]:
    if reserved_ids is not None:
        return dict(reserved_ids)
    action = payload["action"]
    if action in ("save_pair", "fork"):
        return {"skillId": str(uuid.uuid4()), "bindingId": str(uuid.uuid4())} if action == "save_pair" else {"skillId": str(uuid.uuid4())}
    if action in ("save_skill", "save_binding", "accept"):
        if action == "accept":
            pid = payload.get("id")
            chg = payload.get("change") if payload.get("change") is not None else (book.cards[pid].get("change") if isinstance(pid, str) and pid in book.cards else None)
            sub_action = chg.get("action") if isinstance(chg, Mapping) else None
        else:
            chg = payload.get("change") if "change" in payload else payload
            sub_action = action
        if isinstance(chg, Mapping):
            if sub_action == "save_pair":
                return {"skillId": str(uuid.uuid4()), "bindingId": str(uuid.uuid4())}
            if sub_action == "save_skill" and isinstance(chg.get("skill"), Mapping) and "id" not in chg["skill"]:
                return {"skillId": str(uuid.uuid4())}
            if sub_action == "save_binding" and isinstance(chg.get("binding"), Mapping) and "id" not in chg["binding"]:
                return {"bindingId": str(uuid.uuid4())}
    return {}


def _collect_preview_before(
    session: context_targets.TargetResolverSession, book: personalization_api.ContextBook, payload: Mapping[str, Any],
) -> dict[str, Any]:
    action = str(payload["action"])
    before: dict[str, Any] = {"enabled": bool(book.control["enabled"]), "proposals": bool(book.control["proposals"]),
                              "record": None, "bindings": [], "broaderRules": []}
    rec_id: str | None = payload.get("id") if isinstance(payload.get("id"), str) else None
    change_obj: Mapping[str, Any] | None = None
    if action in ("save_skill", "save_binding", "save_pair"):
        raw_c = payload.get("change") if "change" in payload else payload
        if isinstance(raw_c, Mapping):
            change_obj = raw_c
            sub = raw_c.get("skill" if action == "save_skill" else "binding")
            rec_id = sub.get("id") if action != "save_pair" and isinstance(sub, Mapping) and isinstance(sub.get("id"), str) else None
    elif action == "accept" and rec_id and rec_id in book.items:
        raw_ed = payload.get("change")
        change_obj = raw_ed if isinstance(raw_ed, Mapping) else (book.cards[rec_id].get("change") if rec_id in book.cards else None)

    if rec_id and rec_id in book.items:
        before["record"] = _summarize_item(book, rec_id)
        item = book.items[rec_id]
        if item["kind"] == "context_skill":
            before["bindings"] = _bindings_for_skill(book, rec_id)
        elif item["kind"] == "context_binding" and action in ("pause", "resume", "revoke", "restore", "reconcile", "fork"):
            card = _snapshot_card(book, rec_id)
            if card and isinstance(card.get("target"), Mapping) and isinstance(card.get("operations"), list):
                g_key = ("explicit", personalization_api.normalize_group_key(card["group"])) if action == "fork" and isinstance(card.get("group"), str) else (
                    ("skill", "") if action == "fork" else _binding_group_key(card)
                )
                before["broaderRules"] = _broader_rules_for_binding(
                    session, book, target=card["target"], purpose=str(card.get("purpose", "owner")),
                    operations=card["operations"], group_key=g_key, exclude_id=rec_id,
                )

    if action == "accept" and isinstance(change_obj, Mapping) and change_obj.get("action") == "save_skill":
        sk = change_obj.get("skill")
        if isinstance(sk, Mapping) and isinstance(sk.get("id"), str) and sk["id"] in book.items:
            before["bindings"] = _bindings_for_skill(book, sk["id"])

    bd_src = change_obj.get("binding") if isinstance(change_obj, Mapping) and isinstance(change_obj.get("binding"), Mapping) else None
    if bd_src is not None and isinstance(bd_src.get("target"), Mapping) and isinstance(bd_src.get("operations"), list):
        before["broaderRules"] = _broader_rules_for_binding(
            session, book, target=bd_src["target"], purpose=str(bd_src.get("purpose", "owner")),
            operations=bd_src["operations"], group_key=_binding_group_key(bd_src),
            exclude_id=bd_src.get("id") if isinstance(bd_src.get("id"), str) else None,
        )

    if action == "reconcile" and rec_id and rec_id in book.items:
        item = book.items[rec_id]
        folder = {"context_skill": "Skills", "context_binding": "Bindings", "context_proposal": "Proposals"}[item["kind"]]
        cur_raw = book.raw.get(book.root / "Settings" / "Workflows" / "Context" / folder / f"{rec_id}.md")
        app_raw = book.raw.get(book.root / "Settings" / "Workflows" / "Context" / "Versions" / rec_id / f"{int(item['version'])}.md") if item["kind"] in ("context_skill", "context_binding") else None
        before["diff"] = {
            "approvedText": app_raw.decode("utf-8", errors="replace") if isinstance(app_raw, bytes) else None,
            "currentText": cur_raw.decode("utf-8", errors="replace") if isinstance(cur_raw, bytes) else None,
        }

    if action == "forget" and rec_id and rec_id in book.items:
        item = book.items[rec_id]
        del_ids: set[str] = {rec_id}
        if item["kind"] == "context_skill":
            del_ids.update(bid for bid, bi in book.items.items() if bi["kind"] == "context_binding" and (_snapshot_card(book, bid) or {}).get("skillId") == rec_id)
        if item["kind"] in ("context_skill", "context_binding"):
            del_ids.update(pid for pid, pi in book.items.items() if pi["kind"] == "context_proposal" and _proposal_refs_any(book, pid, del_ids))
        before["forgetPlan"] = {
            "ids": sorted(del_ids),
            "summaries": {did: _summarize_item(book, did) for did in sorted(del_ids)},
            "versionsCount": sum(sum(1 for v in book.items[d].get("versions", ()) if not v.get("unavailable")) for d in del_ids if book.items[d]["kind"] in ("context_skill", "context_binding")),
            "bindingsCount": sum(1 for d in del_ids if book.items[d]["kind"] == "context_binding"),
            "proposalsCount": sum(1 for d in del_ids if book.items[d]["kind"] == "context_proposal"),
        }
    return before


def _build_preview_warnings(
    action: str, book: personalization_api.ContextBook, before: Mapping[str, Any],
    sim_result: Mapping[str, Any], *, first_approval: bool, payload: Mapping[str, Any] | None = None,
) -> list[str]:
    warnings: list[str] = []
    if first_approval:
        warnings.append("При первом одобрении клиенту передаются название, условие, ID, версия и текст подходящего навыка; они могут остаться в истории чата.")
    if action == "configure":
        if not book.control["enabled"]:
            warnings.append("Пауза всех ситуативных навыков отключает передачу условий и текстов клиенту и приостанавливает приём новых предложений из чата; настройки P5 не затрагиваются.")
        elif not book.control["proposals"]:
            warnings.append("Приём предложений ситуативных навыков из чата будет отключён; действующие одобренные навыки продолжат работать.")
    before_rec = before.get("record")
    rec_kind = before_rec.get("kind") if isinstance(before_rec, Mapping) else None
    before_bindings, broader_rules = before.get("bindings") or [], before.get("broaderRules") or []
    if action == "pause" and rec_kind == "context_skill" and before_bindings:
        warnings.append(f"Приостановка навыка отключит применение связанных привязок ({len(before_bindings)}), сохранив их собственный статус.")
    if action == "revoke" and rec_kind == "context_skill" and before_bindings:
        warnings.append(f"Отзыв навыка отключит все связанные привязки ({len(before_bindings)}) с сохранением истории; возврат к работе возможен только через восстановление.")
    if action in ("pause", "revoke") and rec_kind == "context_binding" and broader_rules:
        warnings.append(f"После отключения этой связи начнёт действовать более общее правило ({len(broader_rules)}).")
    if action in ("save_skill", "reconcile", "accept") and before_bindings:
        warnings.append(f"Обновление общей методики затронет привязки ({len(before_bindings)}) после подтверждения.")
    if action in ("save_binding", "save_pair", "accept") and broader_rules:
        warnings.append(f"Новая связь перекрывает более общее правило той же группы ({len(broader_rules)}) на выбранной области.")
    if action == "fork":
        warnings.append("Будет создана независимая копия методики v1; остальные привязки исходного навыка не изменятся.")
    if action == "restore" and isinstance(before_rec, Mapping) and before_rec.get("status") == "paused":
        warnings.append("Восстановление приостановленной записи создаст новую версию, сохранив статус паузы.")
    if action == "forget" and isinstance(before.get("forgetPlan"), Mapping):
        fp = before["forgetPlan"]
        warnings.append(f"Забывание безвозвратно удалит записи ({len(fp['ids'])}), версии ({fp['versionsCount']}) и предложения ({fp['proposalsCount']}); связанные привязки ({fp['bindingsCount']}) также будут удалены.")
        anon = sim_result.get("anonymizedBindings") or []
        if anon:
            warnings.append(f"В истории переключённых привязок ({len(anon)}) будут обезличены ссылки на удаляемый навык.")
    mode = payload.get("mode") if isinstance(payload, Mapping) else None
    if (
        action in ("restore", "reconcile")
        and mode != "confirm_scope"
        and sim_result.get("status") == "needs_review"
        and rec_kind == "context_binding"
    ):
        warnings.append("Цепочка цели изменилась или разорвана; после этого действия связь останется на сверке до отдельного подтверждения области.")
    return warnings


def context_owner_preview(
    root: str | Path,
    payload: Mapping[str, Any],
    revision: str,
    *,
    reserved_ids: Mapping[str, str] | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """Simulate an owner action in memory under read lock without publishing or mutating disk."""
    if not isinstance(payload, Mapping) or not isinstance(payload.get("action"), str):
        raise ValueError("invalid_fields")
    if not isinstance(revision, str):
        raise ValueError("stale_revision")
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        session = context_targets.TargetResolverSession(vault_root)
        book = _load_book(vault_root, now, session=session)
        if book.fatal:
            raise ValueError("damaged")
        if revision != book.revision():
            raise ValueError("stale_revision")
        scope_fp, verified_target_fp = _resolve_action_scopes(session, book, payload, need_target_fp=True)
        res_ids = _preview_reserved_ids(book, payload, reserved_ids)
        action = str(payload["action"])
        first_approval = (
            not any(item["kind"] in ("context_skill", "context_binding") for item in book.items.values())
            and action in ("save_skill", "save_binding", "save_pair", "accept", "fork", "restore")
        )
        before = _collect_preview_before(session, book, payload)
        sim_result = personalization_api.context_apply_owner_action(
            book, payload, scope_fingerprint=scope_fp, reserved_ids=res_ids,
            scope_resolver=_make_scope_checker(session), channel="owner_web",
        )
        affected: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        if action == "forget" and isinstance(before.get("forgetPlan"), Mapping):
            summaries = before["forgetPlan"]["summaries"]
            for did in sim_result.get("forgotten", ()):
                affected.append({**summaries.get(did, {"id": did}), "status": "forgotten"})
                seen_ids.add(str(did))
        else:
            for entry in sim_result.get("affected", ()):
                eid = str(entry["id"])
                affected.append(_summarize_item(book, eid) if eid in book.items else dict(entry))
                seen_ids.add(eid)
            if any(r.get("kind") == "context_skill" for r in affected):
                for b_row in before["bindings"]:
                    bid = str(b_row["id"])
                    if bid not in seen_ids:
                        affected.append(_summarize_item(book, bid) if bid in book.items else dict(b_row))
                        seen_ids.add(bid)
        after = {
            "enabled": bool(book.control["enabled"]), "proposals": bool(book.control["proposals"]),
            "status": sim_result.get("status"),
            "records": [_summarize_item(book, str(r["id"])) if str(r["id"]) in book.items else {"id": r["id"], "status": "forgotten"} for r in sim_result.get("affected", ())],
        }
        out: dict[str, Any] = {
            "status": "preview", "action": action, "revision": revision, "before": before, "after": after,
            "affected": affected, "affectedCount": len(affected),
            "warnings": _build_preview_warnings(action, book, before, sim_result, first_approval=first_approval, payload=payload),
            "firstApproval": first_approval, "reservedIds": res_ids, "targetFingerprint": verified_target_fp, "result": sim_result,
        }
        if first_approval:
            ex: dict[str, Any] = {}
            sk = next((r for r in sim_result.get("affected", ()) if r.get("kind") == "context_skill"), None)
            bd = next((r for r in sim_result.get("affected", ()) if r.get("kind") == "context_binding"), None)
            if sk and sk["id"] in book.cards:
                ex.update({"skillId": sk["id"], "version": sk["version"], "title": book.cards[sk["id"]]["title"], "body": book.cards[sk["id"]]["body"]})
            if bd and bd["id"] in book.cards:
                bc = book.cards[bd["id"]]
                ex.update({"bindingId": bd["id"], "scope": bc["target"], "match": bc["match"], **({"condition": bc["condition"]} if bc["match"] == "when" else {})})
                ex.setdefault("skillId", bc.get("skillId"))
            if ex:
                out["firstApprovalExample"] = ex
        return out


def context_owner_view(
    root: str | Path, filters: Mapping[str, Any] | None = None, *, now: str | None = None,
) -> dict[str, Any]:
    """Return paginated owner library projection under a shared vault read lock."""
    flt = _validate_view_filters(filters)
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        session = context_targets.TargetResolverSession(vault_root)
        chain = _resolve_target(session, flt["target"])["chain"] if flt["target"] is not None else None
        book = _load_book(vault_root, now, session=session)
        return personalization_api.context_owner_view_data(
            book, chain=chain, skill_id=flt["skill_id"], status=flt["status"],
            query=flt["query"], offset=flt["offset"], limit=flt["limit"],
        )


def context_owner_detail(
    root: str | Path, identifier: str, *, version: int | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Return full owner detail view for a context record under a shared vault read lock."""
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        session = context_targets.TargetResolverSession(vault_root)
        return personalization_api.context_owner_detail_data(_load_book(vault_root, now, session=session), identifier, version=version)


def context_owner_proposals(
    root: str | Path, filters: Mapping[str, Any] | None = None, *, now: str | None = None,
) -> dict[str, Any]:
    """Return paginated Inbox proposals projection for context skills under a shared vault read lock."""
    if filters is None:
        offset, limit = 0, 20
    else:
        if not isinstance(filters, Mapping) or (set(filters.keys()) - _PROPOSAL_FILTER_KEYS):
            raise ValueError("invalid_fields")
        offset, limit = filters.get("offset", 0), filters.get("limit", 20)
    vault_root = _vault_root(root)
    with storage.vault_lock(vault_root, write=False):
        session = context_targets.TargetResolverSession(vault_root)
        return personalization_api.context_owner_proposals_data(_load_book(vault_root, now, session=session), offset=offset, limit=limit)
