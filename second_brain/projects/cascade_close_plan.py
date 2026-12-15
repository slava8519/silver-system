"""Validation, snapshot indexing, and dry-run/commit planning for cascade closing."""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import date as date_cls
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..people.visibility_api import require_shared_sources
from ..core import (
    evidence,
    state_store,
    storage,
)
from . import direction_overview
from ..okr import api as okr_api
from ..okr.api import measured_date, require_line
from ..planning import api as planning
from ..core.types import EvidenceRef, Record, TaskRecord


TaskEntry = tuple[Path, bytes, TaskRecord, bytes]
ProjectEntry = tuple[Path, bytes, Record, bytes]


def validate_bool(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"Параметр {name} должен быть логическим значением.")
    return bool(value)


def prepare_resolution_request(
    root: Path,
    *,
    resolution: str,
    date: str | None,
    reason: str | None,
    source: Mapping[str, Any] | None,
    actor: str,
    owner_confirmed: bool,
    dry_run: bool = False,
) -> tuple[str, str, str | None, EvidenceRef | None]:
    status = storage.validate_resolution(resolution)
    if status is None:
        raise ValueError("Укажите статус закрытия: measured, accepted_by_stakeholder или cancelled.")
    res_date = str(measured_date(date or date_cls.today().isoformat(), observed=True))
    if actor not in ("manual", "ai") or type(owner_confirmed) is not bool:
        raise ValueError("Укажите автора (manual или ai) и логическое подтверждение владельца.")
    clean_reason = str(require_line(reason, "основание")) if reason is not None else None
    if status == "accepted_by_stakeholder":
        if source is None:
            raise ValueError("Для приёмки заказчиком (accepted_by_stakeholder) нужна ссылка на источник решения.")
        if not clean_reason:
            raise ValueError("Для приёмки заказчиком (accepted_by_stakeholder) укажите краткое основание решения.")
    elif source is None and not (clean_reason and (dry_run or actor == "manual" or owner_confirmed)):
        raise ValueError("Укажите источник решения или пояснение с подтверждением владельца.")
    checked_source: EvidenceRef | None = None
    if source is not None:
        checked_source, _ = evidence.verify_source_line(root, dict(source), allow_originals=True)
        require_shared_sources(root, [checked_source])
    return status, res_date, clean_reason, checked_source


def is_task_already_closed(record: Mapping[str, Any], resolution: Mapping[str, Any] | None) -> bool:
    if record.get("completed"):
        return True
    if record.get("resolution") == "cancelled":
        return True
    if resolution and resolution.get("status") in ("accepted_by_stakeholder", "cancelled"):
        return True
    return False


def collect_descendant_tasks(root: Path, plan_svc: planning.Planning, seed_ids: Sequence[str]) -> list[str]:
    """Find transitive subtasks of seed_ids across active plans via plan_tree_core.parent_links."""
    children_by_parent: dict[str, list[str]] = defaultdict(list)
    for _, _, p_rec, _ in plan_svc.entries("plan"):
        if planning.closed_metadata(p_rec) is not None:
            continue
        parents = planning.parent_links(p_rec["body"], root=root, plan_id=p_rec["id"])
        for child_id, parent_id in parents.items():
            children_by_parent[str(parent_id)].append(str(child_id))

    ordered = list(dict.fromkeys(seed_ids))
    seen = set(ordered)
    queue = deque(ordered)
    while queue:
        cur = queue.popleft()
        for child_id in children_by_parent.get(cur, ()):
            if child_id not in seen:
                seen.add(child_id)
                ordered.append(child_id)
                queue.append(child_id)
    return ordered


def _load_snapshot(
    root: Path,
    plan_svc: planning.Planning,
) -> tuple[dict[str, TaskEntry], dict[str, list[str]], dict[str, ProjectEntry]]:
    all_tasks: dict[str, TaskEntry] = {}
    tasks_by_project: dict[str, list[str]] = defaultdict(list)
    for t_path, t_raw, t_rec, t_hdr in plan_svc.read_entries("task"):
        tid = str(t_rec["id"])
        all_tasks[tid] = (t_path, t_raw, t_rec, t_hdr)
        if t_rec.get("project"):
            tasks_by_project[str(t_rec["project"])].append(tid)

    all_projects: dict[str, ProjectEntry] = {}
    pending = storage.previous_versions(root)
    for p_path in storage.versioned_paths(root, storage.KINDS.values(), pending):
        if p_path not in pending and not storage.header_has(storage.read_header(p_path), b"type:", "project"):
            continue
        p_raw = storage.read_version(p_path, pending)
        try:
            p_rec, p_hdr = storage.parse_record(p_path, p_raw, kinds=("project",))
        except storage.UnmanagedMarkdown:
            continue
        if p_rec["id"] in all_projects:
            original = all_projects[p_rec["id"]][0]
            raise storage.ConflictError(storage.duplicate_message([original.relative_to(root), p_path.relative_to(root)]))
        state_store.apply_revision(root, p_rec)
        all_projects[p_rec["id"]] = (p_path, p_raw, p_rec, p_hdr)
    return all_tasks, tasks_by_project, all_projects


