"""Atomic validated-only draft commit orchestration under strict write_lock -> SQLite order (Stage 1A.3)."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence
import uuid

from ..core import draft_store, op_log, primitives, storage
from ..inbox import api as inbox_api
from . import draft_tx, glossary_triage, ops_common, ops_recovery, skill_migration


def _commit_request_fingerprint(
    draft_id: str,
    review_revision: str,
    *,
    selected_ids: Sequence[str] | None = None,
    overrides: Mapping[str, Mapping[str, Any]] | None = None,
) -> str:
    payload: dict[str, Any] = {"command": "draft.commit", "draftId": draft_id, "reviewRevision": review_revision}
    if selected_ids is not None:
        payload["selectedIds"] = list(selected_ids)
    if overrides is not None:
        payload["overrides"] = {str(k): dict(v) for k, v in overrides.items()}
    return primitives.sha256_json(payload, ensure_ascii=True)


def _check_commit_authorization(
    root: Path,
    draft: Mapping[str, Any],
    *,
    interface: str,
    actor: str,
    owner_session: str | None,
    interactive_confirmed: bool,
) -> None:
    if draft.get("kind") == "glossary_triage":
        if interface != "web" or not isinstance(owner_session, str) or not owner_session.strip():
            raise ops_recovery.OpLogVisibilityError(
                "owner_review_required: применение разбора словаря требует подтверждения владельца в авторизованной веб-панели."
            )
        return
    if draft.get("kind") == "skill_migration":
        if interface != "web" or not isinstance(owner_session, str) or not owner_session.strip():
            raise ops_recovery.OpLogVisibilityError(
                "owner_review_required: применение пакета требует подтверждения владельца в авторизованной веб-панели."
            )
        return
    mode = draft["approvalMode"]
    if mode == "owner_review":
        if interface != "web" or not isinstance(owner_session, str) or not owner_session.strip():
            raise ops_recovery.OpLogVisibilityError(
                "owner_review_required: применение пакета требует подтверждения владельца в авторизованной веб-панели."
            )
    elif mode == "interactive":
        if interface not in ("cli", "web", "python") or actor != "manual":
            raise ops_recovery.OpLogVisibilityError(
                "owner_review_required: ИИ-клиент или неподдерживаемый канал не могут применить черновик."
            )
        if not (interactive_confirmed or (interface == "web" and isinstance(owner_session, str) and owner_session.strip())):
            raise ops_recovery.OpLogVisibilityError(
                "owner_review_required: требуется явное подтверждение после просмотра diff."
            )
        if not (interface == "web" and owner_session) and not draft_tx.interactive_mode_permitted(root):
            raise ops_recovery.OpLogVisibilityError(
                "owner_review_required: режим interactive не разрешён локальной настройкой Settings/Drafts.md."
            )
    else:
        raise ops_recovery.OpLogVisibilityError("owner_review_required: неизвестный режим подтверждения.")


def _check_replay_hit(
    root: Path,
    *,
    request_id: str,
    fp: str,
    state_home: Path | str | None,
) -> dict[str, Any] | None:
    cached = op_log.check_request(root, "draft.commit", request_id, fp, state_home=state_home)
    if cached is None:
        return None
    return ops_common.replay_simple_receipt(
        cached,
        incomplete_msg="Предыдущая попытка применения завершилась в состоянии INCOMPLETE.",
        aborted_msg="Предыдущая попытка применения была прервана (ABORTED). Используйте новый request_id.",
    )


def _verify_ready_draft_under_lock(
    root: Path,
    draft_id: str,
    *,
    review_revision: str,
    session_scope: str,
    interface: str,
    actor: str,
    owner_session: str | None,
    interactive_confirmed: bool,
    state_home: Path | str | None,
) -> dict[str, Any]:
    draft = draft_store.get_draft(root, draft_id, state_home=state_home)
    if draft is None:
        raise FileNotFoundError(f"Черновик не найден: {draft_id}")
    if draft.get("hasIncompleteOp"):
        raise ops_recovery.OpLogOutcomeUnknownError("Черновик заблокирован незавершённой операцией (INCOMPLETE). Выполните ops recover.")
    _check_commit_authorization(
        root, draft, interface=interface, actor=actor,
        owner_session=owner_session, interactive_confirmed=interactive_confirmed,
    )
    if draft["status"] != "validated":
        raise op_log.OpLogConflictError(f"Применить можно только подтверждённый черновик (validated), текущее состояние: {draft['status']}.")
    gen_num = int(draft["generation"])
    gen_data, val_data = draft.get("generationData"), draft.get("validation")
    if gen_num <= 0 or gen_data is None or val_data is None or not val_data.get("ok"):
        raise op_log.OpLogConflictError("Отсутствует актуальная проверка поколения для применения.")
    manifest_sha = str(gen_data["manifestSha256"])
    if str(val_data["manifestSha256"]) != manifest_sha:
        raise op_log.OpLogConflictError("Результат проверки не соответствует текущему манифесту черновика.")
    expected_rev = draft_tx.compute_review_revision(
        binding=draft["binding"], draft_id=draft_id, generation=gen_num,
        manifest_sha256=manifest_sha, base_versions=gen_data["baseVersions"], session_scope=session_scope,
    )
    if expected_rev != review_revision:
        raise op_log.OpLogConflictError("Ревизия просмотра reviewRevision устарела или не соответствует текущей сессии.")
    manifest = list(gen_data["manifest"])
    ops_recovery.reconcile_before_write(
        root,
        candidate_paths=[str(item["rel_path"]) for item in manifest],
        candidate_target_ids=list(gen_data.get("claimedIds") or ()),
        state_home=state_home,
    )
    live_check = draft_tx.validate_draft(
        root, draft_id, gen_num, persist=False, session_scope=session_scope, personal=True, state_home=state_home,
    )
    if not live_check["ok"]:
        draft_store.record_validation(
            root, draft_id, generation=gen_num, manifest_sha256=manifest_sha,
            ok=False, conflicts=live_check["conflicts"], warnings=live_check["warnings"],
            diff_summary=live_check["diffSummary"], state_home=state_home,
        )
        msg = live_check["conflicts"][0]["message"] if live_check["conflicts"] else "Условия черновика изменились перед применением."
        raise op_log.OpLogConflictError(msg)
    live_private = bool(live_check["private"])
    if live_private and (interface != "web" or not isinstance(owner_session, str) or not owner_session.strip()):
        raise ops_recovery.OpLogVisibilityError(
            "owner_review_required: черновик затрагивает личные данные и требует подтверждения владельца в веб-панели."
        )
    out = dict(draft)
    out["private"] = live_private
    return out


def _build_commit_payload(
    root: Path,
    draft: Mapping[str, Any],
    *,
    state_home: Path | str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[tuple[Any, ...]], dict[Path, str], str | None]:
    gen_data = draft["generationData"]
    is_inbox = draft["kind"] == "inbox_batch"
    archive_copy, orig_digest = draft_tx.inbox_tx_policy_args(draft, gen_data) if is_inbox else (True, None)
    entries: list[dict[str, Any]] = []
    guards: list[dict[str, Any]] = []
    tx_ops: list[tuple[Any, ...]] = []
    tx_reasons: dict[Path, str] = {}
    for item in gen_data["manifest"]:
        rel = str(item["rel_path"])
        b_sha, a_sha = item.get("before_sha"), item.get("after_sha")
        b_bytes = draft_store.read_blob(root, b_sha, state_home=state_home) if b_sha else None
        a_bytes = draft_store.read_blob(root, a_sha, state_home=state_home) if a_sha else None
        after_digest = primitives.sha256_bytes(a_bytes) if a_bytes is not None else None
        e_reason, _ = draft_tx.entry_tx_reason_and_hash(
            rel, str(item["action"]), b_bytes, after_digest,
            kind=draft["kind"], archive_copy=archive_copy, orig_digest=orig_digest,
        )
        disk_p = storage.inside_vault(root, rel)
        if e_reason is not None:
            tx_reasons[disk_p] = e_reason
        skip_blob = is_inbox and (
            rel.startswith("Sources/Originals/")
            or item.get("record_kind") == "inbox_original"
            or (rel.startswith(("Inbox/", "Archive/Inbox/")) and orig_digest is not None and (b_sha == orig_digest or a_sha == orig_digest))
        )
        entry = {
            "rel_path": rel, "record_kind": item.get("record_kind"), "record_id": item.get("record_id"),
            "action": item["action"], "before_bytes": b_bytes, "after_bytes": a_bytes,
            "paired_path": item.get("paired_path"), "private": bool(item.get("private") or draft.get("private")),
            **({"skip_blob": True} if skip_blob else {}),
        }
        entries.append(entry)
        guards.extend(ops_common.build_file_guards([entry]))
        if draft["kind"] == "weekly_review" and item.get("record_id"):
            guards.append({"guard_type": "incoming_links_empty", "target_kind": item.get("record_kind"), "target_id": item.get("record_id"), "rel_path": rel, "expected": {"recordId": item.get("record_id"), "relPath": rel}})
        paired = item.get("paired_path")
        tx_ops.append((disk_p, b_bytes, a_bytes, storage.inside_vault(root, str(paired))) if paired else (disk_p, b_bytes, a_bytes))
    if is_inbox:
        seen_src: set[str] = set()
        for g in gen_data.get("guards") or ():
            gtype, exp, grel = g.get("guard_type"), g.get("expected") or {}, str(g.get("rel_path") or "")
            if gtype == "original_verified" and grel and exp.get("sha256") and grel not in seen_src:
                guards.append({"guard_type": "source_revision", "target_kind": "inbox_original", "target_id": str(exp["sha256"]),
                               "rel_path": grel, "expected": {"path": grel, "sha256": str(exp["sha256"])}})
                seen_src.add(grel)
            elif gtype == "source_revision" and grel and exp.get("sha256") and grel not in seen_src:
                guards.append({"guard_type": "source_revision", "target_kind": g.get("target_kind"), "target_id": g.get("target_id"),
                               "rel_path": grel, "expected": {"path": grel, "sha256": str(exp["sha256"])}})
                seen_src.add(grel)
    return entries, guards, tx_ops, tx_reasons, orig_digest


def commit_draft(
    vault_root: Path | str,
    draft_id: str,
    *,
    review_revision: str,
    request_id: str,
    owner_session: str | None = None,
    interactive_confirmed: bool = False,
    actor: str = "manual",
    interface: str = "cli",
    owner_actor: str = "owner",
    selected_ids: Sequence[str] | None = None,
    overrides: Mapping[str, Mapping[str, Any]] | None = None,
    state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Commit a validated draft via ops_recovery.commit_journaled_tx with strict lock ordering."""
    if not isinstance(draft_id, str) or not draft_id.strip():
        raise ValueError("Укажите корректный draft_id.")
    if not isinstance(review_revision, str) or not review_revision.strip():
        raise ValueError("Укажите корректный review_revision.")
    ops_common.validate_request_id(request_id, required=True, message="Для применения черновика требуется корректный request_id.")
    if interface not in op_log.OP_INTERFACES or actor not in op_log.OP_ACTORS or type(interactive_confirmed) is not bool:
        raise ValueError("Некорректные параметры применения черновика.")

    root = Path(vault_root).expanduser().resolve()
    session_scope = owner_session or ""
    fp = _commit_request_fingerprint(draft_id, review_revision, selected_ids=selected_ids, overrides=overrides)
    with ops_recovery.translate_op_log_errors():
        pre_draft = draft_store.get_draft(root, draft_id, state_home=state_home)
        if pre_draft is None:
            raise FileNotFoundError(f"Черновик не найден: {draft_id}")
        if pre_draft.get("hasIncompleteOp"):
            raise ops_recovery.OpLogOutcomeUnknownError("Черновик заблокирован незавершённой операцией (INCOMPLETE). Выполните ops recover.")
        _check_commit_authorization(
            root, pre_draft, interface=interface, actor=actor,
            owner_session=owner_session, interactive_confirmed=interactive_confirmed,
        )
        if pre_draft["kind"] == "skill_migration":
            if overrides is not None:
                raise ValueError("Параметр overrides поддерживается только для черновика glossary_triage.")
        elif pre_draft["kind"] != "glossary_triage" and (selected_ids is not None or overrides is not None):
            raise ValueError("Параметры selectedIds и overrides поддерживаются только для черновика glossary_triage.")

    with storage.write_lock(root), ops_recovery.translate_op_log_errors():
        replay_hit = _check_replay_hit(root, request_id=request_id, fp=fp, state_home=state_home)
        if replay_hit is not None:
            return replay_hit
        if pre_draft["kind"] == "glossary_triage":
            result = glossary_triage.commit_glossary_triage_draft(
                root, draft_id, review_revision=review_revision, request_id=request_id, fp=fp,
                owner_session=owner_session, actor=actor, interface=interface, owner_actor=owner_actor,
                selected_ids=selected_ids, overrides=overrides, state_home=state_home,
            )
            if result.get("appliedPendingHistory"):
                return result
        elif pre_draft["kind"] == "skill_migration":
            result = skill_migration.commit_skill_migration_draft(
                root, draft_id, review_revision=review_revision, request_id=request_id, fp=fp,
                owner_session=owner_session, actor=actor, interface=interface, owner_actor=owner_actor,
                selected_ids=selected_ids, state_home=state_home,
            )
            if result.get("appliedPendingHistory"):
                return result
        else:
            draft = _verify_ready_draft_under_lock(
                root, draft_id, review_revision=review_revision, session_scope=session_scope,
                interface=interface, actor=actor, owner_session=owner_session,
                interactive_confirmed=interactive_confirmed, state_home=state_home,
            )
            entries, guards, tx_ops, tx_reasons, tx_original_hash = _build_commit_payload(root, draft, state_home=state_home)
            gen_num = int(draft["generation"])
            manifest_sha = str(draft["generationData"]["manifestSha256"])
            target_id = str(draft.get("targetKey") or draft_id)
            primary_rel = str(entries[0]["rel_path"]) if entries else None
            summary = {"action": "draft.commit", "draftId": draft_id, "generation": gen_num, "kind": draft["kind"],
                       "entryCount": len(entries), "requestId": request_id, "requestFingerprint": fp}
            draft_commit_meta = {
                "decision_id": uuid.uuid4().hex, "manifest_sha256": manifest_sha, "review_revision": review_revision,
                "owner_actor": owner_actor, "interface": interface, "session_id": owner_session,
                "request_id": request_id, "reason": draft.get("intent") or None,
            }

            def _compact(oid: str, seq: int, _priv: bool) -> dict[str, Any]:
                return {
                    "committed": True, "draftId": draft_id, "generation": gen_num, "kind": draft["kind"],
                    "status": "committed", "opId": oid, "seq": seq, "requestId": request_id, "replayed": False,
                    "entryCount": len(entries), "path": primary_rel,
                    "issueId": target_id if draft["kind"] == "weekly_review" else None,
                    **({"sourceId": target_id, "originalPreserved": True} if draft["kind"] == "inbox_batch" else {}),
                }

            def _pending(oid: str, seq: int) -> dict[str, Any]:
                return {
                    "committed": True, "status": "applied_pending_history", "appliedPendingHistory": True,
                    "draftId": draft_id, "generation": gen_num, "kind": draft["kind"], "opId": oid, "seq": seq,
                    "requestId": request_id, "replayed": False, "entryCount": len(entries), "path": primary_rel,
                    "issueId": target_id if draft["kind"] == "weekly_review" else None,
                    **({"sourceId": target_id, "originalPreserved": True} if draft["kind"] == "inbox_batch" else {}),
                    "warning": "Изменения применены в хранилище, но журнал операций не подтвердил фиксацию. Выполните ops recover --apply.",
                }

            outcome, pending_history = ops_recovery.commit_journaled_tx(
                root, command="draft.commit", interface=interface, actor=actor, owner_confirmed=True,
                target_kind=draft["kind"], target_id=target_id, summary=summary, entries=entries, guards=guards,
                tx_ops=tx_ops, request_id=request_id, request_fingerprint=fp, build_receipt=_compact,
                pending_history_payload=_pending, draft_id=draft_id, generation=gen_num,
                draft_commit=draft_commit_meta, private=bool(draft["private"]),
                tx_original_hash=tx_original_hash, tx_reasons=tx_reasons or None, state_home=state_home,
            )
            if pending_history:
                return outcome
            if draft["kind"] == "inbox_batch":
                inbox_api.cleanup_draft_work(root, draft_id)
            result = {**_compact(outcome["opId"], outcome["seq"], False), "committedAt": outcome["committedAt"], "replayUntil": outcome["replayUntil"]}
            if outcome.get("cleanupWarning"):
                result["cleanupWarning"] = outcome["cleanupWarning"]

    search_warn = ops_common.refresh_search_best_effort(root)
    if search_warn is not None:
        result["searchWarning"] = search_warn
    return result
