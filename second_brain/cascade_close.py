"""Audited stakeholder acceptance, cancellation, and atomic cascade closing across Gantt, OKRs, tasks, and projects."""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import date as date_cls, datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from . import (cycles, direction_overview, evidence, okr, okr_criteria, okr_links, okr_readiness,
               plan_core, plan_tree_core, planning, schedule, state_store, storage)
from .okr_core import measured_date, require_line, valid_revision
from .types import EvidenceRef, Record


def _validate_bool(value, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"Параметр {name} должен быть логическим значением.")
    return value


def _prepare_resolution_request(
    root: Path,
    *,
    resolution: str,
    date: str | None,
    reason: str | None,
    source: dict | None,
    actor: str,
    owner_confirmed: bool,
) -> tuple[str, str, str | None, EvidenceRef | None]:
    status = storage.validate_resolution(resolution)
    if status is None:
        raise ValueError("Укажите статус закрытия: measured, accepted_by_stakeholder или cancelled.")
    res_date = measured_date(date or date_cls.today().isoformat(), observed=True)
    if actor not in ("manual", "ai") or type(owner_confirmed) is not bool:
        raise ValueError("Укажите автора (manual или ai) и логическое подтверждение владельца.")
    clean_reason = require_line(reason, "основание") if reason is not None else None
    if status == "accepted_by_stakeholder":
        if source is None:
            raise ValueError("Для приёмки заказчиком (accepted_by_stakeholder) нужна ссылка на источник решения.")
        if not clean_reason:
            raise ValueError("Для приёмки заказчиком (accepted_by_stakeholder) укажите краткое основание решения.")
    elif source is None and not (clean_reason and (actor == "manual" or owner_confirmed)):
        raise ValueError("Укажите источник решения или пояснение с подтверждением владельца.")
    checked_source: EvidenceRef | None = None
    if source is not None:
        checked_source, _ = evidence.verify_source_line(root, source, allow_originals=True)
    return status, res_date, clean_reason, checked_source


def _is_task_already_closed(record: Mapping[str, Any], resolution: dict | None) -> bool:
    if record.get("completed"):
        return True
    if record.get("resolution") == "cancelled":
        return True
    if resolution and resolution.get("status") in ("accepted_by_stakeholder", "cancelled"):
        return True
    return False


