"""Domain guard verifiers and draft-commit undo helpers for ops_undo."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from ..core import op_log, state_store, storage
from ..inbox import api as inbox_api
from ..okr import api as okr_api
from ..planning import api as planning
from ..reports import api as reports_api
from ..search import api as search_api
from .lifecycle import references as lifecycle_refs

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _check_plan_guard(
    root: Path,
    plan_svc: planning.Planning,
    expected: Mapping[str, Any],
    affected_task_ids: set[str],
    conflicts: list[dict[str, Any]],
) -> None:
    plan_id = str(expected["id"])
    try:
        p_path, _, p_rec, _ = plan_svc.find("plan", plan_id)
    except (FileNotFoundError, ValueError, storage.ConflictError):
        conflicts.append({"code": "plan_missing", "relPath": expected.get("path"), "message": f"План «{plan_id}» не найден или повреждён."})
        return
    if planning.closed_metadata(p_rec) is not None:
        conflicts.append({"code": "plan_closed", "relPath": p_path.relative_to(root).as_posix(), "message": f"План «{p_rec['title']}» уже закрыт."})
        return
    parents = planning.parent_links(p_rec["body"], root=root, plan_id=plan_id)
    exp_links = expected.get("parentLinks") or {}
    cur_links = {str(k): str(v) for k, v in parents.items() if str(k) in affected_task_ids or str(v) in affected_task_ids}
    if cur_links != exp_links:
        conflicts.append({"code": "plan_hierarchy_changed", "relPath": p_path.relative_to(root).as_posix(), "message": "Иерархия задач в плане изменилась."})


def _check_parent_guard(
    root: Path,
    plan_svc: planning.Planning,
    expected: Mapping[str, Any],
    affected_task_ids: set[str],
    affected_project_ids: set[str],
    conflicts: list[dict[str, Any]],
) -> None:
    for pt in expected.get("parentTasks") or ():
        if str(pt["id"]) in affected_task_ids:
            continue
        try:
            _, _, rec, _ = plan_svc.find("task", str(pt["id"]))
        except (FileNotFoundError, ValueError, storage.ConflictError):
            conflicts.append({"code": "parent_missing", "relPath": pt.get("path"), "message": "Родительская задача не найдена."})
            continue
        if rec["revision"] != pt.get("revision"):
            conflicts.append({"code": "parent_state_changed", "relPath": pt.get("path"), "message": "Родительская задача изменилась после операции."})
    pp = expected.get("parentProject")
    if isinstance(pp, Mapping) and str(pp["id"]) not in affected_project_ids:
        try:
            p_path = storage.find_record(root, str(pp["id"]))
            p_rec = storage.read_record(p_path)
            state_store.apply_revision(root, p_rec)
            if p_rec.get("status") != pp.get("status"):
                conflicts.append({"code": "parent_project_changed", "relPath": pp.get("path"), "message": "Статус родительского проекта изменился."})
        except (FileNotFoundError, ValueError, storage.ConflictError):
            conflicts.append({"code": "parent_project_missing", "relPath": pp.get("path"), "message": "Родительский проект не найден."})


def _check_kr_guard(
    root: Path,
    kr_svc: okr_api.KeyResults,
    expected: Mapping[str, Any],
    affected_kr_ids: set[str],
    op_command: str,
    conflicts: list[dict[str, Any]],
) -> None:
    kr_id = str(expected["id"])
    try:
        _, _, kr_rec, _ = kr_svc.find(kr_id)
    except (FileNotFoundError, ValueError, storage.ConflictError):
        conflicts.append({"code": "kr_missing", "relPath": expected.get("path"), "message": "Ключевой результат не найден."})
        return
    if kr_rec.get("md_revision", kr_rec["revision"]) != expected.get("mdRevision"):
        conflicts.append({"code": "kr_markdown_changed", "relPath": expected.get("path"), "message": "Карточка или критерии КР изменились."})
    ledger_rows, _ = okr_api.read_ledger(kr_rec, root=root)
    if len(ledger_rows) != expected.get("measurementCount"):
        conflicts.append({"code": "kr_measurements_changed", "relPath": expected.get("path"), "message": "Появились новые измерения ключевого результата."})
    _, crit_events = okr_api.read_events(kr_rec, root=root)
    expected_crit = int(expected.get("criteriaEventCount", 0))
    if kr_id in affected_kr_ids and op_command == "close_with_cascade":
        expected_crit += len(expected.get("openCriteria") or ())
    if len(crit_events) != expected_crit:
        conflicts.append({"code": "kr_criteria_events_changed", "relPath": expected.get("path"), "message": "Критерии ключевого результата изменились после операции."})
    if kr_id not in affected_kr_ids and expected.get("revision") and kr_rec["revision"] != expected.get("revision"):
        conflicts.append({"code": "kr_state_changed", "relPath": expected.get("path"), "message": "Связанный ключевой результат изменился после операции."})


def _collect_plan_descendants(root: Path, plan_svc: planning.Planning, seed_ids: Sequence[str]) -> set[str]:
    children_by_parent: dict[str, list[str]] = {}
    for _, _, p_rec, _ in plan_svc.entries("plan"):
        if planning.closed_metadata(p_rec) is not None:
            continue
        for child_id, parent_id in planning.parent_links(p_rec["body"], root=root, plan_id=p_rec["id"]).items():
            children_by_parent.setdefault(str(parent_id), []).append(str(child_id))
    seen = set(seed_ids)
    stack = list(seed_ids)
    while stack:
        cur = stack.pop()
        for child_id in children_by_parent.get(cur, ()):
            if child_id not in seen:
                seen.add(child_id)
                stack.append(child_id)
    return seen


def _check_cascade_scope_guard(
    root: Path,
    plan_svc: planning.Planning,
    expected: Mapping[str, Any],
    affected_task_ids: set[str],
    remaining_task_ids: set[str],
    conflicts: list[dict[str, Any]],
) -> None:
    target_kind = expected.get("targetKind")
    target_id = str(expected.get("targetId", ""))
    if not expected.get("includeTasks", True):
        return
    all_tasks = {str(t_rec["id"]): t_rec for _, _, t_rec, _ in plan_svc.read_entries("task")}
    if target_kind == "task":
        seeds = [target_id] if target_id else sorted(affected_task_ids)
        for tid in _collect_plan_descendants(root, plan_svc, seeds) - affected_task_ids:
            t_rec = all_tasks.get(tid)
            if t_rec and not t_rec.get("completed") and t_rec.get("resolution") != "cancelled":
                conflicts.append({"code": "cascade_scope_changed", "relPath": None, "message": "У задачи появились новые открытые подзадачи."})
                break
    elif target_kind == "project":
        for tid, t_rec in all_tasks.items():
            if t_rec.get("project") == target_id and tid not in affected_task_ids and tid not in remaining_task_ids:
                if not t_rec.get("completed") and t_rec.get("resolution") != "cancelled":
                    conflicts.append({"code": "cascade_scope_changed", "relPath": None, "message": "В проекте появились новые открытые задачи."})
                    break
    elif target_kind == "key_result":
        try:
            kr_path, _, kr_rec, _ = okr_api.KeyResults(root).find(target_id)
        except (FileNotFoundError, ValueError, storage.ConflictError):
            return
        linked_ids, _ = planning.membership(kr_rec["body"], root=root, record=kr_rec, card_path=kr_path)
        for tid in _collect_plan_descendants(root, plan_svc, list(linked_ids)) - affected_task_ids:
            t_rec = all_tasks.get(tid)
            if t_rec and not t_rec.get("completed") and t_rec.get("resolution") != "cancelled":
                conflicts.append({"code": "cascade_scope_changed", "relPath": None, "message": "У ключевого результата появились новые открытые задачи."})
                break


def verify_weekly_review_undo_guards(
    root: Path,
    raw_op: Mapping[str, Any],
    conflicts: list[dict[str, Any]],
) -> None:
    """Verify weekly_review undo & undo-of-undo invariants (incoming links + ID uniqueness)."""
    entries = raw_op.get("entries") or ()
    all_entry_paths = {str(e["relPath"]) for e in entries}
    seen_link_conflicts = {(c.get("code"), c.get("relPath")) for c in conflicts}
    published_ids: set[str] | None = None
    for entry in entries:
        if entry.get("recordKind") != "weekly_review":
            continue
        rel = str(entry["relPath"])
        rec_id = entry.get("recordId")
        if entry.get("afterSha") is not None and rec_id:
            if ("incoming_links_exist", rel) not in seen_link_conflicts:
                refs = [r for r in lifecycle_refs.find_references(root, str(rec_id)) if r["path"] not in all_entry_paths]
                if refs:
                    conflicts.append({"code": "incoming_links_exist", "relPath": rel, "message": f"На {rel} появились новые входящие ссылки ({len(refs)})."})
                    seen_link_conflicts.add(("incoming_links_exist", rel))
        elif entry.get("afterSha") is None and entry.get("beforeSha") is not None and rec_id:
            if published_ids is None:
                try:
                    published_ids = {iss["id"] for iss in reports_api.published_issues(root)}
                except (OSError, ValueError, storage.ConflictError):
                    published_ids = set()
            if str(rec_id) in published_ids:
                conflicts.append({"code": "duplicate_issue_id", "relPath": rel, "message": f"Выпуск с ID {rec_id} уже существует в Reports/."})


def resolve_original_bytes(root: Path, digest: str, preserved_originals: Sequence[str] = ()) -> bytes:
    """Read and verify immutable original bytes from Sources/Originals/<sha>.<ext> on disk."""
    if not _HEX64_RE.fullmatch(digest):
        raise storage.ConflictError("Некорректный SHA-256 оригинала.")
    candidates = [rel for rel in preserved_originals if Path(rel).stem == digest]
    for ext in (".md", ".txt"):
        rel = f"Sources/Originals/{digest}{ext}"
        if rel not in candidates:
            candidates.append(rel)
    for rel in candidates:
        try:
            op_path = storage.inside_vault(root, rel)
        except ValueError:
            continue
        if op_path.is_symlink():
            raise storage.ConflictError(f"Символическая ссылка в пути оригинала: {rel}")
        if not op_path.exists():
            continue
        if not op_path.is_file():
            raise storage.ConflictError(f"Ожидался обычный файл оригинала: {rel}")
        raw = op_path.read_bytes()
        if _sha256(raw) != digest:
            raise storage.ConflictError(f"Контрольная сумма оригинала не совпадает: {rel}")
        return raw
    raise storage.ConflictError(f"Отсутствует оригинал: Sources/Originals/{digest}.md")


def verify_inbox_batch_undo_guards(
    root: Path,
    op: Mapping[str, Any],
    conflicts: list[dict[str, Any]],
) -> dict[str, Any]:
    """Verify Sources/Originals SHA-256 and inbox_batch domain invariants for undo & undo-of-undo."""
    res = inbox_api.verify_inbox_undo_guards(root, op)
    preserved: list[str] = list(res.get("preservedOriginals") or ())
    seen = {(c.get("code"), c.get("relPath")) for c in conflicts}
    for c in res.get("conflicts") or ():
        key = (c.get("code"), c.get("relPath"))
        if key not in seen:
            conflicts.append(dict(c))
            seen.add(key)
    tid = str(op.get("targetId") or "")
    if not preserved and _HEX64_RE.fullmatch(tid):
        for ext in (".md", ".txt"):
            rel = f"Sources/Originals/{tid}{ext}"
            cand = root / rel
            if cand.exists() or cand.is_symlink():
                preserved.append(rel)
                if cand.is_symlink() or not cand.is_file():
                    if ("original_missing", rel) not in seen:
                        conflicts.append({"code": "original_missing", "relPath": rel, "message": f"Отсутствует оригинал: {rel}"})
                elif _sha256(cand.read_bytes()) != tid:
                    if ("original_digest_mismatch", rel) not in seen:
                        conflicts.append({"code": "original_digest_mismatch", "relPath": rel, "message": f"Контрольная сумма оригинала не совпадает: {rel}"})
                break
        if not preserved and ("original_missing", f"Sources/Originals/{tid}.md") not in seen:
            conflicts.append({"code": "original_missing", "relPath": f"Sources/Originals/{tid}.md", "message": "Не найден оригинал в Sources/Originals/."})
    orig_ok = bool(preserved) and not any(str(c.get("code", "")).startswith("original_") for c in conflicts)
    return {"preservedOriginals": sorted(set(preserved)), "originalPreserved": orig_ok}


def _check_plan_close_guard(
    root: Path,
    op: Mapping[str, Any],
    plan_svc: planning.Planning,
    kr_svc: okr_api.KeyResults,
    expected: Mapping[str, Any],
    conflicts: list[dict[str, Any]],
    *,
    state_home: Path | str | None = None,
) -> None:
    plan_id = str(expected.get("planId") or op.get("targetId") or "")
    affected_list = [str(p) for p in (expected.get("snapshotAffectedPaths") or ())]
    plan_rel = affected_list[0] if affected_list else None
    affected_paths = set(affected_list)
    task_revs = expected.get("snapshotTaskRevisions") or {}
    kr_revs = expected.get("snapshotKrRevisions") or {}
    watched_ids = {plan_id, *(str(k) for k in task_revs), *(str(k) for k in kr_revs)}

    raw_seq = int(op.get("seq") or 0)
    binding, _, _ = op_log.compute_directory_binding(root)
    db_path = op_log.resolve_op_log_db_path(root, state_home=state_home)
    if db_path.is_file() and not db_path.is_symlink():
        conn = op_log.connect_op_log(db_path, readonly=True, expected_binding=binding, allow_binding_mismatch=True)
        try:
            undone_ids = {
                str(r[0])
                for r in conn.execute("SELECT undoes_op_id FROM operations WHERE status = 'COMMITTED' AND undoes_op_id IS NOT NULL").fetchall()
                if r[0]
            }
            seq_by_id = {
                str(r[0]): int(r[1])
                for r in conn.execute("SELECT op_id, seq FROM operations").fetchall()
            }
            later_rows = conn.execute(
                "SELECT op_id, seq, target_id, undoes_op_id FROM operations "
                "WHERE status = 'COMMITTED' AND seq > ? ORDER BY seq ASC",
                (raw_seq,),
            ).fetchall()
            for l_op_id_raw, _, l_target_id, l_undoes in later_rows:
                l_op_id = str(l_op_id_raw)
                if l_op_id in undone_ids:
                    continue
                if l_undoes and seq_by_id.get(str(l_undoes), 0) > raw_seq:
                    continue
                entry_rows = conn.execute(
                    "SELECT rel_path, paired_path, record_id FROM entries WHERE op_id = ?",
                    (l_op_id,),
                ).fetchall()
                intersects = str(l_target_id) in watched_ids or any(
                    (er[0] and str(er[0]) in affected_paths)
                    or (er[1] and str(er[1]) in affected_paths)
                    or (er[2] and str(er[2]) in watched_ids)
                    for er in entry_rows
                )
                if intersects:
                    conflicts.append({
                        "code": "plan_close_dependent_ops",
                        "opId": l_op_id,
                        "relPath": plan_rel,
                        "message": f"После закрытия плана выполнена операция {l_op_id}. Сначала отмените её.",
                    })
        finally:
            conn.close()

    for tid, exp_rev in task_revs.items():
        try:
            t_path, _, t_rec, _ = plan_svc.find("task", str(tid))
        except (FileNotFoundError, ValueError, storage.ConflictError):
            conflicts.append({
                "code": "plan_close_task_drift",
                "targetId": str(tid),
                "relPath": plan_rel,
                "message": f"Связанная задача {tid} из снимка закрытия была удалена или повреждена.",
            })
            continue
        if t_rec["revision"] != exp_rev:
            conflicts.append({
                "code": "plan_close_task_drift",
                "targetId": str(tid),
                "relPath": t_path.relative_to(root).as_posix(),
                "message": f"Задача {tid} изменилась после закрытия плана.",
            })
    for kr_id, exp_rev in kr_revs.items():
        try:
            kr_path, _, kr_rec, _ = kr_svc.find(str(kr_id))
        except (FileNotFoundError, ValueError, storage.ConflictError):
            conflicts.append({
                "code": "plan_close_kr_drift",
                "targetId": str(kr_id),
                "relPath": plan_rel,
                "message": f"Ключевой результат {kr_id} из снимка закрытия был удалён или повреждён.",
            })
            continue
        if kr_rec["revision"] != exp_rev:
            conflicts.append({
                "code": "plan_close_kr_drift",
                "targetId": str(kr_id),
                "relPath": kr_path.relative_to(root).as_posix(),
                "message": f"Ключевой результат {kr_id} изменился после закрытия плана.",
            })
    _, gantt_reports = state_store.get_domain(root, "plan", plan_id, "ganttReports")
    cur_count = len(gantt_reports.get("snapshots", [])) if isinstance(gantt_reports, Mapping) else 0
    if cur_count != int(expected.get("reportSnapshotsCount") or 0):
        conflicts.append({
            "code": "plan_close_report_drift",
            "targetId": plan_id,
            "relPath": plan_rel,
            "message": "Количество сохранённых снимков отчёта плана изменилось после закрытия.",
        })


def verify_domain_guards(
    root: Path,
    op: Mapping[str, Any],
    conflicts: list[dict[str, Any]],
    *,
    state_home: Path | str | None = None,
) -> None:
    """Verify all stored domain guards for close_with_cascade, draft.commit, OKR/plan ops, and ops.undo."""
    guards = op.get("guards") or ()
    plan_svc = planning.Planning(root)
    kr_svc = okr_api.KeyResults(root)
    entries = op.get("entries") or ()
    affected_task_ids = {str(e["recordId"]) for e in entries if e.get("recordKind") == "task" and e.get("recordId")}
    affected_project_ids = {str(e["recordId"]) for e in entries if e.get("recordKind") == "project" and e.get("recordId")}
    affected_kr_ids = {str(e["recordId"]) for e in entries if e.get("recordKind") == "key_result" and e.get("recordId")}
    op_command = str(op.get("command", ""))
    remaining_task_ids: set[str] = set()
    for g in guards:
        if g.get("guardType") == "remaining_open_tasks":
            for item in g.get("expected") or ():
                if item.get("taskId"):
                    remaining_task_ids.add(str(item["taskId"]))

    for g in guards:
        gtype = g.get("guardType")
        exp = g.get("expected")
        if gtype == "plan_state" and isinstance(exp, Mapping):
            if exp.get("kind") == "plan_close":
                _check_plan_close_guard(root, op, plan_svc, kr_svc, exp, conflicts, state_home=state_home)
            elif set(exp.keys()) != {"id", "revision"}:
                _check_plan_guard(root, plan_svc, exp, affected_task_ids, conflicts)
        elif gtype == "parent_state" and isinstance(exp, Mapping):
            _check_parent_guard(root, plan_svc, exp, affected_task_ids, affected_project_ids, conflicts)
        elif gtype == "objective_state" and isinstance(exp, Mapping):
            if set(exp.keys()) == {"id", "revision"}:
                continue
            try:
                obj = kr_svc.objective(str(exp["id"]))
                if obj["revision"] != exp.get("revision"):
                    conflicts.append({"code": "objective_changed", "relPath": exp.get("path"), "message": "Связанная цель изменилась после операции."})
            except (FileNotFoundError, ValueError, storage.ConflictError):
                conflicts.append({"code": "objective_missing", "relPath": exp.get("path"), "message": "Связанная цель не найдена."})
        elif gtype == "kr_metrics" and isinstance(exp, Mapping):
            if set(exp.keys()) != {"id", "revision"}:
                _check_kr_guard(root, kr_svc, exp, affected_kr_ids, op_command, conflicts)
        elif gtype == "remaining_open_tasks" and isinstance(exp, list):
            for item in exp:
                tid = item.get("taskId")
                if not tid:
                    continue
                try:
                    _, _, t_rec, _ = plan_svc.find("task", str(tid))
                    if item.get("revision") and t_rec["revision"] != item["revision"]:
                        conflicts.append({"code": "remaining_task_changed", "relPath": item.get("path"), "message": "Связанная открытая задача изменилась."})
                except (FileNotFoundError, ValueError, storage.ConflictError):
                    conflicts.append({"code": "remaining_task_missing", "relPath": item.get("path"), "message": "Связанная открытая задача не найдена."})
        elif gtype == "source_revision" and isinstance(exp, Mapping):
            src_rel = exp.get("path")
            if isinstance(src_rel, str):
                try:
                    src_path = storage.inside_vault(root, src_rel)
                    if src_path.is_symlink() or not src_path.is_file() or (exp.get("sha256") and _sha256(src_path.read_bytes()) != exp["sha256"]):
                        conflicts.append({"code": "source_changed", "relPath": src_rel, "message": "Файл-основание изменился или удалён."})
                except (ValueError, OSError):
                    conflicts.append({"code": "source_changed", "relPath": src_rel, "message": "Не удалось проверить файл-основание."})
        elif gtype == "cascade_inputs" and isinstance(exp, Mapping):
            _check_cascade_scope_guard(root, plan_svc, exp, affected_task_ids, remaining_task_ids, conflicts)

    if op.get("targetKind") == "weekly_review":
        verify_weekly_review_undo_guards(root, op, conflicts)
    elif op.get("targetKind") == "inbox_batch":
        verify_inbox_batch_undo_guards(root, op, conflicts)


def refresh_search_after_undo(vault_root: Path) -> str | None:
    """Best-effort post-commit search index refresh that never rolls back a committed undo."""
    try:
        search_api.refresh_index(vault_root)
    except Exception as error:
        return str(error)
    return None