def _resolve_project_target(
    target_id: str,
    revision: str | None,
    include_tasks: bool,
    task_ids: Sequence[str] | None,
    root: Path,
    plan_svc: planning.Planning,
    all_projects: Mapping[str, ProjectEntry],
    tasks_by_project: Mapping[str, Sequence[str]],
) -> dict[str, Any]:
    if target_id not in all_projects:
        raise FileNotFoundError(f"Проект не найден: {target_id}")
    p_path, _, p_rec, _ = all_projects[target_id]
    if revision is not None and p_rec["revision"] != revision:
        raise storage.ConflictError("Карточка проекта изменилась. Перечитайте её перед закрытием.")
    target_summary = {
        "kind": "project",
        "id": target_id,
        "title": p_rec["title"],
        "path": p_path.relative_to(root).as_posix(),
        "currentStatus": p_rec.get("status"),
        "revision": p_rec["revision"],
    }
    candidate_task_ids: list[str] = []
    if include_tasks:
        seed = list(tasks_by_project.get(target_id, ()))
        if task_ids:
            seed.extend(task_ids)
        candidate_task_ids = collect_descendant_tasks(root, plan_svc, seed)
    return {
        "target_summary": target_summary,
        "candidate_project_ids": [target_id],
        "candidate_task_ids": candidate_task_ids,
        "kr_entry": None,
        "kr_open_criteria": [],
    }


def _resolve_kr_target(
    target_id: str,
    revision: str | None,
    status: str,
    include_tasks: bool,
    include_project: bool,
    include_criteria: bool,
    task_ids: Sequence[str] | None,
    root: Path,
    plan_svc: planning.Planning,
    kr_svc: okr_api.KeyResults,
    all_tasks: Mapping[str, TaskEntry],
    all_projects: Mapping[str, ProjectEntry],
) -> dict[str, Any]:
    kr_entry = kr_svc.find(target_id)
    kr_path, _, kr_rec, _ = kr_entry
    if kr_rec.get("objective_id"):
        kr_svc.active_plan(kr_svc.objective(kr_rec["objective_id"])["planId"])
    if revision is not None and kr_rec["revision"] != revision:
        raise storage.ConflictError("Ключевой результат изменился. Перечитайте его перед закрытием.")
    target_summary = {
        "kind": "key_result",
        "id": target_id,
        "title": kr_rec["title"],
        "path": kr_path.relative_to(root).as_posix(),
        "revision": kr_rec["revision"],
    }
    linked_ids, _ = planning.membership(kr_rec["body"], root=root, record=kr_rec, card_path=kr_path)
    seed = list(linked_ids)
    if task_ids:
        seed.extend(task_ids)
    candidate_task_ids = collect_descendant_tasks(root, plan_svc, seed) if include_tasks else []

    candidate_project_ids: list[str] = []
    if include_project:
        proj_cache = {
            pid: {"id": pid, "title": r["title"], "path": p.relative_to(root).as_posix()}
            for pid, (p, _, r, _) in all_projects.items()
        }
        rel_projs = [str(ctx["id"]) for ctx in okr_api.context_projects(root, kr_rec, proj_cache)]
        for tid in candidate_task_ids:
            t_item = all_tasks.get(tid)
            if t_item and t_item[2].get("project") and t_item[2]["project"] not in rel_projs:
                rel_projs.append(str(t_item[2]["project"]))
        candidate_project_ids = [pid for pid in rel_projs if pid in all_projects]

    kr_open_criteria: list[dict[str, Any]] = []
    if include_criteria and status in ("accepted_by_stakeholder", "cancelled"):
        summary = kr_svc.summarize(kr_path, kr_rec, detailed=True)
        for crit in summary.get("criteria", []):
            if crit.get("excludedFromCalculation"):
                continue
            if status == "accepted_by_stakeholder" and crit.get("met") is True:
                continue
            kr_open_criteria.append({
                "id": crit["id"],
                "title": crit["title"],
                "kind": crit["kind"],
                "met": crit.get("met"),
                "factualProgress": crit.get("factualProgress"),
            })
    return {
        "target_summary": target_summary,
        "candidate_project_ids": candidate_project_ids,
        "candidate_task_ids": candidate_task_ids,
        "kr_entry": kr_entry,
        "kr_open_criteria": kr_open_criteria,
    }