def _prepare_task_close(
    root: Path,
    path: Path,
    raw: bytes,
    record: Mapping[str, Any],
    header: bytes,
    *,
    status: str,
    res_date: str,
    reason: str | None,
    checked_source: EvidenceRef | None,
    actor: str,
    owner_confirmed: bool,
    stamp: str,
) -> tuple[list[tuple], dict]:
    """Prepare atomic Markdown + Settings/State mutations for one task while preserving factual readiness."""
    rel = path.relative_to(root).as_posix()
    latest_reading = okr_readiness.current_readiness(root, record)
    factual_val = latest_reading["value"] if latest_reading else None
    factual_count = latest_reading.get("count") if latest_reading else None

    target_completed = res_date if status in ("measured", "accepted_by_stakeholder") else None
    before_completed = record.get("completed")
    before_resolution = record.get("resolution")

    header_changes: dict[str, Any] = {}
    if before_resolution != status:
        header_changes["resolution"] = status
    if before_completed != target_completed:
        header_changes["completed"] = target_completed

    updated_raw = raw
    if header_changes:
        new_header = storage.patch_header(header, record, header_changes)
        body_bytes = record["body"].encode("utf-8")
        if body_bytes and not new_header.endswith((b"\r", b"\n")):
            new_header += storage.header_newline(new_header).encode("ascii")
        updated_raw = new_header + body_bytes
        storage.parse_record(path, updated_raw, kinds=("task",), optional_scalars=plan_core.TASK_SCALARS)

    clean_src = {k: v for k, v in checked_source.items() if k != "href"} if checked_source else None
    res_payload = {
        "status": status,
        "date": res_date,
        "reason": reason,
        "actor": actor,
        "ownerConfirmed": owner_confirmed,
        "source": clean_src,
        "updated": stamp,
        **({"factualReadiness": factual_val} if factual_val is not None else {}),
        **({"factualCount": list(factual_count)} if factual_count is not None else {}),
    }

    domains: dict = {"resolution": res_payload}
    if before_completed != target_completed:
        entries = schedule.read_entries(record, rel, root=root)
        sources_list = [clean_src] if clean_src is not None else []
        req = {
            "field": "completed",
            "after": target_completed,
            "actor": actor,
            "reason": reason,
            "sources": sources_list,
            "ownerConfirmed": owner_confirmed,
        }
        change_rev = hashlib.sha256(
            json.dumps(["cascade-schedule", record["id"], record["revision"], req, stamp],
                       ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        req_hash = schedule.payload_hash(req)
        new_entry = {
            "field": "completed",
            "before": before_completed,
            "after": target_completed,
            "actor": actor,
            "ownerConfirmed": owner_confirmed,
            "reason": reason,
            "sources": sources_list,
            "updated": stamp,
            "revision": change_rev,
            "requestHash": req_hash,
        }
        domains["scheduleHistory"] = [schedule.entry_to_state(e) for e in entries] + [schedule.entry_to_state(new_entry)]

    s_path, s_before, s_after = state_store.prepare_domains(root, "task", record["id"], domains)
    ops: list[tuple] = []
    if updated_raw != raw:
        ops.append((path, raw, updated_raw))
    if s_after != s_before:
        ops.append((s_path, s_before, s_after, path))

    new_rev = state_store.effective_revision(
        root, "task", record["id"], hashlib.sha256(updated_raw).hexdigest(), state_bytes=s_after
    )
    info = {
        "id": record["id"],
        "title": record["title"],
        "path": rel,
        "completed": target_completed,
        "resolution": status,
        "factualReadiness": factual_val,
        "factualCount": factual_count,
        "revision": new_rev,
    }
    return ops, info


def _prepare_project_close(
    root: Path,
    path: Path,
    raw: bytes,
    record: Mapping[str, Any],
    header: bytes,
    *,
    status: str,
    res_date: str,
    reason: str | None,
    checked_source: EvidenceRef | None,
    actor: str,
    owner_confirmed: bool,
    stamp: str,
) -> tuple[list[tuple], dict]:
    """Prepare atomic Markdown + Settings/State mutations for closing one project."""
    rel = path.relative_to(root).as_posix()
    new_project_status = "cancelled" if status == "cancelled" else "done"
    header_changes: dict[str, Any] = {}
    if record.get("status") != new_project_status:
        header_changes["status"] = new_project_status
    if record.get("resolution") != status:
        header_changes["resolution"] = status
    if record.get("next_step") is not None:
        header_changes["next_step"] = None

    updated_raw = raw
    if header_changes:
        new_header = storage.patch_header(header, record, header_changes)
        body_bytes = record["body"].encode("utf-8")
        if body_bytes and not new_header.endswith((b"\r", b"\n")):
            new_header += storage.header_newline(new_header).encode("ascii")
        updated_raw = new_header + body_bytes
        storage.parse_record(path, updated_raw, kinds=("project",))

    clean_src = {k: v for k, v in checked_source.items() if k != "href"} if checked_source else None
    res_payload = {
        "status": status,
        "date": res_date,
        "reason": reason,
        "actor": actor,
        "ownerConfirmed": owner_confirmed,
        "source": clean_src,
        "updated": stamp,
    }
    s_path, s_before, s_after = state_store.prepare_domains(root, "project", record["id"], {"resolution": res_payload})
    ops: list[tuple] = []
    if updated_raw != raw:
        ops.append((path, raw, updated_raw))
    if s_after != s_before:
        ops.append((s_path, s_before, s_after, path))

    new_rev = state_store.effective_revision(
        root, "project", record["id"], hashlib.sha256(updated_raw).hexdigest(), state_bytes=s_after
    )
    info = {
        "id": record["id"],
        "title": record["title"],
        "path": rel,
        "previousStatus": record.get("status"),
        "status": new_project_status,
        "resolution": status,
        "clearedNextStep": record.get("next_step") is not None,
        "revision": new_rev,
    }
    return ops, info


def resolve_item(
    root: Path,
    *,
    kind: str,
    item_id: str,
    resolution: str,
    date: str | None = None,
    reason: str | None = None,
    source: dict | None = None,
    actor: str = "manual",
    owner_confirmed: bool = True,
    revision: str | None = None,
) -> dict:
    """Apply an audited resolution (measured / accepted_by_stakeholder / cancelled) to one task or project."""
    if kind not in ("task", "project"):
        raise ValueError("Укажите тип карточки: task или project.")
    if revision is not None:
        valid_revision(revision)
    root = Path(root).expanduser().resolve()
    with storage.write_lock(root):
        status, res_date, clean_reason, checked_source = _prepare_resolution_request(
            root,
            resolution=resolution,
            date=date,
            reason=reason,
            source=source,
            actor=actor,
            owner_confirmed=owner_confirmed,
        )
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if kind == "task":
            plan_svc = planning.Planning(root)
            path, raw, record, header = plan_svc.find("task", item_id)
            if revision is not None and record["revision"] != revision:
                raise storage.ConflictError("Карточка задачи изменилась. Перечитайте её перед закрытием.")
            ops, info = _prepare_task_close(
                root, path, raw, record, header,
                status=status, res_date=res_date, reason=clean_reason, checked_source=checked_source,
                actor=actor, owner_confirmed=owner_confirmed, stamp=stamp,
            )
        else:
            path = storage.find_record(root, item_id)
            raw = path.read_bytes()
            record, header = storage.parse_record(path, raw, kinds=("project",))
            state_store.apply_revision(root, record)
            if revision is not None and record["revision"] != revision:
                raise storage.ConflictError("Карточка проекта изменилась. Перечитайте её перед закрытием.")
            ops, info = _prepare_project_close(
                root, path, raw, record, header,
                status=status, res_date=res_date, reason=clean_reason, checked_source=checked_source,
                actor=actor, owner_confirmed=owner_confirmed, stamp=stamp,
            )
        if ops:
            storage.publish_transaction(root, ops)
        return {
            "action": "set_resolution",
            "kind": kind,
            "resolution": status,
            "date": res_date,
            "reason": clean_reason,
            "source": checked_source,
            "item": info,
        }


def _collect_descendant_tasks(root: Path, plan_svc: planning.Planning, seed_ids: list[str]) -> list[str]:
    """Find transitive subtasks of seed_ids across active plans via plan_tree_core.parent_links."""
    children_by_parent: dict[str, list[str]] = defaultdict(list)
    for _, _, p_rec, _ in plan_svc.entries("plan"):
        if cycles.closed_metadata(p_rec) is not None:
            continue
        parents = plan_tree_core.parent_links(p_rec["body"], root=root, plan_id=p_rec["id"])
        for child_id, parent_id in parents.items():
            children_by_parent[parent_id].append(child_id)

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


def close_with_cascade(
    root: Path,
    *,
    target_kind: str,
    target_id: str,
    resolution: str = "measured",
    date: str | None = None,
    reason: str | None = None,
    source: dict | None = None,
    actor: str = "manual",
    owner_confirmed: bool = True,
    revision: str | None = None,
    include_project: bool = True,
    include_tasks: bool = True,
    include_criteria: bool = True,
    force_project: bool = False,
    task_ids: list[str] | None = None,
    dry_run: bool = False,
) -> dict:
    """Close a project, key result, or task with synchronized Gantt ↔ Project cascade."""
    if target_kind not in ("project", "key_result", "task"):
        raise ValueError("Укажите target_kind: project, key_result или task.")
    for val, label in (
        (include_project, "include_project"),
        (include_tasks, "include_tasks"),
        (include_criteria, "include_criteria"),
        (force_project, "force_project"),
        (dry_run, "dry_run"),
    ):
        _validate_bool(val, label)
    if revision is not None:
        valid_revision(revision)
    if task_ids is not None:
        if not isinstance(task_ids, list) or any(not isinstance(t, str) or not t.strip() for t in task_ids):
            raise ValueError("Параметр task_ids должен быть списком непустых ID задач.")

    root = Path(root).expanduser().resolve()
    lock = storage.vault_lock(root, write=False) if dry_run else storage.write_lock(root)
    with lock:
        status, res_date, clean_reason, checked_source = _prepare_resolution_request(
            root,
            resolution=resolution,
            date=date,
            reason=reason,
            source=source,
            actor=actor,
            owner_confirmed=owner_confirmed,
        )

        plan_svc = planning.Planning(root)
        kr_svc = okr.KeyResults(root)

        # Index all tasks and projects once under the lock.
        all_tasks: dict[str, tuple[Path, bytes, dict, bytes]] = {}
        tasks_by_project: dict[str, list[str]] = defaultdict(list)
        for t_path, t_raw, t_rec, t_hdr in plan_svc.read_entries("task"):
            all_tasks[t_rec["id"]] = (t_path, t_raw, t_rec, t_hdr)
            if t_rec.get("project"):
                tasks_by_project[t_rec["project"]].append(t_rec["id"])

        all_projects: dict[str, tuple[Path, bytes, Record, bytes]] = {}
        for p_path in storage.iter_markdown_paths(root, folders=(storage.KINDS["project"],)):
            p_raw = p_path.read_bytes()
            try:
                p_rec, p_hdr = storage.parse_record(p_path, p_raw, kinds=("project",))
            except storage.UnmanagedMarkdown:
                continue
            state_store.apply_revision(root, p_rec)
            all_projects[p_rec["id"]] = (p_path, p_raw, p_rec, p_hdr)

        warnings: list[str] = []
        candidate_task_ids: list[str] = []
        candidate_project_ids: list[str] = []
        kr_entry = None
        kr_open_criteria: list[dict] = []
        target_summary: dict = {}

        if target_kind == "project":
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
            candidate_project_ids = [target_id]
            if include_tasks:
                seed = list(tasks_by_project.get(target_id, []))
                if task_ids:
                    seed.extend(task_ids)
                candidate_task_ids = _collect_descendant_tasks(root, plan_svc, seed)

        elif target_kind == "key_result":
            kr_entry = kr_svc.find(target_id)
            kr_path, _, kr_rec, _ = kr_entry
            if revision is not None and kr_rec["revision"] != revision:
                raise storage.ConflictError("Ключевой результат изменился. Перечитайте его перед закрытием.")
            target_summary = {
                "kind": "key_result",
                "id": target_id,
                "title": kr_rec["title"],
                "path": kr_path.relative_to(root).as_posix(),
                "revision": kr_rec["revision"],
            }
            linked_ids, _ = plan_core.membership(kr_rec["body"], root=root, record=kr_rec, card_path=kr_path)
            seed = list(linked_ids)
            if task_ids:
                seed.extend(task_ids)
            if include_tasks:
                candidate_task_ids = _collect_descendant_tasks(root, plan_svc, seed)
            if include_project:
                proj_cache = {
                    pid: {"id": pid, "title": r["title"], "path": p.relative_to(root).as_posix()}
                    for pid, (p, _, r, _) in all_projects.items()
                }
                rel_projs = [ctx["id"] for ctx in okr_links.context_projects(root, kr_rec, proj_cache)]
                for tid in candidate_task_ids:
                    t_item = all_tasks.get(tid)
                    if t_item and t_item[2].get("project") and t_item[2]["project"] not in rel_projs:
                        rel_projs.append(t_item[2]["project"])
                candidate_project_ids = [pid for pid in rel_projs if pid in all_projects]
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

        else:  # target_kind == "task"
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
            seed = [target_id, *(task_ids or [])]
            candidate_task_ids = _collect_descendant_tasks(root, plan_svc, seed) if include_tasks else [target_id]
            if include_project and t_rec.get("project") in all_projects:
                candidate_project_ids = [t_rec["project"]]

        # Partition candidate tasks into open vs already closed.
        candidate_task_set = set(candidate_task_ids)
        open_tasks: list[tuple[Path, bytes, dict, bytes]] = []
        already_closed_tasks: list[dict] = []
        task_previews: list[dict] = []
        for tid in candidate_task_ids:
            if tid not in all_tasks:
                warnings.append(f"Связанная задача не найдена: {tid}")
                continue
            t_path, t_raw, t_rec, t_hdr = all_tasks[tid]
            cur_res = okr_readiness.current_resolution(root, t_rec, kind="task")
            cur_readiness = okr_readiness.current_readiness(root, t_rec)
            f_val = cur_readiness["value"] if cur_readiness else None
            row_info = {
                "id": tid,
                "title": t_rec["title"],
                "path": t_path.relative_to(root).as_posix(),
                "currentCompleted": t_rec.get("completed"),
                "currentResolution": cur_res["status"] if cur_res else t_rec.get("resolution"),
                "factualReadiness": f_val,
            }
            if _is_task_already_closed(t_rec, cur_res) and not (target_kind == "task" and tid == target_id):
                already_closed_tasks.append(row_info)
            else:
                open_tasks.append((t_path, t_raw, t_rec, t_hdr))
                task_previews.append({**row_info, "willUpdate": True})

        # Determine which related projects can safely be closed.
        projects_to_close: list[tuple[Path, bytes, Record, bytes]] = []
        project_previews: list[dict] = []
        new_proj_status = "cancelled" if status == "cancelled" else "done"
        for pid in candidate_project_ids:
            p_path, p_raw, p_rec, p_hdr = all_projects[pid]
            p_rel = p_path.relative_to(root).as_posix()
            already_closed = direction_overview.is_closed_project_status(p_rec.get("status"))
            outside_open = []
            for other_tid in tasks_by_project.get(pid, ()):
                if other_tid in candidate_task_set or other_tid not in all_tasks:
                    continue
                _, _, o_rec, _ = all_tasks[other_tid]
                o_res = okr_readiness.current_resolution(root, o_rec, kind="task")
                if not _is_task_already_closed(o_rec, o_res):
                    outside_open.append({"id": other_tid, "title": o_rec["title"]})
            can_close = (
                not already_closed
                and (target_kind == "project" or not outside_open or force_project)
            )
            if not already_closed and not can_close and outside_open:
                titles = ", ".join(item["title"] for item in outside_open[:3])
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

        if dry_run:
            return {
                "action": "close_with_cascade",
                "dryRun": True,
                "resolution": status,
                "date": res_date,
                "reason": clean_reason,
                "source": checked_source,
                "target": target_summary,
                "projects": project_previews,
                "tasks": task_previews,
                "tasksAlreadyClosed": already_closed_tasks,
                "criteria": kr_open_criteria,
                "warnings": warnings,
            }

        # Apply all mutations in ONE atomic publish_transaction!
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        tx_ops: list[tuple] = []
        updated_projects: list[dict] = []
        updated_tasks: list[dict] = []
        resolved_criteria: list[dict] = []

        for p_path, p_raw, p_rec, p_hdr in projects_to_close:
            ops, info = _prepare_project_close(
                root, p_path, p_raw, p_rec, p_hdr,
                status=status, res_date=res_date, reason=clean_reason, checked_source=checked_source,
                actor=actor, owner_confirmed=owner_confirmed, stamp=stamp,
            )
            tx_ops.extend(ops)
            updated_projects.append(info)

        for t_path, t_raw, t_rec, t_hdr in open_tasks:
            ops, info = _prepare_task_close(
                root, t_path, t_raw, t_rec, t_hdr,
                status=status, res_date=res_date, reason=clean_reason, checked_source=checked_source,
                actor=actor, owner_confirmed=owner_confirmed, stamp=stamp,
            )
            tx_ops.extend(ops)
            updated_tasks.append(info)

        if kr_entry is not None and kr_open_criteria:
            kr_path, _, kr_rec, _ = kr_entry
            _, existing_events = okr_criteria.read_events(kr_rec, root=root)
            clean_src = {k: v for k, v in checked_source.items() if k != "href"} if checked_source else None
            new_events = []
            for crit in kr_open_criteria:
                new_events.append({
                    "id": crit["id"],
                    "event": "resolve",
                    "resolution": status,
                    "date": res_date,
                    "reason": clean_reason,
                    "actor": actor,
                    "ownerConfirmed": owner_confirmed,
                    "source": clean_src,
                    "changedAt": stamp,
                })
                resolved_criteria.append({**crit, "resolution": status})
            all_events = [okr_criteria.event_to_state(e) for e in existing_events] + [
                okr_criteria.event_to_state(e) for e in new_events
            ]
            # Validate full criteria event stream before committing
            check_criteria: dict[str, Any] = {}
            for item in all_events:
                okr_criteria.replay_event(check_criteria, item)
            s_path, s_before, s_after = state_store.prepare_domains(
                root, "key_result", kr_rec["id"], {"criteriaEvents": all_events}
            )
            if s_after != s_before:
                tx_ops.append((s_path, s_before, s_after, kr_path))

        if tx_ops:
            storage.publish_transaction(root, tx_ops)

        updated_paths = list(dict.fromkeys(op[0].relative_to(root).as_posix() for op in tx_ops))
        return {
            "action": "close_with_cascade",
            "dryRun": False,
            "resolution": status,
            "date": res_date,
            "reason": clean_reason,
            "source": checked_source,
            "target": target_summary,
            "projectsUpdated": updated_projects,
            "projectsSkipped": [p for p in project_previews if not p["willClose"]],
            "tasksUpdated": updated_tasks,
            "tasksAlreadyClosed": already_closed_tasks,
            "criteriaResolved": resolved_criteria,
            "warnings": warnings,
            "updatedPaths": updated_paths,
        }
