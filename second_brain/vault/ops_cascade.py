"""Journaled 7-step close_with_cascade orchestration over projects.api.plan_close_with_cascade."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence

from ..core import op_log, primitives
from ..projects import api as projects_api
from . import ops_common


def _request_fingerprint(
    *,
    target_kind: str,
    target_id: str,
    resolution: str,
    date: str | None,
    reason: str | None,
    source: Mapping[str, Any] | None,
    actor: str,
    owner_confirmed: bool,
    revision: str | None,
    include_project: bool,
    include_tasks: bool,
    include_criteria: bool,
    force_project: bool,
    task_ids: Sequence[str] | None,
    preview_revision: str | None,
) -> str:
    payload = {
        "command": "close_with_cascade",
        "targetKind": target_kind,
        "targetId": target_id,
        "resolution": resolution,
        "date": date,
        "reason": reason,
        "source": dict(source) if source is not None else None,
        "actor": actor,
        "ownerConfirmed": owner_confirmed,
        "revision": revision,
        "includeProject": include_project,
        "includeTasks": include_tasks,
        "includeCriteria": include_criteria,
        "forceProject": force_project,
        "taskIds": list(task_ids) if task_ids is not None else None,
        "previewRevision": preview_revision,
    }
    return primitives.sha256_json(payload)


def _build_entries_and_guards(
    planned: Mapping[str, Any],
    *,
    target_kind: str,
    target_id: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    entries: list[dict[str, Any]] = [
        {
            "rel_path": ch["relPath"],
            "record_kind": ch["recordKind"],
            "record_id": ch["recordId"],
            "action": ch["action"],
            "before_bytes": ch["beforeBytes"],
            "after_bytes": ch["afterBytes"],
            "paired_path": ch["pairedPath"],
        }
        for ch in planned["changes"]
    ]
    guards: list[dict[str, Any]] = ops_common.build_file_guards(entries)

    raw_guards = planned["guards"]
    for plan_info in raw_guards.get("plans", ()):
        guards.append({
            "guard_type": "plan_state",
            "target_kind": "plan",
            "target_id": plan_info["id"],
            "rel_path": plan_info["path"],
            "expected": plan_info,
        })
    parent_info = raw_guards.get("parent", {})
    if parent_info.get("parentTasks") or parent_info.get("parentProject") or parent_info.get("parentObjective"):
        guards.append({
            "guard_type": "parent_state",
            "target_kind": target_kind,
            "target_id": target_id,
            "rel_path": None,
            "expected": parent_info,
        })
    for obj in raw_guards.get("objectives", ()):
        guards.append({
            "guard_type": "objective_state",
            "target_kind": "objective",
            "target_id": obj["id"],
            "rel_path": obj["path"],
            "expected": obj,
        })
    seen_kr_ids: set[str] = set()
    kr_guard = raw_guards.get("keyResult")
    if kr_guard is not None:
        seen_kr_ids.add(str(kr_guard["id"]))
        guards.append({
            "guard_type": "kr_metrics",
            "target_kind": "key_result",
            "target_id": kr_guard["id"],
            "rel_path": kr_guard["path"],
            "expected": kr_guard,
        })
    for linked_kr in raw_guards.get("linkedKeyResults") or ():
        lkr_id = str(linked_kr["id"])
        if lkr_id in seen_kr_ids:
            continue
        seen_kr_ids.add(lkr_id)
        guards.append({
            "guard_type": "kr_metrics",
            "target_kind": "key_result",
            "target_id": lkr_id,
            "rel_path": linked_kr["path"],
            "expected": linked_kr,
        })
    if raw_guards.get("remainingOpenTasks"):
        guards.append({
            "guard_type": "remaining_open_tasks",
            "target_kind": target_kind,
            "target_id": target_id,
            "rel_path": None,
            "expected": raw_guards["remainingOpenTasks"],
        })
    guards.append({
        "guard_type": "cascade_inputs",
        "target_kind": target_kind,
        "target_id": target_id,
        "rel_path": None,
        "expected": raw_guards["inputs"],
    })
    for src in raw_guards.get("sources", ()):
        guards.append({
            "guard_type": "source_revision",
            "target_kind": "source",
            "target_id": None,
            "rel_path": src["path"],
            "expected": src,
        })
    return entries, guards


def close_with_cascade(
    root: Path | str,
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
    request_id: str | None = None,
    interface: str = "python",
    state_home: Path | str | None = None,
) -> dict[str, Any]:
    """Close a project, key result, or task with journaled 7-step commit protocol and op_log guards."""
    if interface not in op_log.OP_INTERFACES:
        raise ValueError(f"Некорректный интерфейс вызова: {interface}")
    req_id = ops_common.validate_request_id(request_id)
    if preview_revision is not None and (not isinstance(preview_revision, str) or not preview_revision.strip()):
        raise ValueError("Некорректный токен preview_revision.")
    vault_root = Path(root).expanduser().resolve()

    if dry_run:
        planned = projects_api.plan_close_with_cascade(
            vault_root, target_kind=target_kind, target_id=target_id, resolution=resolution,
            date=date, reason=reason, source=source, actor=actor, owner_confirmed=owner_confirmed,
            revision=revision, include_project=include_project, include_tasks=include_tasks,
            include_criteria=include_criteria, force_project=force_project, task_ids=task_ids,
            dry_run=True, preview_revision=preview_revision,
        )
        return dict(planned["preview"])

    fp = _request_fingerprint(
        target_kind=target_kind, target_id=target_id, resolution=resolution, date=date,
        reason=reason, source=source, actor=actor, owner_confirmed=owner_confirmed,
        revision=revision, include_project=include_project, include_tasks=include_tasks,
        include_criteria=include_criteria, force_project=force_project, task_ids=task_ids,
        preview_revision=preview_revision,
    )

    def _prepare_commit() -> dict[str, Any]:
        planned = projects_api.plan_close_with_cascade(
            vault_root, target_kind=target_kind, target_id=target_id, resolution=resolution,
            date=date, reason=reason, source=source, actor=actor, owner_confirmed=owner_confirmed,
            revision=revision, include_project=include_project, include_tasks=include_tasks,
            include_criteria=include_criteria, force_project=force_project, task_ids=task_ids,
            dry_run=False, preview_revision=preview_revision,
        )
        tx_ops = planned["txOps"]
        if not tx_ops:
            return {"tx_ops": (), "result": planned["result"]}
        entries, guards = _build_entries_and_guards(planned, target_kind=target_kind, target_id=target_id)
        summary: dict[str, Any] = {
            "action": "close_with_cascade",
            "resolution": planned["status"],
            "targetKind": target_kind,
            "targetTitle": planned["target"].get("title"),
            "updatedPaths": planned["result"]["updatedPaths"],
            "previewConfirmed": planned["previewConfirmed"],
        }
        if planned.get("source") is not None:
            summary["source"] = planned["source"]
        return {
            "command": "close_with_cascade",
            "tx_ops": tx_ops,
            "entries": entries,
            "guards": guards,
            "target_kind": target_kind,
            "target_id": target_id,
            "summary": summary,
            "result": planned["result"],
            "preview_confirmed": planned["previewConfirmed"],
        }

    return ops_common.run_journaled_op(
        vault_root,
        check_scopes=("close_with_cascade",),
        request_id=req_id,
        request_fingerprint=fp,
        candidate_target_ids=(target_id,),
        interface=interface,
        actor=actor,
        owner_confirmed=owner_confirmed,
        prepare_commit=_prepare_commit,
        state_home=state_home,
    )