def _resolve_task_target(
    target_id: str,
    revision: str | None,
    include_tasks: bool,
    include_project: bool,
    task_ids: Sequence[str] | None,
    root: Path,
    plan_svc: planning.Planning,
    all_tasks: Mapping[str, TaskEntry],
    all_projects: Mapping[str, ProjectEntry],
) -> dict[str, Any]:
    if target_id not in all_tasks:
        raise FileNotFoundError(f"Задача не найдена: {target_id}")
    t_path, _, t_rec, _ = all_tasks[target_id]
    if revision is not None and t_rec["revision"] != revision:
        raise storage.ConflictError("Карточка задачи изменилась. Перечитайте её перед закрытием.")
    target_summary = {
        "kind": "task",
        "id": target_id,
        "title": t_rec["title"],
        "path": t_path.relative_to(root).as_posix(),
        "completed": t_rec.get("completed"),
        "resolution": t_rec.get("resolution"),
        "revision": t_rec["revision"],
    }
    seed = [target_id, *(task_ids or ())]
    candidate_task_ids = collect_descendant_tasks(root, plan_svc, seed) if include_tasks else [target_id]
    proj_id = t_rec.get("project")
    candidate_project_ids = [str(proj_id)] if include_project and proj_id in all_projects else []
    return {
        "target_summary": target_summary,
        "candidate_project_ids": candidate_project_ids,
        "candidate_task_ids": candidate_task_ids,
        "kr_entry": None,
        "kr_open_criteria": [],
    }


