"""Lock-free draft creation, staging, diffing, validation, discard, and pruning (Stage 1A.3)."""
from __future__ import annotations

import difflib
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Mapping
from urllib.parse import urlsplit

from ..core import draft_store, op_log, storage
from ..inbox import api as inbox_api
from ..planning import api as planning
from ..reports import api as reports_api
from . import ops_recovery, ops_visibility

SUPPORTED_SCENARIOS = frozenset({"weekly_review", "inbox_batch"})
_SCENARIO_ALIASES = {"weekly-review": "weekly_review", "weekly_review": "weekly_review",
                     "inbox-batch": "inbox_batch", "inbox_batch": "inbox_batch"}
_DRAFT_POLICY_PATH = "Settings/Drafts.md"
_WEEKLY_FORMAT_PATH = "Settings/Formats/Weekly.md"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_URL_HOST_RE = re.compile(r"https?://([^\s/)\]>\"']+)")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize_scenario(scenario: str) -> str:
    if not isinstance(scenario, str) or scenario not in _SCENARIO_ALIASES:
        raise ValueError(f"Неподдерживаемый сценарий черновика: {scenario}")
    return _SCENARIO_ALIASES[scenario]


def interactive_mode_permitted(vault_root: Path | str) -> bool:
    """Return True only when Settings/Drafts.md exists, is a safe regular file, and sets allow_interactive: true."""
    root = Path(vault_root).resolve()
    try:
        path = storage.inside_vault(root, _DRAFT_POLICY_PATH)
        if os.path.islink(path) or not path.exists() or not path.is_file():
            return False
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return False
    if not lines or lines[0].strip() != "---" or "---" not in [ln.strip() for ln in lines[1:]]:
        return False
    end_idx = next(i for i, ln in enumerate(lines[1:], 1) if ln.strip() == "---")
    parsed: dict[str, str] = {}
    for line in lines[1:end_idx]:
        key, sep, value = line.partition(":")
        if sep:
            try:
                parsed[key.strip()] = storage.parse_scalar(value)
            except ValueError:
                return False
    return parsed.get("allow_interactive", "").lower() == "true"


def compute_review_revision(
    *, binding: str, draft_id: str, generation: int, manifest_sha256: str,
    base_versions: Mapping[str, Any], session_scope: str = "",
) -> str:
    """Compute a deterministic reviewRevision bound to instance, draft, generation, manifest, base versions, and session."""
    payload = {"binding": binding, "draftId": draft_id, "generation": generation,
               "manifestSha256": manifest_sha256, "baseVersions": dict(base_versions), "session": session_scope}
    return _sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def _utf8_chunk(raw: bytes, *, offset: int, limit: int) -> dict[str, Any]:
    total = len(raw)
    if offset >= total:
        return {"text": "", "offset": offset, "nextOffset": total, "limit": limit, "total": total, "truncated": False}
    start = offset
    while start < total and (raw[start] & 0xC0) == 0x80:
        start += 1
    end = min(total, start + limit)
    if end < total:
        while end > start and (raw[end] & 0xC0) == 0x80:
            end -= 1
        if end == start:
            end = start + 1
            while end < total and (raw[end] & 0xC0) == 0x80:
                end += 1
    return {"text": raw[start:end].decode("utf-8"), "offset": start, "nextOffset": end, "limit": limit, "total": total, "truncated": end < total}


def _check_no_symlink(root: Path, rel_path: str) -> None:
    cur = root
    for part in Path(rel_path).parts:
        cur = cur / part
        if os.path.islink(cur):
            raise op_log.OpLogConflictError(f"Символическая ссылка в пути хранилища: {rel_path}")


def _verify_exact_case(root: Path, rel_path: str) -> bool:
    cur = root
    for part in Path(rel_path).parts:
        if not os.path.lexists(cur / part):
            return True
        if os.path.islink(cur / part) or part not in os.listdir(cur):
            return False
        cur = cur / part
    return True


