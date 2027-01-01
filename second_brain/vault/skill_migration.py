"""Transactional skill-migration draft orchestration (strictly owner_review, selective commit, ONE opId)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence
import uuid

from ..core import draft_store, op_log, primitives, storage
from ..personalization import api as personalization_api
from . import context_gate_apply, context_owner_views, context_targets, ops_recovery


def _review_revision(
    *, binding: str, draft_id: str, generation: int, manifest_sha256: str,
    base_versions: Mapping[str, Any], session_scope: str = "",
) -> str:
    return primitives.sha256_json({
        "binding": binding, "draftId": draft_id, "generation": generation,
        "manifestSha256": manifest_sha256, "baseVersions": dict(base_versions), "session": session_scope,
    })


def _load_migration_state(draft: Mapping[str, Any]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    scope = draft.get("scope")
    raw_sm = scope.get("skillMigration") if isinstance(scope, Mapping) else None
    if not isinstance(raw_sm, Mapping):
        return [], {}
    ops = [dict(o) for o in (raw_sm.get("operations") or ()) if isinstance(o, Mapping)]
    receipts = {str(k): dict(v) for k, v in (raw_sm.get("receipts") or {}).items() if isinstance(v, Mapping)}
    return ops, receipts


def _collect_op_target_chains(
    session: context_targets.TargetResolverSession,
    book: personalization_api.ContextBook,
    raw_op: Mapping[str, Any],
) -> dict[tuple[Any, ...], Sequence[Mapping[str, Any]]]:
    chains: dict[tuple[Any, ...], Sequence[Mapping[str, Any]]] = {}
    action = raw_op.get("action")
    if action == "migrate_skill" and isinstance(raw_op.get("skillId"), str):
        chains.update(context_gate_apply.collect_lint_target_chains(
            session, book, {"action": "save_skill", "skill": {"id": raw_op["skillId"]}},
        ))
    elif action == "split_skill" and isinstance(raw_op.get("replacements"), list):
        for rep in raw_op["replacements"]:
            if isinstance(rep, Mapping) and isinstance(rep.get("binding"), Mapping):
                chains.update(context_gate_apply.collect_lint_target_chains(
                    session, book, {"action": "save_pair", "binding": rep["binding"]},
                ))
    elif action == "migrate_proposal" and isinstance(raw_op.get("change"), Mapping):
        chains.update(context_gate_apply.collect_lint_target_chains(session, book, raw_op["change"]))
    return chains


def _base_versions_for_ops(ops: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    base: dict[str, str] = {}
    for op in ops:
        action = str(op["action"])
        if action == "migrate_skill":
            base[str(op["skillId"])] = str(op["skillRevision"])
            for bu in op.get("bindingsUpdates") or ():
                base[str(bu["bindingId"])] = str(bu["bindingRevision"])
        elif action == "split_skill":
            base[str(op["sourceSkillId"])] = str(op["sourceSkillRevision"])
        elif action == "migrate_proposal":
            base[str(op["proposalId"])] = str(op["proposalRevision"])
        else:
            base[str(op["skillId"])] = str(op["skillRevision"])
    return base


def stage_skill_migration_draft(
    vault_root: Path | str,
    *,
    draft_id: str,
    generation: int,
    payload: Mapping[str, Any],
    state_home: Path | str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """Validate and stage a batch of skill-migration operations onto generation N -> N+1."""
    if not isinstance(draft_id, str) or not draft_id.strip() or type(generation) is not int or generation < 0:
        raise ValueError("invalid_fields")
    allowed, req_id, raw_ops = personalization_api.parse_skill_migration_payload(payload)
    if not allowed:
        return {"status": "disabled"}

    root = Path(vault_root).expanduser().resolve()
    payload_fp = primitives.sha256_json({"operations": raw_ops}, ensure_ascii=True)
    with ops_recovery.translate_op_log_errors():
        draft = draft_store.get_draft(root, draft_id, state_home=state_home, allow_binding_mismatch=True)
        if draft is None:
            raise FileNotFoundError(f"Черновик не найден: {draft_id}")
        if draft.get("bindingMismatch"):
            raise storage.ConflictError("Привязка локального журнала операций не совпадает с каталогом. Выполните ops detach.")
        if draft.get("hasIncompleteOp"):
            raise ops_recovery.OpLogOutcomeUnknownError("Черновик заблокирован незавершённой операцией (INCOMPLETE). Выполните ops recover.")
        if draft["kind"] != "skill_migration":
            raise ValueError(f"Черновик {draft_id} относится к сценарию {draft['kind']}, а не skill_migration.")
        existing_ops, receipts = _load_migration_state(draft)
        if req_id in receipts:
            if receipts[req_id].get("fingerprint") != payload_fp:
                raise ValueError("request_id_conflict")
            return dict(receipts[req_id]["response"])
        if draft["status"] in ("committing", "committed", "discarded"):
            raise op_log.OpLogConflictError(f"Нельзя подготовить поколение в состоянии {draft['status']}.")
        if draft["generation"] != generation:
            raise op_log.OpLogConflictError(f"Устаревшее поколение черновика: ожидалось {generation}, текущее {draft['generation']}.")
        if len(existing_ops) + len(raw_ops) > personalization_api.MAX_SKILL_MIGRATION_OPS:
            raise ValueError("draft_size_limit_exceeded")

    with storage.vault_lock(root, write=False):
        session = context_targets.TargetResolverSession(root)
        book = context_targets.load_context_book_for_session(root, session, now=now, require_scopes=True)
        if book.fatal:
            raise ValueError("damaged")
        scope_resolver = session.scope_checker(normalize_error_code=True)
        seen_keys = {str(o["opKey"]) for o in existing_ops}
        seen_targets = {tid for o in existing_ops for tid in personalization_api.skill_migration_op_target_ids(o)}
        staged_ops: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []
        for raw_op in raw_ops:
            chains = _collect_op_target_chains(session, book, raw_op) if isinstance(raw_op, Mapping) else {}
            norm_op, op_warns = personalization_api.validate_skill_migration_op(
                raw_op, book, target_chains=chains, scope_resolver=scope_resolver,
            )
            op_key = str(norm_op["opKey"])
            t_ids = personalization_api.skill_migration_op_target_ids(norm_op)
            if op_key in seen_keys or any(tid in seen_targets for tid in t_ids):
                raise ValueError("duplicate_target")
            seen_keys.add(op_key)
            seen_targets.update(t_ids)
            staged_ops.append(norm_op)
            warnings.extend(op_warns)

        all_ops = [*existing_ops, *staged_ops]
        diff_view, _ = personalization_api.evaluate_skill_migration_rows(book, all_ops)
        personalization_api.apply_skill_migration_ops(book, all_ops, scope_resolver=scope_resolver, channel="owner_web")
        entries, guards, _ = context_gate_apply.build_context_tx_payload(root, book.prepare_publish()[0])
        claimed_ids = sorted({tid for op in all_ops for tid in personalization_api.skill_migration_op_target_ids(op)})
        base_versions = _base_versions_for_ops(all_ops)

    response: dict[str, Any] = {
        "status": "staged",
        "draftId": draft_id,
        "generation": generation + 1,
        "approvalMode": "owner_review",
        "stagedInCall": len(staged_ops),
        "totalStaged": len(all_ops),
        "byAction": personalization_api.count_skill_migration_by_action(all_ops),
        "summary": diff_view["summary"],
        "warnings": warnings,
        "conflicts": [],
    }
    new_scope = {
        **(draft.get("scope") or {}),
        "skillMigration": {
            "operations": all_ops,
            "receipts": {**receipts, req_id: {"fingerprint": payload_fp, "generation": generation + 1, "response": response}},
        },
    }
    review_items = [
        {"item_kind": "warning", "status": "open", "title": str(w.get("message") or w.get("code") or "warning"), "details": {"blocking": False, **w}}
        for w in warnings
    ]
    with ops_recovery.translate_op_log_errors():
        draft_store.stage_generation(
            root, draft_id, expected_generation=generation, entries=entries, guards=guards,
            base_versions=base_versions, claimed_ids=claimed_ids,
            summary=f"Миграция навыков (skill-spec/v2): {len(all_ops)} операций",
            target_key=draft_id, scope=new_scope, private=True, review_items=review_items, state_home=state_home,
        )
    return response


def validate_skill_migration_draft(
    root: Path,
    draft: Mapping[str, Any],
    target_gen: int,
    *,
    persist: bool = False,
    session_scope: str = "",
    personal: bool = False,
    state_home: Path | str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """Validate a skill_migration draft generation against live ContextBook revisions."""
    del personal
    draft_id, gen_data = str(draft["draftId"]), draft["generationData"]
    manifest_sha = str(gen_data["manifestSha256"])
    ops, _ = _load_migration_state(draft)
    conflicts: list[dict[str, Any]] = []
    if draft.get("hasIncompleteOp"):
        conflicts.append({"code": "incomplete_operation", "message": "Черновик заблокирован незавершённой операцией (INCOMPLETE)."})
    if storage.tx_journal(root).exists() or storage.tx_journal(root).is_symlink():
        conflicts.append({"code": "pending_journal", "message": "Есть незавершённая файловая транзакция (PENDING_JOURNAL)."})
    if not ops:
        conflicts.append({"code": "empty_manifest", "message": "Черновик миграции навыков не содержит операций."})
    with storage.vault_lock(root, write=False):
        session = context_targets.TargetResolverSession(root)
        book = context_targets.load_context_book_for_session(root, session, now=now, require_scopes=True)
        if book.fatal:
            conflicts.append({"code": "damaged", "message": "Реестр ситуативных навыков повреждён."})
        elif ops:
            conflicts.extend(personalization_api.evaluate_skill_migration_rows(book, ops)[1])

    warnings = [
        {"itemId": r["itemId"], "kind": r["itemKind"], "status": r["status"], "title": r["title"]}
        for r in (draft.get("reviewItems") or ()) if r["itemKind"] == "warning"
    ]
    diff_summary = {
        "entryCount": len(gen_data["manifest"]),
        "totalOperations": len(ops),
        "byAction": personalization_api.count_skill_migration_by_action(ops),
    }
    ok = len(conflicts) == 0
    out_status = (
        str(draft_store.record_validation(
            root, draft_id, generation=target_gen, manifest_sha256=manifest_sha,
            ok=ok, conflicts=conflicts, warnings=warnings, diff_summary=diff_summary, state_home=state_home,
        )["status"])
        if persist else str(draft["status"])
    )
    rev = _review_revision(
        binding=str(draft["binding"]), draft_id=draft_id, generation=target_gen,
        manifest_sha256=manifest_sha, base_versions=gen_data["baseVersions"], session_scope=session_scope,
    )
    return {
        "draftId": draft_id, "generation": target_gen, "manifestSha256": manifest_sha,
        "rulesVersion": draft_store.RULES_VERSION, "ok": ok, "status": out_status, "persisted": persist,
        "conflicts": conflicts, "errors": conflicts, "warnings": warnings, "diffSummary": diff_summary,
        "reviewRevision": rev, "private": True,
    }


def build_skill_migration_diff(root: Path, draft: Mapping[str, Any], *, now: str | None = None) -> dict[str, Any]:
    """Build structured skillMigration diff payload with human-readable target labels."""
    ops, _ = _load_migration_state(draft)
    with storage.vault_lock(root, write=False):
        session = context_targets.TargetResolverSession(root)
        book = context_targets.load_context_book_for_session(root, session, now=now, require_scopes=True)
        if book.fatal:
            raise ValueError("damaged")
        targets = [op["target"] for op in ops if isinstance(op.get("target"), Mapping)]
        titles = context_owner_views.resolve_target_titles(session, targets)

        def _label(target: Mapping[str, Any] | None) -> str:
            if not isinstance(target, Mapping):
                return "vault"
            kind = str(target.get("kind") or "vault")
            if kind == "vault":
                return "vault"
            tk = context_owner_views.target_key(target)
            title = titles.get(tk) if tk else None
            return f"{kind}: {title}" if title else f"{kind}: {target.get('id') or ''}"

        return personalization_api.evaluate_skill_migration_rows(book, ops, target_label_fn=_label)[0]


def commit_skill_migration_draft(
    root: Path,
    draft_id: str,
    *,
    review_revision: str,
    request_id: str,
    fp: str,
    owner_session: str | None,
    actor: str,
    interface: str,
    owner_actor: str,
    selected_ids: Sequence[str] | None = None,
    state_home: Path | str | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """Selectively or fully commit a skill_migration draft under write_lock with ONE undoable opId."""
    if interface != "web" or not isinstance(owner_session, str) or not owner_session.strip():
        raise ops_recovery.OpLogVisibilityError("owner_review_required: применение миграции навыков требует подтверждения владельца в веб-панели.")
    draft = draft_store.get_draft(root, draft_id, state_home=state_home)
    if draft is None:
        raise FileNotFoundError(f"Черновик не найден: {draft_id}")
    if draft.get("hasIncompleteOp"):
        raise ops_recovery.OpLogOutcomeUnknownError("Черновик заблокирован незавершённой операцией (INCOMPLETE). Выполните ops recover.")
    if draft["status"] in ("committing", "committed", "discarded"):
        raise op_log.OpLogConflictError(f"Черновик нельзя применить в состоянии {draft['status']}.")
    gen_num, gen_data = int(draft["generation"]), draft.get("generationData")
    if gen_num <= 0 or gen_data is None:
        raise op_log.OpLogConflictError("Черновик пуст (generation=0).")
    manifest_sha = str(gen_data["manifestSha256"])
    expected_rev = _review_revision(
        binding=str(draft["binding"]), draft_id=draft_id, generation=gen_num,
        manifest_sha256=manifest_sha, base_versions=gen_data["baseVersions"], session_scope=owner_session,
    )
    if expected_rev != review_revision:
        raise op_log.OpLogConflictError("Ревизия просмотра reviewRevision устарела или не соответствует текущей сессии.")

    all_ops, _ = _load_migration_state(draft)
    selected_ops = personalization_api.select_skill_migration_ops(all_ops, selected_ids)
    session = context_targets.TargetResolverSession(root)
    book = context_targets.load_context_book_for_session(root, session, now=now, require_scopes=True)
    if book.fatal:
        raise ValueError("damaged")
    scope_resolver = session.scope_checker(normalize_error_code=True)
    try:
        applied_rows = personalization_api.apply_skill_migration_ops(book, selected_ops, scope_resolver=scope_resolver, channel="owner_web")
    except ValueError as err:
        if str(err) in ("stale_revision", "conflict", "invalid_transition"):
            raise op_log.OpLogConflictError(f"{err}: состояние выбранных навыков изменилось перед применением.") from err
        raise

    if draft["status"] != "validated":
        draft_store.record_validation(
            root, draft_id, generation=gen_num, manifest_sha256=manifest_sha, ok=True, conflicts=[], warnings=[],
            diff_summary={"appliedCount": len(applied_rows)}, state_home=state_home,
        )
    skipped_count = len(all_ops) - len(selected_ops)
    by_action = personalization_api.count_skill_migration_by_action(selected_ops)
    draft_commit_meta = {
        "decision_id": uuid.uuid4().hex, "manifest_sha256": manifest_sha, "review_revision": review_revision,
        "owner_actor": owner_actor, "interface": interface, "session_id": owner_session,
        "request_id": request_id, "reason": draft.get("intent") or None,
    }
    entry_count_box: list[int] = [0]

    def _compact(oid: str, seq: int, _priv: bool) -> dict[str, Any]:
        return {
            "committed": True, "draftId": draft_id, "generation": gen_num, "kind": "skill_migration",
            "status": "committed", "opId": oid, "seq": seq, "requestId": request_id, "replayed": False,
            "appliedCount": len(applied_rows), "skippedCount": skipped_count, "byAction": by_action,
            "entryCount": entry_count_box[0], "canUndo": True,
        }

    def _pending(oid: str, seq: int) -> dict[str, Any]:
        return {
            "committed": True, "status": "applied_pending_history", "appliedPendingHistory": True,
            "draftId": draft_id, "generation": gen_num, "kind": "skill_migration", "opId": oid, "seq": seq,
            "requestId": request_id, "replayed": False, "appliedCount": len(applied_rows),
            "skippedCount": skipped_count, "entryCount": entry_count_box[0],
            "warning": "Изменения применены в хранилище, но журнал операций не подтвердил фиксацию. Выполните ops recover --apply.",
        }

    outcome, pending_history, _ = context_gate_apply.commit_context_journaled_tx(
        root, book, command="draft.commit", interface=interface, actor=actor, owner_confirmed=True,
        target_kind="skill_migration", target_id=draft_id,
        summary_extra={
            "draftId": draft_id, "generation": gen_num, "kind": "skill_migration",
            "appliedCount": len(applied_rows), "skippedCount": skipped_count, "byAction": by_action,
            "requestId": request_id, "requestFingerprint": fp,
        },
        request_id=request_id, fp=fp, build_receipt=_compact, pending_payload=_pending,
        entry_count_box=entry_count_box, draft_id=draft_id, generation=gen_num,
        draft_commit=draft_commit_meta, state_home=state_home,
    )
    if pending_history:
        return outcome
    res = {**_compact(outcome["opId"], outcome["seq"], False), "committedAt": outcome["committedAt"], "replayUntil": outcome["replayUntil"]}
    if outcome.get("cleanupWarning"):
        res["cleanupWarning"] = outcome["cleanupWarning"]
    return res


def pending_skill_migration_drafts(root: Path | str, *, state_home: Path | str | None = None) -> list[dict[str, Any]]:
    """Return compact summaries of open/validated/conflicted skill_migration drafts (read-only)."""
    vault_root = Path(root).expanduser().resolve()
    try:
        listing = draft_store.list_drafts(vault_root, kind="skill_migration", limit=20, offset=0, state_home=state_home)
    except (op_log.OpLogError, OSError, ValueError):
        return []
    active: list[dict[str, Any]] = []
    for item in listing.get("items") or ():
        if item.get("status") not in ("open", "validated", "conflicted"):
            continue
        ops, _ = _load_migration_state(item)
        active.append({
            "draftId": str(item["draftId"]),
            "status": str(item["status"]),
            "generation": int(item["generation"]),
            "summary": str(item.get("intent") or f"Миграция навыков ({len(ops)})"),
            "operationCount": len(ops),
            "byAction": personalization_api.count_skill_migration_by_action(ops),
            "updatedAt": str(item.get("updatedAt") or ""),
        })
    return active
