"""Glossary batch ops, TTL auto-archive, transactional glossary-triage drafts, and opt-in reject-proposed."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any, Callable, Iterator, Mapping, Sequence
import uuid

from ..core import draft_store, evidence, op_log, primitives, storage
from ..personalization import api as personalization_api
from . import ops_common, ops_recovery, ops_visibility

_BACKGROUND_MODE: ContextVar[bool] = ContextVar("second_brain_background_mode", default=False)
_LINE_SUFFIX_RE = re.compile(r":\d+(?:-\d+)?$")
_BULK_COMMAND_MAP: dict[str, str] = {
    "bulk_archive": "glossary.bulk_archive",
    "bulk_defer": "glossary.bulk_defer",
    "archive_stale": "glossary.auto_archive",
}


@contextmanager
def background_execution() -> Iterator[None]:
    """Mark the current execution context as background/scheduled (forbidding agent reject-proposed)."""
    token = _BACKGROUND_MODE.set(True)
    try:
        yield
    finally:
        _BACKGROUND_MODE.reset(token)


def is_background_mode() -> bool:
    """Return True when running inside a scheduled/background job."""
    return bool(_BACKGROUND_MODE.get() or os.environ.get("SECOND_BRAIN_BACKGROUND_MODE") == "1")


def _review_revision(
    *, binding: str, draft_id: str, generation: int, manifest_sha256: str,
    base_versions: Mapping[str, Any], session_scope: str = "",
) -> str:
    return primitives.sha256_json({
        "binding": binding, "draftId": draft_id, "generation": generation,
        "manifestSha256": manifest_sha256, "baseVersions": dict(base_versions), "session": session_scope,
    })


def _collect_context_ids(root: Path) -> frozenset[str]:
    try:
        book = personalization_api.load_context_book(root, require_scopes=False, use_lock=False)
    except (OSError, ValueError):
        return frozenset()
    return frozenset(book.items.keys())


def _strip_source_rel(raw: str) -> str:
    text = raw.strip()
    if text.startswith("![[") and text.endswith("]]"):
        text = text[3:-2].strip()
    elif text.startswith("[[") and text.endswith("]]"):
        text = text[2:-2].strip()
    text = text.split("|", 1)[0].strip()
    text = text.split("#", 1)[0].strip()
    return _LINE_SUFFIX_RE.sub("", text).strip().replace("\\", "/")


def _check_original_private(root: Path, rel: str, vis_cache: dict[Path, Any]) -> None:
    for cand in (rel, f"{rel}.md") if not rel.lower().endswith(".md") else (rel,):
        if evidence.is_original_path(cand):
            digest = evidence.match_original_digest(ops_visibility.norm_rel(cand))
            if not digest or ops_visibility.is_original_source_private(root, digest, cache=vis_cache):
                raise ValueError("restricted_source")


def validate_triage_sources(root: Path, sources: Sequence[str], *, require_exists: bool = True) -> None:
    """Reject private/restricted source paths without data leak and verify open vault files exist."""
    vis_cache: dict[Path, Any] = {}
    for raw in sources:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("invalid_fields")
        rel = _strip_source_rel(raw)
        parts = PurePosixPath(rel).parts
        if not rel or rel.startswith(("/", "~")) or rel.endswith("/") or ".." in parts or any(p.startswith(".") for p in parts):
            raise ValueError("restricted_source")
        if ops_visibility.is_private_path(rel) or ops_visibility.is_private_path(f"{rel}.md"):
            raise ValueError("restricted_source")
        try:
            disk_path = storage.inside_vault(root, rel)
            canon_rel = disk_path.relative_to(root).as_posix()
            if ops_visibility.is_private_path(canon_rel) or ops_visibility.is_private_path(f"{canon_rel}.md"):
                raise ValueError("restricted_source")
            ops_common.check_no_vault_symlink(root, canon_rel)
        except (ValueError, op_log.OpLogConflictError, OSError) as exc:
            raise ValueError("restricted_source") from exc
        _check_original_private(root, canon_rel, vis_cache)
        if not require_exists or (disk_path.is_file() and not disk_path.is_symlink()):
            continue
        if not canon_rel.lower().endswith(".md"):
            rel_md = f"{canon_rel}.md"
            if ops_visibility.is_private_path(rel_md):
                raise ValueError("restricted_source")
            try:
                disk_path_md = storage.inside_vault(root, rel_md)
                ops_common.check_no_vault_symlink(root, rel_md)
            except (ValueError, op_log.OpLogConflictError, OSError) as exc:
                raise ValueError("restricted_source") from exc
            if disk_path_md.is_file() and not disk_path_md.is_symlink():
                continue
        raise ValueError("missing_source")


def build_glossary_tx_payload(
    root: Path,
    updates: Sequence[tuple[Path, bytes | None, bytes | None]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[tuple[Any, ...]]]:
    """Convert GlossaryBook.prepare_publish() updates into journaled tx entries, guards, and tx_ops."""
    entries: list[dict[str, Any]] = []
    tx_ops: list[tuple[Any, ...]] = []
    for path, before, after in sorted(updates, key=lambda u: u[0].relative_to(root).as_posix()):
        rel = path.relative_to(root).as_posix()
        action = "create" if before is None else ("delete" if after is None else "update")
        entries.append({
            "rel_path": rel, "record_kind": "glossary_term",
            "record_id": path.stem if path.stem != "control" else "control",
            "action": action, "before_bytes": before, "after_bytes": after,
            "paired_path": None, "private": True,
        })
        tx_ops.append((path, before, after))
    return entries, ops_common.build_file_guards(entries), tx_ops


def _commit_glossary_batch_tx(
    root: Path, book: Any, *, command: str, interface: str, actor: str, owner_confirmed: bool,
    target_kind: str, target_id: str, summary_extra: Mapping[str, Any], request_id: str | None, fp: str,
    build_receipt: Callable[[str, int, bool], dict[str, Any]], pending_payload: Callable[[str, int], dict[str, Any]],
    entry_count_box: list[int] | None = None, draft_id: str | None = None, generation: int | None = None,
    draft_commit: Mapping[str, Any] | None = None, state_home: Path | str | None = None,
) -> tuple[dict[str, Any], bool, int]:
    updates, _ = book.prepare_publish()
    entries, guards, tx_ops = build_glossary_tx_payload(root, updates)
    if entry_count_box is not None:
        entry_count_box[0] = len(entries)
    ops_recovery.reconcile_before_write(
        root,
        candidate_paths=[e["rel_path"] for e in entries],
        candidate_target_ids=[e["record_id"] for e in entries if e["record_id"]],
        state_home=state_home,
    )
    summary = {"action": command, "entryCount": len(entries), **summary_extra}
    outcome, pending = ops_recovery.commit_journaled_tx(
        root, command=command, interface=interface, actor=actor, owner_confirmed=owner_confirmed,
        target_kind=target_kind, target_id=target_id, summary=summary, entries=entries,
        guards=guards, tx_ops=tx_ops, request_id=request_id, request_fingerprint=fp,
        build_receipt=build_receipt, pending_history_payload=pending_payload,
        draft_id=draft_id, generation=generation, draft_commit=draft_commit,
        private=True, state_home=state_home,
    )
    return outcome, pending, len(entries)


def apply_owner_glossary_bulk(
    root: Path | str, payload: Mapping[str, Any], revision: str, *,
    channel: str = "owner_web", now: str | None = None, state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Apply owner bulk_archive / bulk_defer / archive_stale atomically with ONE undoable opId."""
    action = str(payload.get("action") or "")
    if action not in _BULK_COMMAND_MAP:
        raise ValueError("invalid_fields")
    if not isinstance(revision, str):
        raise ValueError("stale_revision")
    via = personalization_api.map_glossary_channel(channel)
    vault_root = Path(root).expanduser().resolve()
    resolver = personalization_api.make_vault_scope_resolver(vault_root)
    cmd, iface = _BULK_COMMAND_MAP[action], ("web" if channel == "owner_web" else "cli")

    with storage.write_lock(vault_root), ops_recovery.translate_op_log_errors():
        book = personalization_api.load_glossary(vault_root, now=now, scope_resolver=resolver, require_scopes=True, use_lock=False)
        if book.fatal:
            raise ValueError("damaged")
        if revision != book.revision():
            raise ValueError("stale_revision")
        res = personalization_api.dispatch_glossary_owner_action(book, payload, via, resolver)
        if not book.changes:
            return {**res, "revision": book.revision(), "opId": None, "canUndo": False, "dataOnly": True}
        fp = primitives.sha256_json({"command": cmd, "revision": revision, "count": res["count"]}, ensure_ascii=True)
        outcome, pending, _ = _commit_glossary_batch_tx(
            vault_root, book, command=cmd, interface=iface, actor="manual", owner_confirmed=True,
            target_kind="glossary_batch", target_id=f"glossary_batch:{action}",
            summary_extra={"count": res["count"]}, request_id=None, fp=fp,
            build_receipt=lambda oid, seq, _p: {"opId": oid, "seq": seq, "count": res["count"], "action": action},
            pending_payload=lambda oid, seq: {
                **res, "revision": book.revision(), "opId": oid, "seq": seq, "canUndo": False,
                "status": "applied_pending_history", "appliedPendingHistory": True, "dataOnly": True,
            },
            state_home=state_home,
        )
        if pending:
            return outcome
    ops_common.refresh_search_best_effort(vault_root)
    return {**res, "revision": book.revision(), "opId": outcome["opId"], "canUndo": True, "dataOnly": True}