def create_draft(
    vault_root: Path | str, *, scenario: str, intent: str = "", approval_mode: str | None = None,
    actor: str = "manual", interface: str = "cli", source_job: str | None = None,
    job_key: str | None = None, target_key: str | None = None, scope: Mapping[str, Any] | None = None,
    state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Create an empty (generation=0) transactional draft with trusted-entrypoint approval enforcement."""
    kind = normalize_scenario(scenario)
    root = Path(vault_root).expanduser().resolve()
    if actor not in draft_store.DRAFT_ACTORS or interface not in draft_store.DRAFT_INTERFACES:
        raise ValueError("Некорректные значения actor или interface.")
    if source_job is not None or interface == "scheduled":
        effective_mode = "owner_review"
    elif approval_mode is None or approval_mode == "owner_review":
        effective_mode = "owner_review"
    elif approval_mode == "interactive":
        if interface not in ("cli", "web", "python") or actor != "manual":
            raise ops_recovery.OpLogVisibilityError("owner_review_required: режим interactive запрещён для фонового задания или ИИ-клиента.")
        if not interactive_mode_permitted(root):
            raise ops_recovery.OpLogVisibilityError("owner_review_required: режим interactive не разрешён локальной настройкой Settings/Drafts.md.")
        effective_mode = "interactive"
    else:
        raise ValueError("Некорректный режим подтверждения черновика: укажите owner_review или interactive.")
    with ops_recovery.translate_op_log_errors():
        draft = draft_store.create_draft(
            root, kind=kind, actor=actor, interface=interface, approval_mode=effective_mode,
            intent=intent, source_job=source_job, job_key=job_key, target_key=target_key, scope=scope, state_home=state_home,
        )
    return {**draft, "scenario": kind}


def _require_mutable_draft(
    root: Path, draft_id: str, generation: int, *, expected_kind: str, state_home: Path | str | None = None,
) -> dict[str, Any]:
    if not isinstance(draft_id, str) or not draft_id.strip():
        raise ValueError("Укажите корректный идентификатор черновика draft_id.")
    if type(generation) is not int or generation < 0:
        raise ValueError("Параметр generation должен быть целым числом >= 0.")
    with ops_recovery.translate_op_log_errors():
        draft = draft_store.get_draft(root, draft_id, state_home=state_home, allow_binding_mismatch=True)
        if draft is None:
            raise FileNotFoundError(f"Черновик не найден: {draft_id}")
        if draft.get("bindingMismatch"):
            raise storage.ConflictError("Привязка локального журнала операций не совпадает с каталогом. Выполните ops detach.")
        if draft.get("hasIncompleteOp"):
            raise ops_recovery.OpLogOutcomeUnknownError("Черновик заблокирован незавершённой операцией (INCOMPLETE). Выполните ops recover.")
        if draft["kind"] != expected_kind:
            raise ValueError(f"Черновик {draft_id} относится к сценарию {draft['kind']}, а не {expected_kind}.")
        if draft["status"] in ("committing", "committed", "discarded"):
            raise op_log.OpLogConflictError(f"Нельзя подготовить поколение в состоянии {draft['status']}.")
        if draft["generation"] != generation:
            raise op_log.OpLogConflictError(f"Устаревшее поколение черновика: ожидалось {generation}, текущее {draft['generation']}.")
        return draft


def stage_weekly_review_draft(
    vault_root: Path | str, plan_id: str, *, draft_id: str, generation: int,
    start: str | None = None, end: str | None = None, timezone_name: str = "UTC",
    gantt_url: str | None = None, previous: str | None = None, state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Stage generation N+1 for a closed-plan weekly review without mutating the live vault."""
    root = Path(vault_root).expanduser().resolve()
    _require_mutable_draft(root, draft_id, generation, expected_kind="weekly_review", state_home=state_home)
    plan_res = reports_api.prepare_weekly_review_plan(
        root, plan_id, start=start, end=end, timezone_name=timezone_name, gantt_url=gantt_url, previous=previous, for_draft=True,
    )
    if plan_res.get("replayed"):
        return {**plan_res["issue"], "saved": True, "staged": False, "replayed": True}

    rel_path, issue_id = str(plan_res["relPath"]), str(plan_res["issueId"])
    content_bytes, detail = bytes(plan_res["contentBytes"]), dict(plan_res["detail"])
    policy = ops_visibility.VaultVisibilityPolicy(root)
    entry: dict[str, Any] = {
        "rel_path": rel_path, "record_kind": "weekly_review", "record_id": issue_id,
        "action": "create", "before_bytes": None, "after_bytes": content_bytes, "paired_path": None,
    }
    is_private = policy.classify_operation(command="weekly_review", target_kind="weekly_review", target_id=issue_id, entries=[entry])
    if not is_private:
        cache: dict[Path, Any] = {}
        is_private = any(ops_visibility.is_source_private(root, ref, cache=cache) for ref in (plan_res.get("sourceRefs") or ()))
    entry["private"] = is_private
    review_items = [
        {"item_kind": "warning", "status": "open",
         "title": "Источник требует сверки" if is_private else str(w.get("text", "Предупреждение")),
         "details": {"blocking": False, "warningIndex": idx, "sourceCount": len(w.get("sources") or ())}}
        for idx, w in enumerate(plan_res.get("warnings") or ())
    ]
    with ops_recovery.translate_op_log_errors():
        staged = draft_store.stage_generation(
            root, draft_id, expected_generation=generation, entries=[entry],
            guards=plan_res["guards"], base_versions=plan_res["baseVersions"],
            claimed_ids=plan_res["claimedIds"], summary=str(detail["title"]), target_key=issue_id,
            scope={"planId": plan_id, "start": detail["start"], "end": detail["end"], "timezone": detail["timezone"], "relPath": rel_path, "issueId": issue_id},
            private=is_private, review_items=review_items, state_home=state_home,
        )
    return {**detail, "draftId": draft_id, "generation": staged["generation"], "status": staged["status"],
            "staged": True, "saved": False, "replayed": False, "path": rel_path, "private": is_private, "summary": str(detail["title"])}


def _load_inbox_draft(
    root: Path, draft_id: str, generation: int, *, state_home: Path | str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]] | None, dict[str, Any] | None, dict[str, bytes] | None, dict[str, Any] | None]:
    draft = _require_mutable_draft(root, draft_id, generation, expected_kind="inbox_batch", state_home=state_home)
    gen_data = draft.get("generationData")
    if generation > 0 and gen_data is not None:
        with ops_recovery.translate_op_log_errors():
            prior_manifest = list(gen_data["manifest"])
            prior_blobs = {
                str(it["rel_path"]): draft_store.read_blob(root, str(it["after_sha"]), state_home=state_home)
                for it in prior_manifest if it.get("after_sha") is not None
            }
        return draft, prior_manifest, dict(gen_data["baseVersions"]), prior_blobs, dict(draft.get("scope") or {})
    return draft, None, None, None, None


