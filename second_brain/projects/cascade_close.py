"""Audited stakeholder acceptance, cancellation, and atomic cascade closing across Gantt, OKRs, tasks, and projects."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..core import (
    state_store,
    storage,
)
from . import cascade_close_plan
from ..okr import api as okr_api
from ..okr.api import valid_revision
from ..planning import api as planning
from ..core.types import EvidenceRef


def _patch_record_raw(
    path: Path,
    raw: bytes,
    header: bytes,
    record: Mapping[str, Any],
    header_changes: Mapping[str, Any],
    *,
    kinds: tuple[str, ...],
    optional_scalars: tuple[str, ...] = (),
) -> bytes:
    if not header_changes:
        return raw
    new_header = storage.patch_header(header, record, header_changes)
    body_bytes = str(record["body"]).encode("utf-8")
    if body_bytes and not new_header.endswith((b"\r", b"\n")):
        new_header += storage.header_newline(new_header).encode("ascii")
    updated_raw = new_header + body_bytes
    storage.parse_record(path, updated_raw, kinds=kinds, optional_scalars=optional_scalars)
    return updated_raw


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
) -> tuple[list[tuple[Any, ...]], dict[str, Any]]:
    """Prepare atomic Markdown + Settings/State mutations for one task while preserving factual readiness."""
    rel = path.relative_to(root).as_posix()
    latest_reading = okr_api.current_readiness(root, record)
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

    updated_raw = _patch_record_raw(
        path, raw, header, record, header_changes,
        kinds=("task",), optional_scalars=planning.TASK_SCALARS,
    )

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

    domains: dict[str, Any] = {"resolution": res_payload}
    if before_completed != target_completed:
        entries = planning.read_schedule_entries(record, rel, root=root)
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
        req_hash = planning.payload_hash(req)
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
        domains["scheduleHistory"] = [planning.entry_to_state(e) for e in entries] + [planning.entry_to_state(new_entry)]

    s_path, s_before, s_after = state_store.prepare_domains(root, "task", record["id"], domains)
    ops: list[tuple[Any, ...]] = []
    if updated_raw != raw:
        ops.append((path, raw, updated_raw))
    if s_after != s_before:
        ops.append((s_path, s_before, s_after, path if updated_raw != raw else None))

    new_rev = state_store.effective_revision(
        root, "task", record["id"], hashlib.sha256(updated_raw).hexdigest(), state_bytes=s_after
    )
    info: dict[str, Any] = {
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
) -> tuple[list[tuple[Any, ...]], dict[str, Any]]:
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

    updated_raw = _patch_record_raw(path, raw, header, record, header_changes, kinds=("project",))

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
    ops: list[tuple[Any, ...]] = []
    if updated_raw != raw:
        ops.append((path, raw, updated_raw))
    if s_after != s_before:
        ops.append((s_path, s_before, s_after, path if updated_raw != raw else None))

    new_rev = state_store.effective_revision(
        root, "project", record["id"], hashlib.sha256(updated_raw).hexdigest(), state_bytes=s_after
    )
    info: dict[str, Any] = {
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


def _prepare_kr_criteria_ops(
    root: Path,
    kr_entry: tuple[Path, bytes, Mapping[str, Any], bytes],
    kr_open_criteria: Sequence[Mapping[str, Any]],
    *,
    status: str,
    res_date: str,
    reason: str | None,
    checked_source: EvidenceRef | None,
    actor: str,
    owner_confirmed: bool,
    stamp: str,
) -> tuple[list[tuple[Any, ...]], list[dict[str, Any]]]:
    kr_path, _, kr_rec, _ = kr_entry
    _, existing_events = okr_api.read_events(kr_rec, root=root)
    clean_src = {k: v for k, v in checked_source.items() if k != "href"} if checked_source else None
    new_events: list[dict[str, Any]] = []
    resolved_criteria: list[dict[str, Any]] = []
    for crit in kr_open_criteria:
        new_events.append({
            "id": crit["id"],
            "event": "resolve",
            "resolution": status,
            "date": res_date,
            "reason": reason,
            "actor": actor,
            "ownerConfirmed": owner_confirmed,
            "source": clean_src,
            "changedAt": stamp,
        })
        resolved_criteria.append({**crit, "resolution": status})
    all_events = [okr_api.event_to_state(e) for e in existing_events] + [
        okr_api.event_to_state(e) for e in new_events
    ]
    check_criteria: dict[str, Any] = {}
    for item in all_events:
        okr_api.replay_event(check_criteria, item)
    s_path, s_before, s_after = state_store.prepare_domains(
        root, "key_result", kr_rec["id"], {"criteriaEvents": all_events}
    )
    # Criteria are state-only. A journal pair requires an actual Markdown operation to recover.
    ops: list[tuple[Any, ...]] = [(s_path, s_before, s_after)] if s_after != s_before else []
    return ops, resolved_criteria


def resolve_item(
    root: Path,
    *,
    kind: str,
    item_id: str,
    resolution: str,
    date: str | None = None,
    reason: str | None = None,
    source: dict[str, Any] | None = None,
    actor: str = "manual",
    owner_confirmed: bool = True,
    revision: str | None = None,
) -> dict[str, Any]:
    """Apply an audited resolution (measured / accepted_by_stakeholder / cancelled) to one task or project."""
    if kind not in ("task", "project"):
        raise ValueError("Укажите тип карточки: task или project.")
    if revision is not None:
        valid_revision(revision)
    root = Path(root).expanduser().resolve()
    with storage.write_lock(root):
        status, res_date, clean_reason, checked_source = cascade_close_plan.prepare_resolution_request(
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
            path, raw, task_record, header = plan_svc.find("task", item_id)
            if revision is not None and task_record["revision"] != revision:
                raise storage.ConflictError("Карточка задачи изменилась. Перечитайте её перед закрытием.")
            ops, info = _prepare_task_close(
                root, path, raw, task_record, header,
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


def _cascade_revision(plan: Mapping[str, Any], preview: Mapping[str, Any]) -> str:
    # The public preview omits child revisions. A manual edit need not change its visible fields.
    revisions = [
        (record["id"], record["revision"])
        for entries in (plan["projects_to_close"], plan["open_tasks"])
        for _, _, record, _ in entries
    ]
    data = json.dumps([preview, revisions], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def _validate_cascade_args(
    target_kind: str,
    *,
    include_project: bool,
    include_tasks: bool,
    include_criteria: bool,
    force_project: bool,
    dry_run: bool,
    revision: str | None,
    task_ids: list[str] | None,
) -> None:
    if target_kind not in ("project", "key_result", "task"):
        raise ValueError("Укажите target_kind: project, key_result или task.")
    for val, label in (
        (include_project, "include_project"),
        (include_tasks, "include_tasks"),
        (include_criteria, "include_criteria"),
        (force_project, "force_project"),
        (dry_run, "dry_run"),
    ):
        cascade_close_plan.validate_bool(val, label)
    if revision is not None:
        valid_revision(revision)
    if task_ids is not None:
        if not isinstance(task_ids, list) or any(not isinstance(t, str) or not t.strip() for t in task_ids):
            raise ValueError("Параметр task_ids должен быть списком непустых ID задач.")


def _tx_change_metadata(
    root: Path,
    op: tuple[Any, ...],
    *,
    record_kind: str,
    record_id: str,
) -> dict[str, Any]:
    path, before, after = op[0], op[1], op[2]
    paired = op[3] if len(op) == 4 else None
    action = "create" if before is None else ("delete" if after is None else "update")
    return {
        "relPath": path.relative_to(root).as_posix(),
        "recordKind": record_kind,
        "recordId": record_id,
        "action": action,
        "beforeBytes": before,
        "afterBytes": after,
        "pairedPath": paired.relative_to(root).as_posix() if paired is not None else None,
    }


def _plan_cascade_under_lock(
    root: Path,
    *,
    target_kind: str,
    target_id: str,
    resolution: str,
    date: str | None,
    reason: str | None,
    source: dict[str, Any] | None,
    actor: str,
    owner_confirmed: bool,
    revision: str | None,
    include_project: bool,
    include_tasks: bool,
    include_criteria: bool,
    force_project: bool,
    task_ids: list[str] | None,
    dry_run: bool,
    preview_revision: str | None,
    stamp: str | None = None,
) -> dict[str, Any]:
    status, res_date, clean_reason, checked_source = cascade_close_plan.prepare_resolution_request(
        root,
        resolution=resolution,
        date=date,
        reason=reason,
        source=source,
        actor=actor,
        owner_confirmed=owner_confirmed,
        dry_run=dry_run,
    )
    plan = cascade_close_plan.build_cascade_plan(
        root,
        target_kind=target_kind,
        target_id=target_id,
        status=status,
        revision=revision,
        include_project=include_project,
        include_tasks=include_tasks,
        include_criteria=include_criteria,
        force_project=force_project,
        task_ids=task_ids,
        res_date=res_date,
        checked_source=checked_source,
    )
    preview = cascade_close_plan.format_dry_run_result(
        status, res_date, clean_reason, checked_source, plan,
    )
    current_cascade_rev = _cascade_revision(plan, preview)
    preview["cascadeRevision"] = current_cascade_rev
    if not dry_run and preview_revision is not None and current_cascade_rev != preview_revision:
        raise storage.ConflictError("План каскадного закрытия изменился. Повторите предпросмотр.")
    if dry_run:
        return {
            "dryRun": True,
            "preview": preview,
            "cascadeRevision": current_cascade_rev,
            "previewConfirmed": False,
            "status": status,
            "date": res_date,
            "reason": clean_reason,
            "source": checked_source,
            "target": plan["target_summary"],
            "txOps": [],
            "changes": [],
            "guards": plan["guards"],
            "result": preview,
        }

    op_stamp = stamp or datetime.now(timezone.utc).isoformat(timespec="seconds")
    tx_ops: list[tuple[Any, ...]] = []
    changes: list[dict[str, Any]] = []
    updated_projects: list[dict[str, Any]] = []
    updated_tasks: list[dict[str, Any]] = []
    resolved_criteria: list[dict[str, Any]] = []

    for p_path, p_raw, p_rec, p_hdr in plan["projects_to_close"]:
        ops, info = _prepare_project_close(
            root, p_path, p_raw, p_rec, p_hdr,
            status=status, res_date=res_date, reason=clean_reason, checked_source=checked_source,
            actor=actor, owner_confirmed=owner_confirmed, stamp=op_stamp,
        )
        tx_ops.extend(ops)
        changes.extend(_tx_change_metadata(root, op, record_kind="project", record_id=p_rec["id"]) for op in ops)
        updated_projects.append(info)

    for t_path, t_raw, t_rec, t_hdr in plan["open_tasks"]:
        ops, info = _prepare_task_close(
            root, t_path, t_raw, t_rec, t_hdr,
            status=status, res_date=res_date, reason=clean_reason, checked_source=checked_source,
            actor=actor, owner_confirmed=owner_confirmed, stamp=op_stamp,
        )
        tx_ops.extend(ops)
        changes.extend(_tx_change_metadata(root, op, record_kind="task", record_id=t_rec["id"]) for op in ops)
        updated_tasks.append(info)

    kr_entry = plan["kr_entry"]
    kr_open_criteria = plan["kr_open_criteria"]
    if kr_entry is not None and kr_open_criteria:
        c_ops, resolved_criteria = _prepare_kr_criteria_ops(
            root, kr_entry, kr_open_criteria,
            status=status, res_date=res_date, reason=clean_reason, checked_source=checked_source,
            actor=actor, owner_confirmed=owner_confirmed, stamp=op_stamp,
        )
        tx_ops.extend(c_ops)
        changes.extend(_tx_change_metadata(root, op, record_kind="key_result", record_id=kr_entry[2]["id"]) for op in c_ops)

    updated_paths = list(dict.fromkeys(op[0].relative_to(root).as_posix() for op in tx_ops))
    result = {
        "action": "close_with_cascade",
        "dryRun": False,
        "resolution": status,
        "date": res_date,
        "reason": clean_reason,
        "source": checked_source,
        "target": plan["target_summary"],
        "projectsUpdated": updated_projects,
        "projectsSkipped": [p for p in plan["project_previews"] if not p["willClose"]],
        "tasksUpdated": updated_tasks,
        "tasksAlreadyClosed": plan["already_closed_tasks"],
        "criteriaResolved": resolved_criteria,
        "warnings": plan["warnings"],
        "updatedPaths": updated_paths,
    }
    return {
        "dryRun": False,
        "preview": preview,
        "cascadeRevision": current_cascade_rev,
        "previewConfirmed": preview_revision is not None,
        "status": status,
        "date": res_date,
        "reason": clean_reason,
        "source": checked_source,
        "stamp": op_stamp,
        "target": plan["target_summary"],
        "txOps": tx_ops,
        "changes": changes,
        "guards": plan["guards"],
        "result": result,
    }


def plan_close_with_cascade(
    root: Path,
    *,
    target_kind: str,
    target_id: str,
    resolution: str = "measured",
    date: str | None = None,
    reason: str | None = None,
    source: dict[str, Any] | None = None,
    actor: str = "manual",
    owner_confirmed: bool = True,
    revision: str | None = None,
    include_project: bool = True,
    include_tasks: bool = True,
    include_criteria: bool = True,
    force_project: bool = False,
    task_ids: list[str] | None = None,
    dry_run: bool = False,
    preview_revision: str | None = None,
    stamp: str | None = None,
) -> dict[str, Any]:
    """Non-mutating cascade close planner returning preview, cascadeRevision, txOps, changes, and guards."""
    _validate_cascade_args(
        target_kind, include_project=include_project, include_tasks=include_tasks,
        include_criteria=include_criteria, force_project=force_project, dry_run=dry_run,
        revision=revision, task_ids=task_ids,
    )
    vault_root = Path(root).expanduser().resolve()
    with storage.vault_lock(vault_root, write=False):
        return _plan_cascade_under_lock(
            vault_root, target_kind=target_kind, target_id=target_id, resolution=resolution,
            date=date, reason=reason, source=source, actor=actor, owner_confirmed=owner_confirmed,
            revision=revision, include_project=include_project, include_tasks=include_tasks,
            include_criteria=include_criteria, force_project=force_project, task_ids=task_ids,
            dry_run=dry_run, preview_revision=preview_revision, stamp=stamp,
        )


def close_with_cascade(
    root: Path,
    *,
    target_kind: str,
    target_id: str,
    resolution: str = "measured",
    date: str | None = None,
    reason: str | None = None,
    source: dict[str, Any] | None = None,
    actor: str = "manual",
    owner_confirmed: bool = True,
    revision: str | None = None,
    include_project: bool = True,
    include_tasks: bool = True,
    include_criteria: bool = True,
    force_project: bool = False,
    task_ids: list[str] | None = None,
    dry_run: bool = False,
    preview_revision: str | None = None,
) -> dict[str, Any]:
    """Close a project, key result, or task with synchronized Gantt ↔ Project cascade."""
    _validate_cascade_args(
        target_kind, include_project=include_project, include_tasks=include_tasks,
        include_criteria=include_criteria, force_project=force_project, dry_run=dry_run,
        revision=revision, task_ids=task_ids,
    )
    vault_root = Path(root).expanduser().resolve()
    lock = storage.vault_lock(vault_root, write=False) if dry_run else storage.write_lock(vault_root)
    with lock:
        planned = _plan_cascade_under_lock(
            vault_root, target_kind=target_kind, target_id=target_id, resolution=resolution,
            date=date, reason=reason, source=source, actor=actor, owner_confirmed=owner_confirmed,
            revision=revision, include_project=include_project, include_tasks=include_tasks,
            include_criteria=include_criteria, force_project=force_project, task_ids=task_ids,
            dry_run=dry_run, preview_revision=preview_revision,
        )
        if dry_run:
            return dict(planned["preview"])
        if planned["txOps"]:
            storage.publish_transaction(vault_root, planned["txOps"])
        return dict(planned["result"])