def plan_expired_glossary_archive(root: Path | str, *, now: str | None = None) -> dict[str, Any]:
    """Read-only deterministic count of expired proposed glossary items for health-check dry-run."""
    vault_root = Path(root).expanduser().resolve()
    with storage.vault_lock(vault_root, write=False):
        book = personalization_api.load_glossary(vault_root, now=now, require_scopes=False, use_lock=False)
        if not book.initialized or book.fatal:
            return {"enabled": False, "count": 0, "ids": []}
        settings = book.settings()
        if not settings["autoArchiveExpired"] or settings["proposedTtlDays"] <= 0:
            return {"enabled": False, "count": 0, "ids": []}
        stale_ids = personalization_api.list_stale_proposed_ids(book)
        return {"enabled": True, "count": len(stale_ids), "ids": stale_ids}


def auto_archive_expired_glossary(
    root: Path | str, *, now: str | None = None, state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Atomically archive expired proposed glossary items in ONE undoable opId (local_only)."""
    vault_root = Path(root).expanduser().resolve()
    try:
        planned = plan_expired_glossary_archive(vault_root, now=now)
    except (OSError, ValueError, storage.ConflictError):
        return {"archivedCount": 0, "opId": None, "canUndo": False}
    if not planned["enabled"] or planned["count"] == 0:
        return {"archivedCount": 0, "opId": None, "canUndo": False}
    with storage.write_lock(vault_root), ops_recovery.translate_op_log_errors():
        book = personalization_api.load_glossary(vault_root, now=now, require_scopes=False, use_lock=False)
        if not book.initialized or book.fatal:
            return {"archivedCount": 0, "opId": None, "canUndo": False}
        settings = book.settings()
        if not settings["autoArchiveExpired"] or settings["proposedTtlDays"] <= 0:
            return {"archivedCount": 0, "opId": None, "canUndo": False}
        stale_ids = personalization_api.list_stale_proposed_ids(book)
        if not stale_ids:
            return {"archivedCount": 0, "opId": None, "canUndo": False}
        archived = personalization_api.archive_proposed_ids(book, stale_ids, via="scheduled", archive_reason="expired_unreviewed")
        fp = primitives.sha256_json({"command": "glossary.auto_archive", "now": book.now, "ids": stale_ids}, ensure_ascii=True)
        outcome, pending, _ = _commit_glossary_batch_tx(
            vault_root, book, command="glossary.auto_archive", interface="scheduled", actor="ai",
            owner_confirmed=False, target_kind="glossary_batch", target_id="glossary_auto_archive",
            summary_extra={"count": len(archived), "ttlDays": settings["proposedTtlDays"]},
            request_id=None, fp=fp,
            build_receipt=lambda oid, seq, _p: {"opId": oid, "seq": seq, "archivedCount": len(archived)},
            pending_payload=lambda oid, seq: {
                "archivedCount": len(archived), "opId": oid, "canUndo": False,
                "status": "applied_pending_history", "appliedPendingHistory": True,
            },
            state_home=state_home,
        )
        if pending:
            return outcome
    return {"archivedCount": len(archived), "opId": outcome["opId"], "canUndo": True}


def _load_triage_state(draft: Mapping[str, Any]) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    scope = draft.get("scope")
    raw_gt = scope.get("glossaryTriage") if isinstance(scope, Mapping) else None
    if not isinstance(raw_gt, Mapping):
        return [], {}
    ops = [dict(o) for o in (raw_gt.get("operations") or ()) if isinstance(o, Mapping)]
    receipts = {str(k): dict(v) for k, v in (raw_gt.get("receipts") or {}).items() if isinstance(v, Mapping)}
    return ops, receipts


def stage_glossary_triage_draft(
    vault_root: Path | str, *, draft_id: str, generation: int, payload: Mapping[str, Any],
    state_home: Path | str | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Validate and stage a batch of glossary-triage operations onto generation N -> N+1."""
    if not isinstance(draft_id, str) or not draft_id.strip() or type(generation) is not int or generation < 0:
        raise ValueError("invalid_fields")
    allowed, req_id, raw_ops = personalization_api.parse_glossary_triage_payload(payload)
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
        if draft["kind"] != "glossary_triage":
            raise ValueError(f"Черновик {draft_id} относится к сценарию {draft['kind']}, а не glossary_triage.")
        existing_ops, receipts = _load_triage_state(draft)
        if req_id in receipts:
            if receipts[req_id].get("fingerprint") != payload_fp:
                raise ValueError("request_id_conflict")
            return dict(receipts[req_id]["response"])
        if draft["status"] in ("committing", "committed", "discarded"):
            raise op_log.OpLogConflictError(f"Нельзя подготовить поколение в состоянии {draft['status']}.")
        if draft["generation"] != generation:
            raise op_log.OpLogConflictError(f"Устаревшее поколение черновика: ожидалось {generation}, текущее {draft['generation']}.")
        if len(existing_ops) + len(raw_ops) > personalization_api.GLOSSARY_MAX_BULK_ITEMS:
            raise ValueError("draft_size_limit_exceeded")

    resolver = personalization_api.make_vault_scope_resolver(root)
    with storage.vault_lock(root, write=False):
        book = personalization_api.load_glossary(root, now=now, scope_resolver=resolver, require_scopes=True, use_lock=False)
        if book.fatal:
            raise ValueError("damaged")
        context_ids = _collect_context_ids(root)
        seen_ids = {str(o["proposedId"]) for o in existing_ops}
        staged_ops, warnings = [], []
        for raw_op in raw_ops:
            norm_op, explicit_sources, op_warnings = personalization_api.validate_glossary_triage_op(
                raw_op, book, resolver, context_ids=context_ids,
            )
            if (pid := str(norm_op["proposedId"])) in seen_ids:
                raise ValueError("duplicate_target")
            if explicit_sources:
                validate_triage_sources(root, explicit_sources, require_exists=True)
            if norm_op["action"] == "approve" and norm_op.get("sources"):
                validate_triage_sources(root, norm_op["sources"], require_exists=bool(explicit_sources))
            seen_ids.add(pid)
            staged_ops.append(norm_op)
            warnings.extend(op_warnings)

        all_ops = [*existing_ops, *staged_ops]
        if personalization_api.find_glossary_intra_draft_conflicts(all_ops, book):
            raise ValueError("intra_draft_conflict")
        personalization_api.apply_glossary_triage_ops(book, all_ops, via="owner_web", resolver=resolver)
        entries, guards, _ = build_glossary_tx_payload(root, book.prepare_publish()[0])
        claimed_ids = sorted(
            {str(op["proposedId"]) for op in all_ops}
            | {str(op["targetActiveId"]) for op in all_ops if op.get("targetActiveId")}
        )
        base_versions = {str(op["proposedId"]): str(op["proposedRevision"]) for op in all_ops}
        for op in all_ops:
            if op.get("targetActiveId"):
                base_versions[str(op["targetActiveId"])] = str(op["targetActiveRevision"])

    response: dict[str, Any] = {
        "status": "staged", "draftId": draft_id, "generation": generation + 1, "approvalMode": "owner_review",
        "stagedInCall": len(staged_ops), "totalStaged": len(all_ops),
        "byAction": personalization_api.count_glossary_triage_by_action(all_ops),
        "warnings": warnings, "conflicts": [],
    }
    new_scope = {
        **(draft.get("scope") or {}),
        "glossaryTriage": {
            "operations": all_ops,
            "receipts": {**receipts, req_id: {"fingerprint": payload_fp, "generation": generation + 1, "response": response}},
        },
    }
    review_items = [
        {"item_kind": "warning", "status": "open", "title": str(w["message"]), "details": {"blocking": False, **w}}
        for w in warnings
    ]
    with ops_recovery.translate_op_log_errors():
        draft_store.stage_generation(
            root, draft_id, expected_generation=generation, entries=entries, guards=guards,
            base_versions=base_versions, claimed_ids=claimed_ids, summary=f"Разбор словаря: {len(all_ops)} операций",
            target_key=draft_id, scope=new_scope, private=True, review_items=review_items, state_home=state_home,
        )
    return response


def validate_glossary_triage_draft(
    root: Path, draft: Mapping[str, Any], target_gen: int, *, persist: bool = False,
    session_scope: str = "", personal: bool = False, state_home: Path | str | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Validate a glossary_triage draft generation against live GlossaryBook revisions."""
    del personal
    draft_id, gen_data = str(draft["draftId"]), draft["generationData"]
    manifest_sha = str(gen_data["manifestSha256"])
    ops, _ = _load_triage_state(draft)
    resolver = personalization_api.make_vault_scope_resolver(root)
    conflicts: list[dict[str, Any]] = []
    if draft.get("hasIncompleteOp"):
        conflicts.append({"code": "incomplete_operation", "message": "Черновик заблокирован незавершённой операцией (INCOMPLETE)."})
    if storage.tx_journal(root).exists() or storage.tx_journal(root).is_symlink():
        conflicts.append({"code": "pending_journal", "message": "Есть незавершённая файловая транзакция (PENDING_JOURNAL)."})
    if not ops:
        conflicts.append({"code": "empty_manifest", "message": "Черновик разбора словаря не содержит операций."})
    with storage.vault_lock(root, write=False):
        book = personalization_api.load_glossary(root, now=now, scope_resolver=resolver, require_scopes=True, use_lock=False)
        if book.fatal:
            conflicts.append({"code": "damaged", "message": "Реестр словаря повреждён."})
        elif ops:
            conflicts.extend(personalization_api.evaluate_glossary_triage_rows(book, ops)[1])

    warnings = [
        {"itemId": r["itemId"], "kind": r["itemKind"], "status": r["status"], "title": r["title"]}
        for r in (draft.get("reviewItems") or ()) if r["itemKind"] == "warning"
    ]
    diff_summary = {"entryCount": len(gen_data["manifest"]), "totalOperations": len(ops),
                    "byAction": personalization_api.count_glossary_triage_by_action(ops)}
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


def build_glossary_triage_diff(root: Path, draft: Mapping[str, Any], *, now: str | None = None) -> dict[str, Any]:
    """Build structured glossaryTriage diff payload (safe for CLI & Web UI)."""
    ops, _ = _load_triage_state(draft)
    resolver = personalization_api.make_vault_scope_resolver(root)
    with storage.vault_lock(root, write=False):
        directions, projects = personalization_api.list_vault_scopes(root)
        book = personalization_api.load_glossary(root, now=now, scope_resolver=resolver, require_scopes=True, use_lock=False)
        if book.fatal:
            raise ValueError("damaged")
        return personalization_api.evaluate_glossary_triage_rows(book, ops, directions=directions, projects=projects)[0]


def commit_glossary_triage_draft(
    root: Path, draft_id: str, *, review_revision: str, request_id: str, fp: str,
    owner_session: str | None, actor: str, interface: str, owner_actor: str,
    selected_ids: Sequence[str] | None = None, overrides: Mapping[str, Mapping[str, Any]] | None = None,
    state_home: Path | str | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Selectively or fully commit a glossary_triage draft under write_lock with ONE undoable opId."""
    if interface != "web" or not isinstance(owner_session, str) or not owner_session.strip():
        raise ops_recovery.OpLogVisibilityError("owner_review_required: применение разбора словаря требует подтверждения владельца в веб-панели.")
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

    all_ops, _ = _load_triage_state(draft)
    selected_ops, clean_overrides = personalization_api.select_glossary_triage_ops(all_ops, selected_ids, overrides)
    resolver = personalization_api.make_vault_scope_resolver(root)
    book = personalization_api.load_glossary(root, now=now, scope_resolver=resolver, require_scopes=True, use_lock=False)
    if book.fatal:
        raise ValueError("damaged")
    try:
        applied_rows = personalization_api.apply_glossary_triage_ops(
            book, selected_ops, via="owner_web", resolver=resolver, overrides=clean_overrides,
        )
    except ValueError as err:
        if (code := str(err)) in ("stale_revision", "intra_draft_conflict", "duplicate", "alias_exists"):
            raise op_log.OpLogConflictError(f"{code}: состояние выбранных терминов изменилось перед применением.") from err
        raise

    if draft["status"] != "validated":
        draft_store.record_validation(
            root, draft_id, generation=gen_num, manifest_sha256=manifest_sha, ok=True, conflicts=[], warnings=[],
            diff_summary={"appliedCount": len(applied_rows)}, state_home=state_home,
        )
    skipped_count = len(all_ops) - len(selected_ops)
    by_action = personalization_api.count_glossary_triage_by_action(selected_ops)
    draft_commit_meta = {
        "decision_id": uuid.uuid4().hex, "manifest_sha256": manifest_sha, "review_revision": review_revision,
        "owner_actor": owner_actor, "interface": interface, "session_id": owner_session,
        "request_id": request_id, "reason": draft.get("intent") or None,
    }
    entry_count_box: list[int] = [0]

    def _compact(oid: str, seq: int, _priv: bool) -> dict[str, Any]:
        return {
            "committed": True, "draftId": draft_id, "generation": gen_num, "kind": "glossary_triage",
            "status": "committed", "opId": oid, "seq": seq, "requestId": request_id, "replayed": False,
            "appliedCount": len(applied_rows), "skippedCount": skipped_count, "byAction": by_action,
            "entryCount": entry_count_box[0], "canUndo": True,
        }

    def _pending(oid: str, seq: int) -> dict[str, Any]:
        return {
            "committed": True, "status": "applied_pending_history", "appliedPendingHistory": True,
            "draftId": draft_id, "generation": gen_num, "kind": "glossary_triage", "opId": oid, "seq": seq,
            "requestId": request_id, "replayed": False, "appliedCount": len(applied_rows),
            "skippedCount": skipped_count, "entryCount": entry_count_box[0],
            "warning": "Изменения применены в хранилище, но журнал операций не подтвердил фиксацию. Выполните ops recover --apply.",
        }

    outcome, pending_history, entry_count = _commit_glossary_batch_tx(
        root, book, command="draft.commit", interface=interface, actor=actor, owner_confirmed=True,
        target_kind="glossary_triage", target_id=draft_id,
        summary_extra={
            "draftId": draft_id, "generation": gen_num, "kind": "glossary_triage",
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


def _partition_reject_targets(
    root: Path, book: Any, items: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    valid, skipped = [], []
    context_ids: frozenset[str] | None = None
    for it in items:
        pid = str(it["proposedId"])
        rec = book.items.get(pid)
        if rec is None:
            context_ids = _collect_context_ids(root) if context_ids is None else context_ids
            raise ValueError("invalid_target_status" if pid in context_ids else "missing")
        if book.status(rec) == "needs_review":
            raise ValueError("needs_review")
        if rec["status"] != "proposed":
            raise ValueError("invalid_target_status")
        if book.revisions.get(pid) != it["proposedRevision"]:
            skipped.append({"proposedId": pid, "code": "stale_revision", "currentRevision": book.revisions.get(pid, "")})
        else:
            valid.append(dict(it))
    return valid, skipped


def glossary_reject_proposed(
    vault_root: Path | str, payload: Mapping[str, Any], *,
    background_mode: bool = False, state_home: Path | str | None = None, now: str | None = None,
) -> dict[str, Any]:
    """Opt-in agent rejection of proposed glossary items (proposed -> archived, ONE undoable opId)."""
    if background_mode or is_background_mode():
        raise ValueError("background_mode_forbidden")
    allowed, do_apply, req_id, items = personalization_api.parse_glossary_reject_payload(
        payload, personalization_api.validate_glossary_reject_item,
    )
    if not allowed:
        return {"status": "disabled", "errorCode": "agent_reject_disabled"}
    root = Path(vault_root).expanduser().resolve()

    if not do_apply:
        with storage.vault_lock(root, write=False):
            book = personalization_api.load_glossary(root, now=now, require_scopes=False, use_lock=False)
            if book.fatal:
                raise ValueError("damaged")
            if not book.control["enabled"] or not book.settings()["allowAgentRejectProposed"]:
                return {"status": "disabled", "errorCode": "agent_reject_disabled"}
            valid, skipped = _partition_reject_targets(root, book, items)
            return {
                "status": "preview", "dryRun": True, "canApply": bool(valid),
                "plannedCount": len(valid), "skippedConflicts": skipped, "dataOnly": True,
            }

    assert req_id is not None
    fp = primitives.sha256_json({"command": "glossary.reject_proposed", "items": items}, ensure_ascii=True)
    with storage.write_lock(root), ops_recovery.translate_op_log_errors():
        cached = op_log.check_request(root, "glossary.reject_proposed", req_id, fp, state_home=state_home)
        if cached is not None:
            return ops_common.replay_simple_receipt(
                cached,
                incomplete_msg="Предыдущая операция отклонения завершилась в состоянии INCOMPLETE.",
                aborted_msg="Предыдущая операция отклонения была прервана (ABORTED). Используйте новый requestId.",
            )
        book = personalization_api.load_glossary(root, now=now, require_scopes=False, use_lock=False)
        if book.fatal:
            raise ValueError("damaged")
        if not book.control["enabled"] or not book.settings()["allowAgentRejectProposed"]:
            return {"status": "disabled", "errorCode": "agent_reject_disabled"}
        valid, skipped = _partition_reject_targets(root, book, items)
        if not valid:
            return {
                "status": "archived", "opId": None, "canUndo": False,
                "archivedCount": 0, "skippedConflicts": skipped, "requestId": req_id, "dataOnly": True,
            }
        valid_ids = [str(it["proposedId"]) for it in valid]
        personalization_api.archive_proposed_ids(book, valid_ids, via="agent_cli", archive_reason="agent_triage_rejected")

        def _compact(oid: str, seq: int, _priv: bool) -> dict[str, Any]:
            return {
                "status": "archived", "opId": oid, "seq": seq, "canUndo": True,
                "archivedCount": len(valid_ids), "skippedConflicts": skipped,
                "requestId": req_id, "replayed": False, "dataOnly": True,
            }

        def _pending(oid: str, seq: int) -> dict[str, Any]:
            return {
                "status": "applied_pending_history", "appliedPendingHistory": True,
                "opId": oid, "seq": seq, "canUndo": False, "archivedCount": len(valid_ids),
                "skippedConflicts": skipped, "requestId": req_id, "dataOnly": True,
            }

        outcome, pending, _ = _commit_glossary_batch_tx(
            root, book, command="glossary.reject_proposed", interface="cli", actor="ai",
            owner_confirmed=False, target_kind="glossary_batch", target_id=f"glossary_reject:{req_id}",
            summary_extra={"count": len(valid_ids), "skippedCount": len(skipped), "requestId": req_id, "requestFingerprint": fp},
            request_id=req_id, fp=fp, build_receipt=_compact, pending_payload=_pending, state_home=state_home,
        )
        if pending:
            return outcome
    return _compact(outcome["opId"], outcome["seq"], False)


def pending_glossary_triage_drafts(root: Path | str, *, state_home: Path | str | None = None) -> list[dict[str, Any]]:
    """Return compact summaries of open/validated/conflicted glossary_triage drafts (read-only)."""
    vault_root = Path(root).expanduser().resolve()
    try:
        listing = draft_store.list_drafts(vault_root, kind="glossary_triage", limit=20, offset=0, state_home=state_home)
    except (op_log.OpLogError, OSError, ValueError):
        return []
    active: list[dict[str, Any]] = []
    for item in listing.get("items") or ():
        if item.get("status") not in ("open", "validated", "conflicted"):
            continue
        ops, _ = _load_triage_state(item)
        active.append({
            "draftId": str(item["draftId"]), "status": str(item["status"]),
            "generation": int(item["generation"]), "intent": str(item.get("intent") or ""),
            "operationCount": len(ops), "totalOperations": len(ops),
            "byAction": personalization_api.count_glossary_triage_by_action(ops),
            "updatedAt": str(item.get("updatedAt") or ""),
        })
    return active