def prepare_inbox_draft_chunk(
    vault_root: Path | str, *, draft_id: str, generation: int, path: str | None = None, start_line: int | None = None,
    window_size: int = 40, overlap: int = 5, direction: str | None = None, include_krs: bool = True,
    include_catalog: str | bool = "auto", max_chars: int | None = None, state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Prepare one Inbox chunk window against generation N's staged overlay without incrementing N."""
    root = Path(vault_root).expanduser().resolve()
    draft, p_man, p_base, p_blobs, p_scope = _load_inbox_draft(root, draft_id, generation, state_home=state_home)
    return inbox_api.prepare_inbox_draft_chunk(
        root, draft_id=draft_id, generation=generation, vault_binding=draft["binding"], path=path, start_line=start_line,
        window_size=window_size, overlap=overlap, direction=direction, include_krs=include_krs, include_catalog=include_catalog,
        max_chars=max_chars, prior_manifest=p_man, prior_base_versions=p_base, prior_blobs=p_blobs, prior_scope=p_scope,
    )


def apply_inbox_draft_chunk(
    vault_root: Path | str, *, draft_id: str, generation: int, chunk_id: str, actions: list[dict[str, Any]],
    default_context: bool = False, suggestions: list[dict[str, Any]] | None = None, state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Apply one Inbox chunk window onto generation N's overlay and stage generation N+1."""
    root = Path(vault_root).expanduser().resolve()
    draft, p_man, p_base, p_blobs, p_scope = _load_inbox_draft(root, draft_id, generation, state_home=state_home)
    staged_res = inbox_api.apply_inbox_draft_chunk(
        root, draft_id=draft_id, generation=generation, chunk_id=chunk_id, actions=actions, default_context=default_context,
        suggestions=suggestions, vault_binding=draft["binding"], prior_manifest=p_man, prior_base_versions=p_base,
        prior_blobs=p_blobs, prior_scope=p_scope,
    )
    entries = [dict(e) for e in staged_res["entries"]]
    policy = ops_visibility.VaultVisibilityPolicy(root)
    is_private = bool(staged_res.get("private")) or policy.classify_operation(
        command="inbox_batch", target_kind="inbox_batch", target_id=str(staged_res["targetKey"]), entries=entries,
    )
    if not is_private:
        cache: dict[Path, Any] = {}
        is_private = any(ops_visibility.is_source_private(root, ref, cache=cache) for ref in (staged_res.get("sourceRefs") or ()))
    if is_private:
        for e in entries:
            e["private"] = True
    with ops_recovery.translate_op_log_errors():
        staged = draft_store.stage_generation(
            root, draft_id, expected_generation=generation, entries=entries, guards=staged_res["guards"],
            base_versions=staged_res["baseVersions"], claimed_ids=staged_res["claimedIds"], summary=str(staged_res["summary"]),
            target_key=str(staged_res["targetKey"]), scope=staged_res["scope"], private=is_private,
            staged_dir_rel=staged_res.get("stagedDirRel"), review_items=staged_res.get("reviewItems") or (), state_home=state_home,
        )
    return {**staged_res["response"], "status": staged["status"], "private": is_private, "summary": str(staged_res["summary"])}


def inbox_tx_policy_args(draft: Mapping[str, Any], gen_data: Mapping[str, Any]) -> tuple[bool, str | None]:
    archive_copy = bool((draft.get("scope") or {}).get("archiveCopy", True))
    orig_hash = (draft.get("scope") or {}).get("revision") or draft.get("targetKey")
    for g in gen_data.get("guards") or ():
        if g.get("guard_type") == "archive_copy_setting":
            archive_copy = bool((g.get("expected") or {}).get("archiveCopy", archive_copy))
        elif g.get("guard_type") == "original_verified":
            orig_hash = (g.get("expected") or {}).get("sha256") or orig_hash
    return archive_copy, str(orig_hash) if orig_hash else None


def entry_tx_reason_and_hash(
    rel: str, action: str, b_bytes: bytes | None, after_digest: str | None,
    *, kind: str, archive_copy: bool, orig_digest: str | None,
) -> tuple[str | None, str | None]:
    if kind != "inbox_batch":
        return None, (after_digest if b_bytes is None else None)
    if rel.startswith("Inbox/") and action == "delete":
        return ("inbox_archive_move" if archive_copy else "inbox_consume_original_verified"), orig_digest
    if rel.startswith("Archive/Inbox/") and action == "create":
        return "inbox_archive_move", after_digest
    if rel.startswith("Sources/Arrivals/") and action == "create":
        return "inbox_arrival", after_digest
    if rel.startswith("Sources/Originals/") and action == "create":
        return None, after_digest
    return None, (after_digest if b_bytes is None else None)


def _check_weekly_review_guards(root: Path, gen_data: Mapping[str, Any], staged_bytes: bytes, conflicts: list[dict[str, Any]]) -> None:
    rel_path, issue_id = str(gen_data["manifest"][0]["rel_path"]), str(gen_data["manifest"][0].get("record_id") or "")
    try:
        rec, _ = storage.parse_record(Path(rel_path), staged_bytes, kinds=("weekly_review",), optional_scalars=(*storage.WEEKLY_REPORT_FIELDS, "closed_at"))
        if rec["id"] != issue_id:
            conflicts.append({"code": "schema_mismatch", "relPath": rel_path, "message": "ID карточки в черновике не совпадает с манифестом."})
    except (ValueError, storage.UnmanagedMarkdown) as error:
        conflicts.append({"code": "schema_invalid", "relPath": rel_path, "message": f"Некорректная схема выпуска: {error}"})
    for match in _URL_HOST_RE.finditer(staged_bytes.decode("utf-8", errors="replace")):
        if (urlsplit(match.group(0)).hostname or "").strip("[]").lower() in _LOOPBACK_HOSTS:
            conflicts.append({"code": "ephemeral_gantt_url_forbidden", "relPath": rel_path, "message": "В черновике обзора обнаружена запрещённая локальная ссылка."})
            break
    try:
        for existing in reports_api.published_issues(root):
            if existing["id"] == issue_id:
                conflicts.append({"code": "duplicate_issue_id", "relPath": existing["path"], "message": f"Выпуск с ID {issue_id} уже опубликован в {existing['path']}."})
                break
    except (OSError, ValueError, storage.ConflictError) as error:
        conflicts.append({"code": "catalog_error", "relPath": rel_path, "message": str(error)})

    for guard in gen_data.get("guards") or ():
        gtype, exp = guard.get("guard_type"), guard.get("expected") or {}
        if gtype == "plan_closed":
            p_rel, p_id = str(exp.get("path", "")), str(exp.get("id", ""))
            try:
                p_path = storage.inside_vault(root, p_rel)
                if p_path.is_symlink() or not p_path.is_file() or _sha256(p_path.read_bytes()) != exp.get("sha256"):
                    conflicts.append({"code": "plan_changed", "relPath": p_rel, "message": "Карточка закрытого плана изменилась или удалена."})
                    continue
                view = planning.Planning(root).view(p_id)
                if view["status"] != "closed" or view.get("closedAt") != exp.get("closedAt"):
                    conflicts.append({"code": "plan_not_closed", "relPath": p_rel, "message": "План больше не находится в закрытом состоянии."})
            except (OSError, ValueError, FileNotFoundError, storage.ConflictError):
                conflicts.append({"code": "plan_missing", "relPath": p_rel, "message": "Не удалось проверить карточку плана."})
        elif gtype == "template_format":
            f_rel, exp_sha = str(exp.get("path", _WEEKLY_FORMAT_PATH)), exp.get("sha256")
            try:
                f_path = storage.inside_vault(root, f_rel)
                if exp_sha is None and os.path.lexists(f_path):
                    conflicts.append({"code": "template_changed", "relPath": f_rel, "message": f"Появился файл шаблона {f_rel}."})
                elif exp_sha is not None and (f_path.is_symlink() or not f_path.is_file() or _sha256(f_path.read_bytes()) != exp_sha):
                    conflicts.append({"code": "template_changed", "relPath": f_rel, "message": f"Шаблон {f_rel} изменился или удалён."})
            except (OSError, ValueError):
                conflicts.append({"code": "template_changed", "relPath": f_rel, "message": f"Не удалось проверить шаблон {f_rel}."})
        elif gtype == "previous_issue":
            for pk, sk in (("path", "sha256"), ("planPath", "planSha256")):
                if exp.get(pk):
                    try:
                        pp = storage.inside_vault(root, str(exp[pk]))
                        if pp.is_symlink() or not pp.is_file() or _sha256(pp.read_bytes()) != exp.get(sk):
                            conflicts.append({"code": "previous_issue_changed", "relPath": str(exp[pk]), "message": "Предыдущий выпуск или его план изменились."})
                    except (OSError, ValueError):
                        conflicts.append({"code": "previous_issue_changed", "relPath": str(exp[pk]), "message": "Не удалось проверить предыдущий выпуск."})
        elif gtype == "source_revision":
            s_rel = str(exp.get("path", ""))
            try:
                sp = storage.inside_vault(root, s_rel)
                if sp.is_symlink() or not sp.is_file() or _sha256(sp.read_bytes()) != exp.get("sha256"):
                    conflicts.append({"code": "source_changed", "relPath": s_rel, "message": f"Файл-основание изменился или удалён: {s_rel}"})
            except (OSError, ValueError):
                conflicts.append({"code": "source_changed", "relPath": s_rel, "message": f"Не удалось проверить файл-основание: {s_rel}"})


def validate_draft(
    vault_root: Path | str, draft_id: str, generation: int | None = None, *, persist: bool = False,
    session_scope: str = "", personal: bool = False, state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Validate a draft generation lock-free (persist=False) or persist validation status (persist=True)."""
    if type(persist) is not bool or type(personal) is not bool:
        raise ValueError("Параметры persist и personal должны быть логическими значениями.")
    root = Path(vault_root).expanduser().resolve()
    with ops_recovery.translate_op_log_errors():
        draft = draft_store.get_draft(root, draft_id, generation=generation, state_home=state_home, allow_binding_mismatch=True)
        if draft is None:
            raise FileNotFoundError(f"Черновик не найден: {draft_id}")
        if draft.get("bindingMismatch"):
            raise storage.ConflictError("Привязка локального журнала операций не совпадает с каталогом. Выполните ops detach.")
        target_gen = int(draft["requestedGeneration"])
        if persist and draft["status"] in ("committing", "committed", "discarded"):
            raise op_log.OpLogConflictError(f"Нельзя проверять черновик в состоянии {draft['status']}.")
        if persist and draft.get("hasIncompleteOp"):
            raise ops_recovery.OpLogOutcomeUnknownError("Черновик заблокирован незавершённой операцией (INCOMPLETE). Выполните ops recover.")
        if target_gen == 0 or draft["generationData"] is None:
            if persist:
                raise op_log.OpLogConflictError("Черновик пуст (generation=0). Нельзя подтвердить пустой пакет.")
            rev0 = compute_review_revision(binding=draft["binding"], draft_id=draft_id, generation=0, manifest_sha256="", base_versions={}, session_scope=session_scope)
            c0 = [{"code": "empty_draft", "message": "Черновик пуст (generation=0)."}]
            return {"draftId": draft_id, "generation": 0, "manifestSha256": "", "rulesVersion": draft_store.RULES_VERSION,
                    "ok": False, "status": draft["status"], "persisted": False, "conflicts": c0, "errors": c0,
                    "warnings": [], "diffSummary": {"entryCount": 0}, "reviewRevision": rev0,
                    "private": ops_visibility.evaluate_draft_live_private(root, draft, state_home=state_home)}

        gen_data = draft["generationData"]
        manifest_sha, manifest = str(gen_data["manifestSha256"]), list(gen_data["manifest"])
        conflicts: list[dict[str, Any]] = []
        if draft.get("hasIncompleteOp"):
            conflicts.append({"code": "incomplete_operation", "message": "Черновик заблокирован незавершённой операцией (INCOMPLETE)."})
        if storage.tx_journal(root).exists() or storage.tx_journal(root).is_symlink():
            conflicts.append({"code": "pending_journal", "message": "Есть незавершённая файловая транзакция (PENDING_JOURNAL)."})
        if not manifest:
            conflicts.append({"code": "empty_manifest", "message": "Манифест поколения пуст."})

        policy_entries, staged_after_map, candidate_paths = [], {}, []
        archive_copy, orig_digest = inbox_tx_policy_args(draft, gen_data)
        for item in manifest:
            rel = str(item["rel_path"])
            candidate_paths.append(rel)
            b_sha, a_sha = item.get("before_sha"), item.get("after_sha")
            b_bytes = ops_visibility.read_draft_blob_safe(root, draft, rel, b_sha, state_home)
            a_bytes = ops_visibility.read_draft_blob_safe(root, draft, rel, a_sha, state_home)
            if a_bytes is not None:
                staged_after_map[rel] = a_bytes
            policy_entries.append({"rel_path": rel, "record_kind": item.get("record_kind"), "record_id": item.get("record_id"),
                                   "action": item["action"], "before_bytes": b_bytes, "after_bytes": a_bytes, "paired_path": item.get("paired_path")})
            after_digest = _sha256(a_bytes) if a_bytes is not None else a_sha
            e_reason, e_orig = entry_tx_reason_and_hash(
                rel, str(item["action"]), b_bytes, after_digest, kind=draft["kind"], archive_copy=archive_copy, orig_digest=orig_digest,
            )
            if not storage.tx_allowed_path(Path(rel), original_hash=e_orig, reason=e_reason, action=str(item["action"])):
                conflicts.append({"code": "disallowed_path", "relPath": rel, "message": f"Путь запрещён политикой транзакций: {rel}"})
            try:
                _check_no_symlink(root, rel)
                if not _verify_exact_case(root, rel):
                    conflicts.append({"code": "case_mismatch", "relPath": rel, "message": f"Несовпадение регистра пути: {rel}"})
                disk_path = storage.inside_vault(root, rel)
                if b_sha is None:
                    if os.path.lexists(disk_path):
                        conflicts.append({"code": "target_exists", "relPath": rel, "message": f"Целевой файл уже появился на диске: {rel}"})
                elif disk_path.is_symlink() or not disk_path.is_file() or _sha256(disk_path.read_bytes()) != b_sha:
                    conflicts.append({"code": "base_version_drift", "relPath": rel, "message": f"Базовая версия файла изменилась: {rel}"})
            except (op_log.OpLogConflictError, ValueError, OSError) as error:
                conflicts.append({"code": "path_error", "relPath": rel, "message": str(error)})

        if draft["kind"] == "weekly_review" and manifest and str(manifest[0]["rel_path"]) in staged_after_map:
            _check_weekly_review_guards(root, gen_data, staged_after_map[str(manifest[0]["rel_path"])], conflicts)
        elif draft["kind"] == "inbox_batch":
            conflicts.extend(inbox_api.check_inbox_batch_guards(root, manifest, gen_data.get("guards") or (), staged_blobs=staged_after_map))
        for ritem in draft.get("reviewItems") or ():
            if ritem["status"] == "open" and (ritem["itemKind"] in ("question", "conflict", "choice") or ritem["details"].get("blocking")):
                conflicts.append({"code": "unresolved_review_item", "itemId": ritem["itemId"], "message": f"Требуется решение по пункту: {ritem['title']}"})
        try:
            ops_recovery.check_incomplete_overlap(root, candidate_paths=candidate_paths, candidate_target_ids=gen_data.get("claimedIds") or (), state_home=state_home)
        except ops_recovery.OpLogOutcomeUnknownError as error:
            conflicts.append({"code": "incomplete_overlap", "message": str(error)})

        is_private = ops_visibility.evaluate_draft_live_private(root, draft, gen_data=gen_data, policy_entries=policy_entries, state_home=state_home)
        warnings = [{"itemId": r["itemId"], "kind": r["itemKind"], "status": r["status"],
                     "title": "[скрыто]" if (is_private and not personal) else r["title"]}
                    for r in (draft.get("reviewItems") or ()) if r["itemKind"] == "warning"]
        diff_summary = {"entryCount": len(manifest), "writeCount": len(gen_data["writeSet"]), "deleteCount": len(gen_data["deleteSet"])}
        ok = len(conflicts) == 0
        out_status = str(draft_store.record_validation(
            root, draft_id, generation=target_gen, manifest_sha256=manifest_sha,
            ok=ok, conflicts=conflicts, warnings=warnings, diff_summary=diff_summary, state_home=state_home,
        )["status"]) if persist else draft["status"]

        rev = compute_review_revision(binding=draft["binding"], draft_id=draft_id, generation=target_gen,
                                      manifest_sha256=manifest_sha, base_versions=gen_data["baseVersions"], session_scope=session_scope)
        safe_conflicts = ops_visibility.redact_conflicts(conflicts, private=is_private, include_personal=personal)
        return {"draftId": draft_id, "generation": target_gen, "manifestSha256": manifest_sha, "rulesVersion": draft_store.RULES_VERSION,
                "ok": ok, "status": out_status, "persisted": persist, "conflicts": safe_conflicts, "errors": safe_conflicts,
                "warnings": warnings, "diffSummary": diff_summary, "reviewRevision": rev, "private": is_private}


def list_drafts(
    vault_root: Path | str, *, status: str | None = None, kind: str | None = None,
    limit: int = 20, offset: int = 0, personal: bool = False,
    allow_binding_mismatch: bool = False, state_home: Path | str | None = None,
) -> dict[str, Any]:
    if type(personal) is not bool:
        raise ValueError("Параметр personal должен быть логическим значением.")
    root = Path(vault_root).expanduser().resolve()
    with ops_recovery.translate_op_log_errors():
        res = draft_store.list_drafts(root, status=status, kind=kind, limit=limit, offset=offset, state_home=state_home, allow_binding_mismatch=allow_binding_mismatch)
    cache: dict[Path, Any] = {}
    res["items"] = [
        ops_visibility.redact_draft_summary(
            item, personal=personal,
            live_private=ops_visibility.evaluate_draft_live_private(root, item, state_home=state_home, cache=cache),
        )
        for item in res["items"]
    ]
    return res


def show_draft(
    vault_root: Path | str, draft_id: str, *, generation: int | None = None, personal: bool = False,
    session_scope: str = "", allow_binding_mismatch: bool = False, state_home: Path | str | None = None,
) -> dict[str, Any]:
    if type(personal) is not bool:
        raise ValueError("Параметр personal должен быть логическим значением.")
    root = Path(vault_root).expanduser().resolve()
    with ops_recovery.translate_op_log_errors():
        draft = draft_store.get_draft(root, draft_id, generation=generation, state_home=state_home, allow_binding_mismatch=allow_binding_mismatch)
        if draft is None:
            raise FileNotFoundError(f"Черновик не найден: {draft_id}")
        gen_data, target_gen = draft.get("generationData"), int(draft["requestedGeneration"])
        is_private = ops_visibility.evaluate_draft_live_private(root, draft, gen_data=gen_data, state_home=state_home)
    manifest_sha = str(gen_data["manifestSha256"]) if gen_data else ""
    rev = compute_review_revision(binding=draft["binding"], draft_id=draft_id, generation=target_gen,
                                  manifest_sha256=manifest_sha, base_versions=gen_data["baseVersions"] if gen_data else {}, session_scope=session_scope)
    out = ops_visibility.redact_draft_summary(draft, personal=personal, live_private=is_private)
    if out["redacted"] and gen_data is not None:
        out["generationData"] = {"generation": gen_data["generation"], "manifestSha256": gen_data["manifestSha256"],
                                 "summary": "Операция черновика в личной области", "entryCount": len(gen_data["manifest"]),
                                 "createdAt": gen_data["createdAt"], "redacted": True}
    out["validation"] = ops_visibility.redact_validation(out.get("validation"), private=is_private, personal=personal)
    out["reviewItems"] = ops_visibility.redact_review_items(out.get("reviewItems") or (), private=is_private, personal=personal)
    out["decisions"] = ops_visibility.redact_decisions(out.get("decisions") or (), private=is_private, personal=personal)
    out.update({"reviewRevision": rev, "canCommit": draft["status"] == "validated" and target_gen > 0 and not draft.get("hasIncompleteOp"),
                "canDiscard": draft["status"] in ("open", "validated", "conflicted") and not draft.get("hasIncompleteOp")})
    return out


def diff_draft(
    vault_root: Path | str, draft_id: str, *, generation: int | None = None,
    limit: int = 20, offset: int = 0, diff_limit: int = 16384, diff_offset: int = 0,
    personal: bool = False, session_scope: str = "", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Return lock-free UTF-8 paged diff (before_live vs staged) and separated external conflicts."""
    if type(limit) is not int or not (1 <= limit <= 100) or type(offset) is not int or offset < 0:
        raise ValueError("Параметры limit (1..100) и offset (>=0) должны быть целыми числами.")
    if type(diff_limit) is not int or not (1 <= diff_limit <= 65536) or type(diff_offset) is not int or diff_offset < 0:
        raise ValueError("Параметры diff_limit (1..65536) и diff_offset (>=0) должны быть целыми числами.")
    root = Path(vault_root).expanduser().resolve()
    val = validate_draft(root, draft_id, generation, persist=False, session_scope=session_scope, personal=personal, state_home=state_home)
    with ops_recovery.translate_op_log_errors():
        draft = draft_store.get_draft(root, draft_id, generation=generation, state_home=state_home)
        assert draft is not None
        gen_data = draft.get("generationData")
        manifest = list(gen_data["manifest"]) if gen_data else []
        is_private, total = bool(val["private"]), len(manifest)
        entries_out, diff_chunks = [], []
        for item in manifest[offset:offset + limit]:
            rel = str(item["rel_path"])
            if is_private and not personal:
                entries_out.append({"relPath": "[скрытый путь]", "action": item["action"], "recordKind": item.get("record_kind"), "private": True, "redacted": True})
                continue
            entries_out.append({"relPath": rel, "action": item["action"], "recordKind": item.get("record_kind"),
                                "recordId": item.get("record_id"), "beforeSha": item.get("before_sha"),
                                "afterSha": item.get("after_sha"), "private": bool(item.get("private")), "redacted": False})
            b_raw = ops_visibility.read_draft_blob_safe(root, draft, rel, item.get("before_sha"), state_home)
            a_raw = ops_visibility.read_draft_blob_safe(root, draft, rel, item.get("after_sha"), state_home)
            dl = list(difflib.unified_diff(
                b_raw.decode("utf-8", errors="replace").splitlines(keepends=True) if b_raw is not None else [],
                a_raw.decode("utf-8", errors="replace").splitlines(keepends=True) if a_raw is not None else [],
                fromfile=f"a/{rel}", tofile=f"b/{rel}",
            ))
            if dl:
                diff_chunks.append("".join(dl))
    diff_obj = (
        {"suppressed": True, "reason": "Содержимое скрыто политикой приватности.", "text": "", "offset": diff_offset, "nextOffset": diff_offset, "limit": diff_limit, "total": 0, "truncated": False}
        if (is_private and not personal)
        else {"suppressed": False, **_utf8_chunk(("\n".join(diff_chunks)).encode("utf-8"), offset=diff_offset, limit=diff_limit)}
    )
    return {
        "draftId": draft_id, "kind": draft["kind"], "scope": {} if (is_private and not personal) else (draft.get("scope") or {}),
        "generation": val["generation"], "status": draft["status"],
        "approvalMode": draft["approvalMode"], "ownerReviewRequired": draft["approvalMode"] == "owner_review" or (is_private and not personal),
        "private": is_private, "redacted": is_private and not personal, "manifestSha256": val["manifestSha256"],
        "reviewRevision": val["reviewRevision"], "entries": entries_out, "total": total,
        "truncated": offset + len(entries_out) < total, "limit": limit, "offset": offset,
        "nextOffset": offset + len(entries_out) if offset + len(entries_out) < total else None,
        "diff": diff_obj, "conflicts": val["conflicts"], "externalConflicts": val["conflicts"],
        "warnings": val["warnings"],
        "reviewItems": ops_visibility.redact_review_items(draft.get("reviewItems") or (), private=is_private, personal=personal),
    }


def discard_draft(
    vault_root: Path | str, draft_id: str, *, review_revision: str, reason: str = "",
    owner_session: str | None = None, actor: str = "manual", interface: str = "cli",
    owner_actor: str = "owner", state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Discard an open, validated, or conflicted draft with exact reviewRevision verification."""
    if not isinstance(review_revision, str) or not review_revision.strip():
        raise ValueError("Укажите корректный reviewRevision.")
    if actor not in op_log.OP_ACTORS or interface not in op_log.OP_INTERFACES:
        raise ValueError("Некорректные значения actor или interface.")
    root = Path(vault_root).expanduser().resolve()
    session_scope = owner_session or ""
    with ops_recovery.translate_op_log_errors():
        draft = draft_store.get_draft(root, draft_id, state_home=state_home)
        if draft is None:
            raise FileNotFoundError(f"Черновик не найден: {draft_id}")
        if draft.get("hasIncompleteOp"):
            raise ops_recovery.OpLogOutcomeUnknownError("Черновик заблокирован незавершённой операцией (INCOMPLETE). Выполните ops recover.")
        gen_data, gen_num = draft.get("generationData"), int(draft["generation"])
        manifest_sha = str(gen_data["manifestSha256"]) if gen_data else ""
        expected_rev = compute_review_revision(
            binding=draft["binding"], draft_id=draft_id, generation=gen_num,
            manifest_sha256=manifest_sha, base_versions=gen_data["baseVersions"] if gen_data else {}, session_scope=session_scope,
        )
        if expected_rev != review_revision:
            raise op_log.OpLogConflictError("Ревизия просмотра reviewRevision устарела или не соответствует черновику.")
        res = draft_store.discard_draft(
            root, draft_id, expected_generation=gen_num, expected_manifest_sha256=manifest_sha,
            review_revision=review_revision, owner_actor=owner_actor, interface=interface,
            session_id=owner_session, reason=reason, state_home=state_home,
        )
    if draft["kind"] == "inbox_batch":
        inbox_api.cleanup_draft_work(root, draft_id)
    return res


def resolve_draft_item(vault_root: Path | str, draft_id: str, item_id: str, *, status: str = "resolved", resolution: Mapping[str, Any] | None = None, state_home: Path | str | None = None) -> dict[str, Any]:
    with ops_recovery.translate_op_log_errors():
        return draft_store.resolve_review_item(Path(vault_root).expanduser().resolve(), draft_id, item_id, status=status, resolution=resolution, state_home=state_home)


def prune_drafts(vault_root: Path | str, *, older_than_days: int = 14, stale_reminder_days: int = 30, apply_revision: str | None = None, state_home: Path | str | None = None) -> dict[str, Any]:
    with ops_recovery.translate_op_log_errors():
        return draft_store.prune_drafts(Path(vault_root).expanduser().resolve(), older_than_days=older_than_days, stale_reminder_days=stale_reminder_days, apply_revision=apply_revision, state_home=state_home)


def pending_drafts_summary(vault_root: Path | str, *, state_home: Path | str | None = None) -> dict[str, Any]:
    root = Path(vault_root).expanduser().resolve()
    summary = draft_store.pending_drafts_summary(root, state_home=state_home)
    items = summary.get("items") or []
    if not items or summary.get("draftReadError"):
        return summary
    cache: dict[Path, Any] = {}
    updated_items: list[dict[str, Any]] = []
    for item in items:
        copy = dict(item)
        if not copy.get("private"):
            with ops_recovery.translate_op_log_errors():
                loaded = draft_store.get_draft(root, str(copy["draftId"]), state_home=state_home)
            if loaded is not None and ops_visibility.evaluate_draft_live_private(root, loaded, gen_data=loaded.get("generationData"), state_home=state_home, cache=cache):
                copy["private"] = True
                copy["intent"] = "[скрыто]"
        updated_items.append(copy)
    summary["items"] = updated_items
    return summary