def _partition_candidate_tasks(
    root: Path,
    target_kind: str,
    target_id: str,
    candidate_task_ids: Sequence[str],
    all_tasks: Mapping[str, TaskEntry],
) -> tuple[list[TaskEntry], list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    open_tasks: list[TaskEntry] = []
    already_closed_tasks: list[dict[str, Any]] = []
    task_previews: list[dict[str, Any]] = []
    warnings: list[str] = []
    for tid in candidate_task_ids:
        if tid not in all_tasks:
            warnings.append(f"Связанная задача не найдена: {tid}")
            continue
        t_path, t_raw, t_rec, t_hdr = all_tasks[tid]
        cur_res = okr_api.current_resolution(root, t_rec, kind="task")
        cur_readiness = okr_api.current_readiness(root, t_rec)
        f_val = cur_readiness["value"] if cur_readiness else None
        row_info: dict[str, Any] = {
            "id": tid,
            "title": t_rec["title"],
            "path": t_path.relative_to(root).as_posix(),
            "currentCompleted": t_rec.get("completed"),
            "currentResolution": cur_res["status"] if cur_res else t_rec.get("resolution"),
            "factualReadiness": f_val,
        }
        if is_task_already_closed(t_rec, cur_res) and not (target_kind == "task" and tid == target_id):
            already_closed_tasks.append(row_info)
        else:
            open_tasks.append((t_path, t_raw, t_rec, t_hdr))
            task_previews.append({**row_info, "willUpdate": True})
    return open_tasks, already_closed_tasks, task_previews, warnings


def _evaluate_candidate_projects(
    root: Path,
    target_kind: str,
    status: str,
    force_project: bool,
    candidate_project_ids: Sequence[str],
    candidate_task_set: set[str],
    all_projects: Mapping[str, ProjectEntry],
    all_tasks: Mapping[str, TaskEntry],
    tasks_by_project: Mapping[str, Sequence[str]],
) -> tuple[list[ProjectEntry], list[dict[str, Any]], list[str]]:
    projects_to_close: list[ProjectEntry] = []
    project_previews: list[dict[str, Any]] = []
    warnings: list[str] = []
    new_proj_status = "cancelled" if status == "cancelled" else "done"
    for pid in candidate_project_ids:
        p_path, p_raw, p_rec, p_hdr = all_projects[pid]
        p_rel = p_path.relative_to(root).as_posix()
        already_closed = bool(direction_overview.is_closed_project_status(p_rec.get("status")))
        outside_open: list[dict[str, Any]] = []
        for other_tid in tasks_by_project.get(pid, ()):
            if other_tid in candidate_task_set or other_tid not in all_tasks:
                continue
            _, _, o_rec, _ = all_tasks[other_tid]
            o_res = okr_api.current_resolution(root, o_rec, kind="task")
            if not is_task_already_closed(o_rec, o_res):
                outside_open.append({"id": other_tid, "title": o_rec["title"]})
        can_close = not already_closed and (target_kind == "project" or not outside_open or force_project)
        if not already_closed and not can_close and outside_open:
            titles = ", ".join(str(item["title"]) for item in outside_open[:3])
            warnings.append(
                f"Проект «{p_rec['title']}» не закрыт автоматически: остались открытые задачи вне этого закрытия ({titles}). "
                "Передайте force_project=true для принудительного закрытия."
            )
        project_previews.append({
            "id": pid,
            "title": p_rec["title"],
            "path": p_rel,
            "currentStatus": p_rec.get("status"),
            "nextStep": p_rec.get("next_step"),
            "alreadyClosed": already_closed,
            "willClose": can_close,
            "newStatus": new_proj_status if can_close else p_rec.get("status"),
            "willClearNextStep": bool(can_close and p_rec.get("next_step")),
            "remainingOpenTasks": outside_open,
        })
        if can_close:
            projects_to_close.append((p_path, p_raw, p_rec, p_hdr))
    return projects_to_close, project_previews, warnings


def build_cascade_plan(
    root: Path,
    *,
    target_kind: str,
    target_id: str,
    status: str,
    revision: str | None,
    include_project: bool,
    include_tasks: bool,
    include_criteria: bool,
    force_project: bool,
    task_ids: Sequence[str] | None,
) -> dict[str, Any]:
    plan_svc = planning.Planning(root)
    kr_svc = okr_api.KeyResults(root)
    all_tasks, tasks_by_project, all_projects = _load_snapshot(root, plan_svc)

    if target_kind == "project":
        resolved = _resolve_project_target(
            target_id, revision, include_tasks, task_ids, root, plan_svc, all_projects, tasks_by_project,
        )
    elif target_kind == "key_result":
        resolved = _resolve_kr_target(
            target_id, revision, status, include_tasks, include_project, include_criteria, task_ids,
            root, plan_svc, kr_svc, all_tasks, all_projects,
        )
    else:
        resolved = _resolve_task_target(
            target_id, revision, include_tasks, include_project, task_ids, root, plan_svc, all_tasks, all_projects,
        )

    candidate_task_ids: list[str] = resolved["candidate_task_ids"]
    candidate_project_ids: list[str] = resolved["candidate_project_ids"]
    open_tasks, already_closed_tasks, task_previews, task_warnings = _partition_candidate_tasks(
        root, target_kind, target_id, candidate_task_ids, all_tasks,
    )
    projects_to_close, project_previews, proj_warnings = _evaluate_candidate_projects(
        root, target_kind, status, force_project, candidate_project_ids, set(candidate_task_ids),
        all_projects, all_tasks, tasks_by_project,
    )
    return {
        "target_summary": resolved["target_summary"],
        "kr_entry": resolved["kr_entry"],
        "kr_open_criteria": resolved["kr_open_criteria"],
        "open_tasks": open_tasks,
        "already_closed_tasks": already_closed_tasks,
        "task_previews": task_previews,
        "projects_to_close": projects_to_close,
        "project_previews": project_previews,
        "warnings": [*task_warnings, *proj_warnings],
    }


def format_dry_run_result(
    status: str,
    res_date: str,
    clean_reason: str | None,
    checked_source: EvidenceRef | None,
    plan: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "action": "close_with_cascade",
        "dryRun": True,
        "resolution": status,
        "date": res_date,
        "reason": clean_reason,
        "source": checked_source,
        "target": plan["target_summary"],
        "projects": plan["project_previews"],
        "tasks": plan["task_previews"],
        "tasksAlreadyClosed": plan["already_closed_tasks"],
        "criteria": plan["kr_open_criteria"],
        "warnings": plan["warnings"],
    }
