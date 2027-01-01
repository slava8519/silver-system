"""Owner preview, comparison, broader-rule, forget-plan, and warnings assembly."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence
import uuid

from ..core import storage
from ..personalization import api as personalization_api
from . import context_owner_views, context_targets

_COMPARISON_ACTIONS = frozenset({
    "save_skill", "save_binding", "save_pair", "accept", "fork", "restore", "reconcile",
})


def _vault_root(root: str | Path) -> Path:
    return Path(root).expanduser().resolve()


def _summarize_item(book: personalization_api.ContextBook, rec_id: str) -> dict[str, Any]:
    item = book.items[rec_id]
    kind = str(item["kind"])
    card = context_owner_views.snapshot_card(book, rec_id, kind=kind)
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
        and (context_owner_views.snapshot_card(book, bid) or {}).get("skillId") == skill_id
    ]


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
        chain = context_owner_views.resolve_target(session, target)["chain"]
    except context_targets.ContextScopeError:
        return []
    ancestor_depths = {personalization_api.target_key(step): idx for idx, step in enumerate(chain) if idx > 0}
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
        depth = ancestor_depths.get(personalization_api.target_key(b_target)) if isinstance(b_target, Mapping) else None
        if depth is None or not isinstance(b_ops, list) or ("*" not in op_set and "*" not in b_ops and not (op_set & set(b_ops))):
            continue
        s_id = str(b_card.get("skillId", ""))
        s_item = book.items.get(s_id)
        if s_item is None or book.status(s_item) != "active" or _binding_group_key(b_card, skill_id=s_id) != group_key:
            continue
        broader.append({
            "id": bid, "skillId": s_id, "target": b_target, "depth": depth,
            "version": b_item["version"], "group": b_card.get("group"),
            "match": "always" if b_card.get("match") == "always" else "when",
        })
    broader.sort(key=lambda row: (int(row["depth"]), str(row["id"])))
    return broader


def _skill_snapshot(book: personalization_api.ContextBook, sid: str | None) -> dict[str, Any] | None:
    if not isinstance(sid, str):
        return None
    item = book.items.get(sid)
    if item is None or item.get("kind") != "context_skill":
        return None
    card = context_owner_views.snapshot_card(book, sid, kind="context_skill")
    return {
        "id": sid, "title": card.get("title") if card else None,
        "specVersion": card.get("specVersion") if card else None,
        "status": book.status(item), "version": int(item["version"]),
        "body": card.get("body") if card else None,
    }


def _binding_snapshot(book: personalization_api.ContextBook, bid: str | None) -> dict[str, Any] | None:
    if not isinstance(bid, str):
        return None
    item = book.items.get(bid)
    if item is None or item.get("kind") != "context_binding":
        return None
    card = context_owner_views.snapshot_card(book, bid, kind="context_binding")
    s_id = card.get("skillId") if card else None
    s_card = context_owner_views.snapshot_card(book, s_id, kind="context_skill") if isinstance(s_id, str) else None
    target, ops = (card.get("target"), card.get("operations")) if card else (None, None)
    return {
        "id": bid, "skillId": s_id, "title": s_card.get("title") if isinstance(s_card, Mapping) else None,
        "status": book.status(item), "version": int(item["version"]),
        "target": dict(target) if isinstance(target, Mapping) else None,
        "coverage": card.get("coverage") if card else None, "match": card.get("match") if card else None,
        "operations": list(ops) if isinstance(ops, list) else None, "purpose": card.get("purpose") if card else None,
        "condition": card.get("condition") if card else None, "whenNot": card.get("whenNot") if card else None,
        "group": card.get("group") if card else None,
        "order": card.get("order") if card else None, "validUntil": card.get("validUntil") if card else None,
        "brokenScope": bool(item.get("brokenScope", False)),
    }


def _comparison_spec(
    book: personalization_api.ContextBook, action: str, payload: Mapping[str, Any], res_ids: Mapping[str, str],
) -> tuple[str, str | None, str | None, str | None] | None:
    if action not in _COMPARISON_ACTIONS:
        return None
    if action == "save_skill":
        raw_c = payload.get("change") if "change" in payload else payload
        sk = raw_c.get("skill") if isinstance(raw_c, Mapping) else None
        sid = sk.get("id") if isinstance(sk, Mapping) and isinstance(sk.get("id"), str) else res_ids.get("skillId")
        return ("context_skill", sid, sid, None)
    if action == "save_binding":
        raw_c = payload.get("change") if "change" in payload else payload
        bd = raw_c.get("binding") if isinstance(raw_c, Mapping) else None
        bid = bd.get("id") if isinstance(bd, Mapping) and isinstance(bd.get("id"), str) else res_ids.get("bindingId")
        return ("context_binding", None, None, bid)
    if action == "save_pair":
        return ("context_pair", res_ids.get("skillId"), res_ids.get("skillId"), res_ids.get("bindingId"))
    if action == "accept":
        pid = payload.get("id")
        raw_ed = payload.get("change")
        p_card = book.cards.get(pid) if isinstance(pid, str) else None
        chg = raw_ed if isinstance(raw_ed, Mapping) else (p_card.get("change") if isinstance(p_card, Mapping) else None)
        sub = chg.get("action") if isinstance(chg, Mapping) else None
        if sub == "save_skill":
            sk = chg.get("skill") if isinstance(chg, Mapping) and isinstance(chg.get("skill"), Mapping) else None
            sid = sk.get("id") if sk and isinstance(sk.get("id"), str) else res_ids.get("skillId")
            return ("context_skill", sid, sid, None)
        if sub == "save_binding":
            bd = chg.get("binding") if isinstance(chg, Mapping) and isinstance(chg.get("binding"), Mapping) else None
            bid = bd.get("id") if bd and isinstance(bd.get("id"), str) else res_ids.get("bindingId")
            return ("context_binding", None, None, bid)
        if sub == "save_pair":
            return ("context_pair", res_ids.get("skillId"), res_ids.get("skillId"), res_ids.get("bindingId"))
        return None
    if action == "fork":
        bid = payload.get("id") if isinstance(payload.get("id"), str) else None
        before_bd = _binding_snapshot(book, bid)
        old_sid = before_bd.get("skillId") if isinstance(before_bd, Mapping) and isinstance(before_bd.get("skillId"), str) else None
        return ("context_pair", old_sid, res_ids.get("skillId"), bid)
    rec_id = payload.get("id") if isinstance(payload.get("id"), str) else None
    item = book.items.get(rec_id) if rec_id else None
    if item is None:
        return None
    if item["kind"] == "context_skill":
        return ("context_skill", rec_id, rec_id, None)
    if item["kind"] == "context_binding":
        return ("context_binding", None, None, rec_id)
    return None


def _preview_reserved_ids(
    book: personalization_api.ContextBook, payload: Mapping[str, Any], reserved_ids: Mapping[str, str] | None,
) -> dict[str, str]:
    if reserved_ids is not None:
        return dict(reserved_ids)
    action = payload["action"]
    if action == "save_pack":
        items = payload.get("items")
        if isinstance(items, Sequence) and not isinstance(items, (str, bytes)):
            out: dict[str, str] = {}
            for idx in range(len(items)):
                out[f"skillId:{idx}"] = str(uuid.uuid4())
                out[f"bindingId:{idx}"] = str(uuid.uuid4())
            return out
        return {}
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
    before: dict[str, Any] = {
        "enabled": bool(book.control["enabled"]),
        "proposals": bool(book.control["proposals"]),
        "allowInteractiveSkills": bool(book.control.get("allowInteractiveSkills", False)),
        "record": None, "bindings": [], "broaderRules": [],
    }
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
        elif item["kind"] == "context_binding" and action in ("pause", "resume", "revoke", "restore", "reconcile", "fork", "forget"):
            card = personalization_api.approved_snapshot_card(book, item) or context_owner_views.snapshot_card(book, rec_id)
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

    if action == "save_pack" and isinstance(payload.get("items"), Sequence) and not isinstance(payload.get("items"), (str, bytes)):
        seen_broader: dict[str, dict[str, Any]] = {}
        for entry in payload["items"]:
            if not isinstance(entry, Mapping):
                continue
            bd_item = entry.get("binding")
            if isinstance(bd_item, Mapping) and isinstance(bd_item.get("target"), Mapping) and isinstance(bd_item.get("operations"), list):
                for row in _broader_rules_for_binding(
                    session, book, target=bd_item["target"], purpose=str(bd_item.get("purpose", "owner")),
                    operations=bd_item["operations"], group_key=_binding_group_key(bd_item),
                ):
                    seen_broader.setdefault(str(row["id"]), row)
        before["broaderRules"] = sorted(seen_broader.values(), key=lambda r: (int(r["depth"]), str(r["id"])))

    if action == "reconcile" and rec_id and rec_id in book.items:
        item = book.items[rec_id]
        cur_raw = book.raw.get(personalization_api.card_path_for(book.root, str(item["kind"]), rec_id))
        app_raw = (
            book.raw.get(personalization_api.version_path(book.root, rec_id, int(item["version"])))
            if item["kind"] in ("context_skill", "context_binding")
            else None
        )
        before["diff"] = {
            "approvedText": app_raw.decode("utf-8", errors="replace") if isinstance(app_raw, bytes) else None,
            "currentText": cur_raw.decode("utf-8", errors="replace") if isinstance(cur_raw, bytes) else None,
        }

    if action == "forget" and rec_id and rec_id in book.items:
        plan = personalization_api.plan_forget(book, rec_id)
        del_ids = list(plan["deleteIds"])
        before["forgetPlan"] = {
            **plan,
            "ids": del_ids,
            "summaries": {did: _summarize_item(book, did) for did in del_ids},
        }
    if action == "bulk_forget_proposals" and isinstance(payload.get("ids"), list):
        before["bulkForgetSummaries"] = {
            str(pid): _summarize_item(book, str(pid))
            for pid in payload["ids"]
            if isinstance(pid, str) and pid in book.items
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
            warnings.append("Пауза всех ситуативных навыков отключает передачу условий и текстов клиенту и приостанавливает приём новых предложений из чата; Словарь и расписание не затрагиваются.")
        elif not book.control["proposals"]:
            warnings.append("Приём предложений ситуативных навыков из чата будет отключён; действующие одобренные навыки продолжат работать.")
        if bool(book.control.get("allowInteractiveSkills", False)) and not bool(before.get("allowInteractiveSkills", False)):
            warnings.append("Включено прямое применение узких owner-навыков (project/direction) из чата после 4-слойного гейта с обратимым opId; vault, deliverable, tainted-сессии и конфликты по-прежнему требуют подтверждения в браузере.")
    if action == "bulk_forget_proposals":
        cnt = int(sim_result.get("forgottenCount") or 0)
        warnings.append(f"Массовое удаление уберёт выбранные предложения из очереди ({cnt}) единым обратимым opId (доступен откат через #ops).")
    before_rec = before.get("record")
    rec_kind = before_rec.get("kind") if isinstance(before_rec, Mapping) else None
    before_bindings, broader_rules = before.get("bindings") or [], before.get("broaderRules") or []
    if action == "pause" and rec_kind == "context_skill" and before_bindings:
        warnings.append(f"Приостановка навыка отключит применение связанных привязок ({len(before_bindings)}), сохранив их собственный статус.")
    if action == "revoke" and rec_kind == "context_skill" and before_bindings:
        warnings.append(f"Отзыв навыка отключит все связанные привязки ({len(before_bindings)}) с сохранением истории; возврат к работе возможен только через восстановление.")
    if action in ("pause", "revoke", "forget") and rec_kind == "context_binding" and broader_rules:
        if any(isinstance(r, Mapping) and r.get("match") == "always" for r in broader_rules):
            warnings.append(f"После отключения этой связи начнёт действовать более общее правило ({len(broader_rules)}).")
        else:
            warnings.append(f"После отключения этой связи может применяться более общее правило ({len(broader_rules)}), если выполнено его условие.")
    if action in ("save_skill", "reconcile", "accept") and before_bindings:
        warnings.append(f"Обновление общей методики затронет привязки ({len(before_bindings)}) после подтверждения.")
    if action in ("save_binding", "save_pair", "save_pack", "accept") and broader_rules:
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
        book = context_targets.load_context_book_for_session(vault_root, session, now=now, normalize_error_code=True)
        if book.fatal:
            raise ValueError("damaged")
        if revision != book.revision():
            raise ValueError("stale_revision")
        scope_fp, verified_target_fp = context_owner_views.resolve_action_scopes(session, book, payload, need_target_fp=True)
        res_ids = _preview_reserved_ids(book, payload, reserved_ids)
        action = str(payload["action"])
        first_approval = (
            not any(item["kind"] in ("context_skill", "context_binding") for item in book.items.values())
            and action in ("save_skill", "save_binding", "save_pair", "save_pack", "accept", "fork", "restore")
        )
        before = _collect_preview_before(session, book, payload)
        cmp_spec = _comparison_spec(book, action, payload, res_ids)
        before_skill = _skill_snapshot(book, cmp_spec[1]) if cmp_spec else None
        before_binding = _binding_snapshot(book, cmp_spec[3]) if cmp_spec else None

        sim_result = personalization_api.context_apply_owner_action(
            book, payload, scope_fingerprint=scope_fp, reserved_ids=res_ids,
            scope_resolver=session.scope_checker(normalize_error_code=True), channel="owner_web",
        )
        affected: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        if action == "forget" and isinstance(before.get("forgetPlan"), Mapping):
            summaries = before["forgetPlan"]["summaries"]
            for did in sim_result.get("forgotten", ()):
                affected.append({**summaries.get(did, {"id": did}), "status": "forgotten"})
                seen_ids.add(str(did))
        elif action == "bulk_forget_proposals" and isinstance(before.get("bulkForgetSummaries"), Mapping):
            summaries = before["bulkForgetSummaries"]
            for did in sim_result.get("forgotten", ()):
                affected.append({**summaries.get(str(did), {"id": str(did)}), "status": "forgotten"})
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
            "enabled": bool(book.control["enabled"]),
            "proposals": bool(book.control["proposals"]),
            "allowInteractiveSkills": bool(book.control.get("allowInteractiveSkills", False)),
            "status": sim_result.get("status"),
            "records": [_summarize_item(book, str(r["id"])) if str(r["id"]) in book.items else {"id": r["id"], "status": "forgotten"} for r in sim_result.get("affected", ())],
        }
        out: dict[str, Any] = {
            "status": "preview", "action": action, "revision": revision, "before": before, "after": after,
            "affected": affected, "affectedCount": len(affected),
            "warnings": _build_preview_warnings(action, book, before, sim_result, first_approval=first_approval, payload=payload),
            "firstApproval": first_approval, "reservedIds": res_ids, "targetFingerprint": verified_target_fp, "result": sim_result,
        }
        if cmp_spec is not None:
            out["comparison"] = {
                "kind": cmp_spec[0],
                "changed": bool(sim_result.get("changed", False)),
                "beforeSkill": before_skill,
                "afterSkill": _skill_snapshot(book, cmp_spec[2]),
                "beforeBinding": before_binding,
                "afterBinding": _binding_snapshot(book, cmp_spec[3]),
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
        out["targetTitles"] = context_owner_views.preview_target_titles(session, payload, out)
        return out
