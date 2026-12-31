"""Step execution and batch apply orchestration for Inbox review."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Sequence

from . import batch_models, inbox, inbox_archive, inbox_core, intake_history, linked_targets, receipt_visibility, routing
from .batch_models import (
    Action, Journal, RevisionChain, format_batch_result, load_input, normalize_actions, sha256_hex, source_bytes,
)
from ..core import state_store, storage
from ..core.types import IntakeStepError
from ..people import api as people, visibility_api


def transcribe_attachment(root: Path, source: Mapping[str, str], text: str) -> dict[str, str]:
    folder = storage.inside_vault(root, "Inbox/Transcripts")
    if folder.exists() and not folder.is_dir():
        raise storage.ConflictError("Путь Inbox/Transcripts занят файлом. Уточните расположение расшифровки.")
    folder.mkdir(exist_ok=True)
    path = storage.inside_vault(folder, source["id"] + ".md")
    link = storage.markdown_link("исходного вложения", root / source["path"], folder)
    body = (f"# Расшифровка {link}\n\n" + text).encode("utf-8")
    with storage.staged_write(path, body) as staged:
        try:
            storage.link_exclusive(staged, path)
        except FileExistsError:
            if not path.is_file() or path.is_symlink() or path.read_bytes() != body:
                raise storage.ConflictError("По этому пути уже лежит другая расшифровка. Сверьте её в Inbox.")
    return {"path": path.relative_to(root).as_posix()}


def apply_person_step(
    root: Path, inbox_svc: inbox.Inbox, routing_svc: routing.Routing, action: Action,
    source: Mapping[str, str], incoming: Path, raw: bytes, owner_reviewed: bool,
) -> dict[str, str]:
    routing_svc.validate_person(action)
    fact = {
        "kind": action.get("fact_kind"), "visibility": action.get("visibility"),
        "direction": action.get("direction"), "line": action["line"], "text": action["quote"],
    }
    choice = action.get("person")
    if isinstance(choice, dict) and choice.get("new") is True:
        candidates = people.People(root).candidates(choice.get("name", ""), limit=10)
        key = people.selected_id(choice, source["id"])
        if any(candidate["id"] != key for candidate in candidates) and not (owner_reviewed and choice.get("key")):
            raise inbox_core.StepConflictError(
                "Найдена карточка с похожим именем. Уточните личность.",
                reason_code="ambiguous_target",
            )
    result = inbox_svc.process_person(incoming, raw, source["id"], choice, [fact])
    return {"person": result["personId"], "path": result["person"]["path"]}


def execute_step(
    root: Path, inbox_svc: inbox.Inbox, routing_svc: routing.Routing, action: Action,
    source: dict[str, str], incoming: Path, raw: bytes | None, chained: RevisionChain,
    question: Mapping[str, Any] | None, effects: list[tuple[Any, ...]],
) -> dict[str, Any]:
    kind = action["kind"]
    if kind not in ("transcript", "triage") and raw is not None and not (
        kind == "context" and action["line"] == 0 and action["quote"] == ""
    ):
        lines = inbox_core.decode_lines(source_bytes(raw))
        line_num = action["line"]
        if not 1 <= line_num <= len(lines):
            raise IntakeStepError("Укажите существующую строку оригинала.", reason_code="invalid_quote")
        if not people.is_single_line(action["quote"]) or action["quote"] not in lines[line_num - 1]:
            raise IntakeStepError("Цитата не совпадает со строкой оригинала.", reason_code="invalid_quote")
    shared = linked_targets.needs_joint_write(root, action)
    if shared and kind == "context" and "same_as" in action:
        return intake_history.stage_shared_event(root, action, source, chained, effects)
    if kind == "transcript":
        return transcribe_attachment(root, source, action["text"])
    if kind in (*inbox_core.PROJECT_ACTIONS, *inbox_core.DIRECTION_ACTIONS):
        target_key = "project" if kind in inbox_core.PROJECT_ACTIONS else "direction"
        initial, target_id = action.get("expected_revision"), action.get(target_key)
        if not isinstance(target_id, str):
            raise IntakeStepError(f"Нужны ID ({target_key}) и прочитанная версия карточки.", reason_code="invalid_target_link")
        if not isinstance(initial, str):
            raise IntakeStepError(f"Нужны ID ({target_key}) и прочитанная версия карточки.", reason_code="revision_conflict")
        effective = {**action, "expected_revision": chained.get((target_key, target_id, initial), initial)}
        if kind in ("project", "direction"):
            fn = routing_svc.apply_project_locked if kind == "project" else routing_svc.apply_direction_locked
            saved = fn(effective, source, clarification=question.get("clarification") if question else None)
            detail: dict[str, Any] = {"field": action["field"], "value": action["value"]}
        else:
            if shared and kind in ("project_event", "direction_event"):
                saved = intake_history.stage_shared_event(root, effective, source, chained, effects)
            elif kind == "project_event":
                saved = routing_svc.apply_project_event_locked(effective, source)
            else:
                saved = routing_svc.apply_direction_event_locked(effective, source)
            detail = {"eventId": saved["eventId"], "summaryStatus": saved["summaryStatus"], **saved.get("dateInfo", {})}
            if "projection" in saved:
                detail["projection"] = saved["projection"]
        return {
            target_key: target_id, "path": saved["path"], **detail, "revision": saved["revision"],
            "chain_revision": saved["chain_revision"], "initial_revision": initial,
        }
    if kind == "person":
        return apply_person_step(root, inbox_svc, routing_svc, action, source, incoming, source_bytes(raw), bool(question))
    return {"reason": action["reason"]} if kind == "triage" else {}


def run_step(
    step_fn: Callable[..., dict[str, Any]], action: Action, source: dict[str, str], incoming: Path,
    raw: bytes | None, chained: RevisionChain, owner_answer: Mapping[str, Any] | None, effects: list[tuple[Any, ...]],
) -> Action:
    base = {"kind": action["kind"], "line": action["line"], "quote": action["quote"]}
    try:
        outcome = {**base, **step_fn(action, source, incoming, raw, chained, owner_answer, effects)}
        if outcome["kind"] == "triage":
            outcome.update(triageKind="owner_question", reasonCode=None, retryable=False)
        return outcome
    except InterruptedError:
        raise
    except (ValueError, FileNotFoundError, PermissionError, OSError) as error:
        effects.clear()
        code, retryable, reason = batch_models.classify_step_error(error)
        return {
            **base, "kind": "triage", "triageKind": "technical",
            "reasonCode": code, "retryable": retryable, "reason": reason,
            **batch_models.step_error_details(error),
        }


def finish_batch(
    root: Path,
    inbox_svc: inbox.Inbox,
    result: Action,
    *,
    people_root: Path | None = None,
    live_incoming: Path | None = None,
) -> Action:
    if result.get("corroboration") or any("eventId" in step for step in result["applied"]):
        result["sync"] = intake_history.sync_intake(root, result)
    if people_root is not None and people_root != root:
        try:
            protected: set[int] | None = (
                receipt_visibility.private_receipt_lines(root, result["revision"])
                | visibility_api.private_fact_lines(people_root, result["revision"])
            )
        except (ValueError, OSError):
            protected = None
    else:
        protected = receipt_visibility.response_mask(root, result["revision"])
    for key in ("applied", "triage"):
        result[key] = [receipt_visibility.visible_step(row, protected) for row in result[key]]
    return {**result, **inbox_archive.finish_review(inbox_svc, result["path"], result["revision"], live_incoming=live_incoming)}


def _step_label(root: Path, receipt: Path, result: Mapping[str, Any]) -> str:
    if result["kind"] == "triage":
        is_technical = (
            result.get("triageKind") == "technical"
            if "triageKind" in result
            else result.get("reasonCode") is not None
        )
        heading = "Техническая проверка" if is_technical else "Вопрос владельцу"
        return (
            f'- {heading} · строка {result["line"]} — {storage.markdown_label(result["quote"])}. '
            f'{storage.markdown_label(result["reason"])}'
        )
    if result["kind"] in inbox_core.PROJECT_ACTIONS:
        link = storage.markdown_link("Проект", root / result["path"], receipt.parent)
        field = result.get("field", "событие")
        return f'- {link} · {field} · строка {result["line"]} — {storage.markdown_label(result["quote"])}'
    if result["kind"] in inbox_core.DIRECTION_ACTIONS:
        link = storage.markdown_link("Направление", root / result["path"], receipt.parent)
        field = result.get("field") or ("на столе" if result["kind"] == "direction_desk" else "событие")
        return f'- {link} · {field} · строка {result["line"]} — {storage.markdown_label(result["quote"])}'
    if result["kind"] == "transcript":
        return storage.markdown_link("Расшифровка для разбора", root / result["path"], receipt.parent)
    return ""


def execute_apply(
    root: Path,
    inbox_svc: inbox.Inbox,
    plan: Mapping[str, Any],
    *,
    append_fn: Callable[..., None],
    step_fn: Callable[..., dict[str, Any]],
    retry: bool = False,
    archive_original: bool = True,
) -> dict[str, Any]:
    allowed_keys = {"path", "revision", "actions", "triage_id", "clarification_revision", "window", "default_context"}
    if (not isinstance(plan, dict) or plan.keys() - allowed_keys
            or not isinstance(plan.get("actions"), list) or not isinstance(plan.get("path"), str)):
        raise ValueError("Передайте path, revision и список actions для одного документа.")
    digest = plan.get("revision")
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Нужна прочитанная ревизия входящего.")
    default_context = plan.get("default_context", False)
    if type(default_context) is not bool:
        raise ValueError("Укажите логическое значение default_context.")
    if "triage_id" in plan:
        val = plan["triage_id"]
        if not isinstance(val, str) or not re.fullmatch(r"[0-9a-f]{64}:[0-9a-f]{20}", val) or val.split(":")[0] != digest:
            raise ValueError("Вопрос относится к другому источнику.")
    receipt = inbox_svc.receipt(digest)
    with storage.write_lock(root):
        previous = inbox_svc.receipt_bytes(receipt, digest)
        jobs, questions = inbox_core.read_journal(previous, digest, root=root)
        remainder = inbox.manual_remainder(previous, root=root, digest=digest)
        if previous and not jobs and not remainder:
            raise storage.ConflictError("Этот источник уже разобран вручную.")
        name, window = inbox_core.review_job(plan, jobs)
        incoming, original, raw, attachment = load_input(inbox_svc, root, plan, digest, name, jobs, remainder, window)
        source = {"id": digest, "path": original.relative_to(root).as_posix()}
        result_path = receipt.relative_to(root).as_posix()
        job = jobs.get(name)
        request_hash = inbox_core.bytes_digest(json.dumps([plan["actions"], default_context], sort_keys=True).encode())
        if job and plan["actions"] and job.get("requestHash", request_hash) != request_hash:
            raise storage.ConflictError("Для этого шага уже сохранено другое решение.")
        if retry and job and (not job.get("retry") or job["actions"] != plan["actions"]):
            raise storage.ConflictError("Для этого шага уже сохранено другое решение.")
        if job and job["done"]:
            return format_batch_result(job, source, result_path)
        is_markdown = incoming.suffix.lower() == ".md"
        available_remaining: set[int] = set()
        if window is not None:
            if inbox_core.INITIAL_JOB in jobs:
                raise storage.ConflictError("Этот источник уже разбирается полным пакетом.")
            win_rem = inbox_core.window_remaining(jobs)
            if win_rem is not None:
                available_remaining = set(win_rem)
            elif job and "manualLines" in job:
                available_remaining = set(job["manualLines"])
            elif remainder:
                available_remaining = set(remainder["lines"])
            else:
                available_remaining = inbox.review_lines(inbox_core.decode_lines(source_bytes(raw)), markdown=is_markdown)
        if job is None:
            question = questions.get(name)
            if retry and not question:
                raise FileNotFoundError("Открытый вопрос не найден.")
            retry_reason = inbox_core.retry_target(jobs, question, plan["actions"]) if retry and question else None
            if not retry and name != inbox_core.INITIAL_JOB and window is None and (not question or question["status"] != "ready"):
                raise storage.ConflictError("Для повторного разбора дождитесь уточнения владельца.")
            if not retry and question and ("clarification_revision" in plan or question["corrected"]):
                if plan.get("clarification_revision") != question["clarification_revision"]:
                    raise storage.ConflictError("Уточнение изменилось. Перечитайте ответ владельца перед разбором.")
            actions = (
                inbox_core.attachment_actions(plan["actions"], bool(question)) if attachment
                else normalize_actions(
                    plan["actions"], source_bytes(raw), question, digest,
                    available_remaining if window is not None else (set(remainder["lines"]) if remainder else None),
                    markdown=is_markdown, window=window, default_context=default_context,
                    retry_reason=retry_reason,
                )
            )
            if archive_original and not original.exists():
                with storage.staged_write(original, source_bytes(raw)) as staged:
                    storage.link_exclusive(staged, original)
            event: Action = {
                "op": "begin", "job": name, "path": incoming.relative_to(root).as_posix(),
                "source_path": source["path"], "actions": actions, "requestHash": request_hash,
            }
            if window is not None:
                event["window"] = [window[0], window[1]]
                if remainder:
                    event["manualLines"] = remainder["lines"]
            label = f"## Пакетный разбор (строки {window[0]}–{window[1]})" if window is not None else "## Пакетный разбор"
            if retry_reason:
                root_id, _ = inbox_core.triage_chain_info(jobs, name)
                event.update(retry=retry_reason, actor="ai", retry_of=name)
                if root_id:
                    event["rootTriageId"] = root_id
                label = f"## Технический повтор ИИ · строка {actions[0]['line']} · {retry_reason}"
            append_fn(receipt, digest, event, label)
            job = {**event, "steps": {}}
        is_retry = bool(job.get("retry"))
        parent_id = job.get("retry_of") or (name if is_retry else None)
        root_triage_id, chain_entries = inbox_core.triage_chain_info(jobs, parent_id)
        chained: RevisionChain = {}
        pending: list[tuple[Mapping[str, Any], str]] = []
        for index, action in enumerate(job["actions"]):
            receipt_only = window is not None and action["kind"] in ("context", "triage") and "same_as" not in action
            if pending and not receipt_only:
                inbox_svc.append_review_locked(receipt, digest, pending)
                pending.clear()
            result = job["steps"].get(index)
            if result is None:
                owner_answer = None if is_retry else questions.get(name)
                effects: list[tuple[Any, ...]] = []
                result = run_step(step_fn, action, source, incoming, raw, chained, owner_answer, effects)
                if result["kind"] == "triage":
                    batch_models.finalize_triage_result(
                        result, action, digest=digest, job_name=name, index=index,
                        job_path=job["path"], source_path=source["path"],
                        is_retry=is_retry, root_triage_id=root_triage_id, chain_entries=chain_entries,
                    )
                label = _step_label(root, receipt, result)
                step = {"op": "step", "job": name, "index": index, "result": result}
                if receipt_only:
                    pending.append((step, label))
                elif effects:
                    inbox_svc.append_review_locked(receipt, digest, [(step, label)], effects=effects)
                else:
                    append_fn(receipt, digest, step, label)
                job["steps"][index] = result
            if result["kind"] in inbox_core.PROJECT_ACTIONS:
                chained[("project", result["project"], result["initial_revision"])] = result["chain_revision"]
            elif result["kind"] in inbox_core.DIRECTION_ACTIONS:
                chained[("direction", result["direction"], result["initial_revision"])] = result["chain_revision"]
            if "projection" in result:
                intake_history.remember_projections(chained, action, result)
        if pending:
            inbox_svc.append_review_locked(receipt, digest, pending)
        if window is not None:
            rem_after = sorted(n for n in available_remaining if not window[0] <= n <= window[1])
            job["remaining"] = rem_after
            append_fn(
                receipt, digest,
                {"op": "end", "job": name, "remaining": rem_after},
                "Окно разбора завершено." if rem_after else "Разбор завершён.",
            )
        else:
            append_fn(receipt, digest, {"op": "end", "job": name}, "Разбор завершён.")
        return format_batch_result(job, source, result_path)


_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def store_draft_blob(work_root: Path, data: bytes) -> str:
    digest = sha256_hex(data)
    blobs_dir = work_root / "blobs"
    blobs_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(blobs_dir, 0o700)
    except OSError:
        pass
    blob_path = blobs_dir / digest
    if not blob_path.exists():
        with storage.staged_write(blob_path, data) as staged:
            try:
                os.chmod(staged, 0o600)
            except OSError:
                pass
            os.replace(staged, blob_path)
    return digest


def read_draft_blob(work_root: Path, sha: str) -> bytes:
    if not _HEX64.fullmatch(sha):
        raise storage.ConflictError("Некорректный SHA-256 чернового файла.")
    blob_path = work_root / "blobs" / sha
    if blob_path.is_symlink() or not blob_path.is_file():
        raise FileNotFoundError(f"Отсутствует черновая копия файла: {sha}")
    raw = blob_path.read_bytes()
    if sha256_hex(raw) != sha:
        raise storage.ConflictError(f"Контрольная сумма чернового файла повреждена: {sha}")
    return raw


def collect_draft_guards_and_meta(
    live_root: Path, stage: Path, digest: str, source_path: str,
    expanded_actions: Sequence[Mapping[str, Any]], archive_copy: bool,
    file_complete: bool, prev_guards: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    guards = [dict(g) for g in prev_guards if g.get("guard_type") != "inbox_batch_check"]
    seen = {(g.get("guard_type"), g.get("rel_path")) for g in guards}
    orig_path = inbox_core.original_path(live_root, digest, Path(source_path).suffix.lower())
    orig_rel = orig_path.relative_to(live_root).as_posix()
    if ("original_verified", orig_rel) not in seen:
        guards.append({"guard_type": "original_verified", "rel_path": orig_rel,
                       "expected": {"sha256": digest, "existedOnLive": orig_path.exists()}})
        seen.add(("original_verified", orig_rel))
    cfg = storage.inside_vault(live_root, "Settings/Inbox.md")
    cfg_sha = sha256_hex(cfg.read_bytes()) if cfg.is_file() and not cfg.is_symlink() else None
    if ("archive_copy_setting", "Settings/Inbox.md") not in seen:
        guards.append({"guard_type": "archive_copy_setting", "rel_path": "Settings/Inbox.md",
                       "expected": {"sha256": cfg_sha, "archiveCopy": archive_copy}})
        seen.add(("archive_copy_setting", "Settings/Inbox.md"))
    record_meta: dict[str, dict[str, Any]] = {}
    source_refs: list[dict[str, Any]] = []
    router = routing.Routing(stage)
    for act in expanded_actions:
        if act["kind"] == "project_event":
            rule_rel = router.rule_path(act["direction"]).relative_to(stage).as_posix()
            live_rule = storage.inside_vault(live_root, rule_rel)
            rule_sha = sha256_hex(live_rule.read_bytes()) if live_rule.is_file() else None
            if ("rule_revision", rule_rel) not in seen:
                guards.append({"guard_type": "rule_revision", "rel_path": rule_rel,
                               "expected": {"path": rule_rel, "sha256": rule_sha, "direction": act["direction"],
                                            "ruleRevision": act.get("rule_revision")}})
                seen.add(("rule_revision", rule_rel))
            proj_rel = storage.find_record(stage, act["project"]).relative_to(stage).as_posix()
            record_meta[proj_rel] = {"record_kind": "project", "record_id": act["project"]}
            record_meta[state_store.relative_path(stage, "project", act["project"])] = {
                "record_kind": "project_state", "record_id": act["project"],
            }
            source_refs.append({"id": digest, "path": orig_rel, "line": act["line"], "quote": act["quote"]})
    if archive_copy and file_complete:
        live_inc = storage.inside_vault(live_root, source_path)
        if live_inc.is_file():
            dest = inbox_archive.archive_target(live_root, live_inc, digest)
            if dest.exists() and not dest.is_symlink() and sha256_hex(dest.read_bytes()) == digest:
                arch_rel = dest.relative_to(live_root).as_posix()
                if ("source_revision", arch_rel) not in seen:
                    guards.append({"guard_type": "source_revision", "rel_path": arch_rel,
                                   "expected": {"path": arch_rel, "sha256": digest}})
                    seen.add(("source_revision", arch_rel))
    guards.append({"guard_type": "inbox_batch_check", "rel_path": f"Sources/Processed/{digest}.md",
                   "expected": {"sourceId": digest, "sourcePath": source_path, "complete": file_complete}})
    return guards, record_meta, source_refs


def build_cumulative_manifest(
    live_root: Path, stage: Path, work_root: Path, touched_paths: set[str],
    base_versions: dict[str, str | None], prev_reasons: Mapping[str, str],
    record_meta: Mapping[str, Mapping[str, Any]], source_path: str, digest: str,
    archive_copy: bool, is_private: bool,
) -> tuple[list[dict[str, Any]], list[str], list[str], dict[str, str], list[str], dict[str, str]]:
    manifest_entries: list[dict[str, Any]] = []
    write_set: list[str] = []
    delete_set: list[str] = []
    new_files: dict[str, str] = {}
    new_deleted: list[str] = []
    reasons = dict(prev_reasons)
    for rel in sorted(touched_paths):
        if rel not in base_versions:
            live_p = storage.inside_vault(live_root, rel)
            base_versions[rel] = store_draft_blob(work_root, live_p.read_bytes()) if live_p.is_file() and not live_p.is_symlink() else None
        b_sha = base_versions[rel]
        b_bytes = read_draft_blob(work_root, b_sha) if b_sha is not None else None
        stage_p = stage / rel
        if stage_p.is_file():
            a_bytes = stage_p.read_bytes()
            a_sha = sha256_hex(a_bytes)
            if b_sha == a_sha:
                continue
            action = "create" if b_sha is None else "update"
            if not batch_models.is_permitted_draft_output_path(rel, action):
                raise ValueError(f"Недопустимое изменение пути в пакете 1А.4: {rel}")
            new_files[rel] = store_draft_blob(work_root, a_bytes)
            write_set.append(rel)
        else:
            if b_sha is None:
                continue
            action = "delete"
            if not batch_models.is_permitted_draft_output_path(rel, action):
                raise ValueError(f"Недопустимое удаление пути в пакете 1А.4: {rel}")
            a_bytes, a_sha = None, None
            new_deleted.append(rel)
            delete_set.append(rel)
        reason = reasons.get(rel)
        if rel == source_path and action == "delete":
            reason = "inbox_archive_move" if archive_copy else "inbox_consume_original_verified"
        elif rel.startswith("Archive/Inbox/") and action == "create":
            reason = "inbox_archive_move"
        elif rel.startswith("Sources/Arrivals/") and action == "create":
            reason = "inbox_arrival"
        if reason:
            reasons[rel] = reason
        meta = batch_models.record_meta_for_path(rel, digest, record_meta, is_private)
        paired: str | None = None
        if rel == state_store.relative_path(stage, "receipt", digest) and f"Sources/Processed/{digest}.md" in touched_paths:
            paired = f"Sources/Processed/{digest}.md"
        elif rel.startswith(f"{state_store.state_bucket_rel_dir('project')}/"):
            pid = Path(rel).stem
            proj_rel = next((k for k, v in record_meta.items() if v.get("record_kind") == "project" and v.get("record_id") == pid), None)
            if proj_rel and proj_rel in touched_paths:
                paired = proj_rel
        manifest_entries.append({
            "rel_path": rel, "action": action, "record_kind": meta["record_kind"], "record_id": meta["record_id"],
            "before_bytes": b_bytes, "after_bytes": a_bytes, "before_sha": b_sha, "after_sha": a_sha,
            "paired_path": paired, "private": meta["private"], **({"reason": reason} if reason else {}),
        })
    active = set(write_set) | set(delete_set)
    for entry in manifest_entries:
        if entry["paired_path"] and entry["paired_path"] not in active:
            entry["paired_path"] = None
    return manifest_entries, write_set, delete_set, new_files, new_deleted, reasons

