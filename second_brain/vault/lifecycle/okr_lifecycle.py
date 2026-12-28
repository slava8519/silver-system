"""Safe delete and archive lifecycle for plan, objective, and key_result cards."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Collection, Iterable, Mapping, Sequence
from uuid import NAMESPACE_URL, uuid5

from ...core import plan_transaction, state_store, storage
from ...core.types import CYCLE_SEAL, Record
from ...okr import api as okr_api
from ...personalization import api as personalization_api
from ...planning import api as planning
from ...project_records import api as project_records
from ..context_targets import resolve_target_chain
from .common import (
    archive_target,
    iter_md_files,
    locate_card_in_vault,
    locate_managed_card,
    rewrite_links_in_text,
    split_frontmatter,
    validate_bool,
    validate_revision,
    validate_single_line,
    vault_root,
)
from .references import find_references

OKR_LIFECYCLE_KINDS = ("key_result", "objective", "plan")
_CardEntry = tuple[Path, bytes, Record, bytes]
_PLAN_HISTORY_DOMAINS = (
    "members", "parents", "metricBindings", "outcomeHistory", "resultTransfers", "membershipHistory",
    "scopeHistory", "includedProjects", "projectChanges", "baselineComposition", "planOrder", "ganttHistory", "ganttEntries",
)


def _payload_hash(payload: object) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _has_frozen_reference(value: object, identifier: str) -> bool:
    pending: list[object] = [value]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            if ((node.get("id") == identifier and ("path" in node or "title" in node))
                    or any(node.get(k) == identifier for k in ("taskId", "resultId", "objectiveId", "parentId"))
                    or node.get("ownerKey") in ("objective/" + identifier, "result/" + identifier)):
                return True
            pending.extend(v for v in node.values() if isinstance(v, (dict, list)))
        elif isinstance(node, list):
            pending.extend(node)
    return False


def _read_state_doc(root: Path, kind: str, entity_id: str) -> tuple[Path, bytes | None, dict[str, Any]]:
    path, raw = state_store.state_path(root, kind, entity_id), state_store.read_bytes(root, kind, entity_id)
    if raw is None:
        return path, None, {}
    return path, raw, dict(state_store.parse_state(root, path, raw, expected_kind=kind, expected_id=entity_id))


def _load_owning_plan(root: Path, plan_id: str | None) -> tuple[_CardEntry | None, dict[str, Any], str]:
    if not plan_id:
        return None, {}, "standalone"
    entry = locate_managed_card(root, plan_id)
    if entry[2]["type"] != "plan":
        raise ValueError(f"Ожидалась карточка типа plan, получено {entry[2]['type']}.")
    _, _, pstate = _read_state_doc(root, "plan", entry[2]["id"])
    closed = CYCLE_SEAL in entry[2].get("field_lines", {}) or planning.closed_metadata(entry[2], root=root) is not None or "closedSnapshot" in pstate
    return entry, pstate, "closed" if closed else ("draft" if entry[2].get("status") == "draft" else "active")


def _kr_has_measurement_history(root: Path, kr_rec: Mapping[str, Any], kr_state: Mapping[str, Any]) -> bool:
    if kr_state.get("measurements"):
        return True
    criteria, events = okr_api.read_events(kr_rec, root=root)
    return any(c.get("history") or c.get("baselineHistory") or c.get("resolutionHistory") for c in criteria.values()) or any(
        isinstance(ev, Mapping) and ev.get("event") in ("measure", "baseline", "resolve") for ev in events
    )


def _check_all_plan_states(root: Path, kind: str, entity_id: str, *, owning_plan_id: str | None, owning_status: str) -> None:
    prefix = "result/" if kind == "key_result" else "objective/"
    id_field = "resultId" if kind == "key_result" else "objectiveId"
    for _, spath in state_store.iter_state_files(root, "plan"):
        ps = dict(state_store.parse_state(root, spath, spath.read_bytes(), expected_kind="plan"))
        active_only = str(ps["id"]) == owning_plan_id and owning_status == "active"
        raw_out, raw_tr, raw_rep = ps.get("outcomeHistory"), ps.get("resultTransfers"), ps.get("ganttReports")
        reports: Mapping[str, Any] = raw_rep if isinstance(raw_rep, Mapping) else {}
        blocked = (
            (active_only and isinstance(raw_out, Mapping) and bool(raw_out.get(prefix + entity_id)))
            or (isinstance(raw_tr, list) and any(
                isinstance(e, Mapping) and (e.get("resultId") == entity_id if kind == "key_result"
                                            else (e.get("objectiveId") == entity_id or e.get("targetObjectiveId") == entity_id))
                for e in raw_tr
            ))
            or (kind == "key_result" and any(isinstance(e, Mapping) and e.get("resultId") == entity_id for e in (reports.get("changes") or ())))
            or any(isinstance(e, Mapping) and (e.get(id_field) == entity_id or e.get("ownerKey") == prefix + entity_id)
                   for e in (reports.get("fragments") or ()))
            or _has_frozen_reference(reports.get("snapshots"), entity_id)
            or _has_frozen_reference(ps.get("closedSnapshot"), entity_id)
        )
        if blocked:
            if kind == "key_result":
                raise storage.ConflictError(
                    "Невозможно удалить КР с историей сроков, переносов, отчётов или снимков цикла. "
                    "Используйте plan-scope --exclude или okr-criterion-resolve --resolution cancelled."
                )
            raise storage.ConflictError("Невозможно удалить цель с историей сроков, переносов, отчётов или снимков цикла.")


def _iter_cards(root: Path, folder: str, kind: str, *, optional: Sequence[str] = (),
                predicate: Any = None, objective_ids: Collection[str] = ()) -> list[_CardEntry]:
    entries: list[_CardEntry] = []
    for path in iter_md_files(root, (folder,)):
        data = path.read_bytes()
        try:
            rec, hdr = okr_api.parse_key_result(path, data, objective_ids=objective_ids) if kind == "key_result" else storage.parse_record(
                path, data, kinds=(kind,), optional_scalars=optional
            )
        except storage.UnmanagedMarkdown:
            continue
        if predicate is None or predicate(rec):
            state_store.apply_revision(root, rec)
            entries.append((path, data, rec, hdr))
    return entries


def _external_references(
    root: Path, target_ids: Collection[str], ignored_paths: Collection[str], *, plan_rel: str | None = None,
) -> list[dict[str, Any]]:
    ignored, refs, seen = set(ignored_paths), [], set()
    for tid in target_ids:
        for ref in find_references(root, tid):
            rpath, reason = str(ref.get("path") or ""), str(ref.get("reason") or "")
            if rpath in ignored or (plan_rel and rpath == plan_rel and "link" not in reason and "yaml" not in reason):
                continue
            if "report evidence" in reason or "closed plan snapshot" in reason:
                raise storage.ConflictError(f"Запись {tid} защищена сохранённым отчётом или закрытым снимком ({rpath}).")
            if "state resultTransfers" in reason or "state ganttReports" in reason:
                raise storage.ConflictError(f"Запись {tid} участвует в истории отчётов или переносов ({rpath}).")
            if (rpath, reason) not in seen:
                seen.add((rpath, reason))
                refs.append(ref)
    return refs


def _retained_plan_tasks(
    root: Path, plan_entry: _CardEntry | None, *, exclude_obj_ids: Collection[str] = (), exclude_kr_ids: Collection[str] = (),
) -> set[str]:
    if plan_entry is None:
        return set()
    plan_rec = plan_entry[2]
    retained = set(planning.membership(plan_rec["body"], root=root, record=plan_rec, card_path=plan_entry[0])[0])
    objs = {o[2]["id"] for o in _iter_cards(root, "Plans/OKR", "objective", optional=("plan_id",),
                                            predicate=lambda r: r.get("plan_id") == plan_rec["id"])
            if o[2]["id"] not in exclude_obj_ids}
    if not objs:
        return retained
    for kr_path, _, kr_rec, _ in _iter_cards(root, "Plans/OKR", "key_result", objective_ids=objs,
                                             predicate=lambda r: r.get("objective_id") in objs):
        if kr_rec["id"] not in exclude_kr_ids:
            retained.update(planning.membership(kr_rec["body"], root=root, record=kr_rec, card_path=kr_path)[0])
    return retained


def _stage_card_removal(
    root: Path, entry: _CardEntry, *, mode: str, tx_ops: list[tuple[Any, ...]],
    meta_by_path: dict[Path, tuple[str, str]], rebased: Sequence[tuple[str, Path, Path]] = (),
) -> tuple[str, str | None]:
    path, raw_bytes, record, _ = entry
    kind, entity_id = record["type"], record["id"]
    old_rel = path.relative_to(root).as_posix()
    spath, sbytes, _ = _read_state_doc(root, kind, entity_id)
    meta_by_path[path] = (kind, entity_id)
    dst_rel: str | None = None
    if mode == "archive":
        dst_path = archive_target(root, old_rel)
        dst_rel = dst_path.relative_to(root).as_posix()
        updated, _ = rewrite_links_in_text(
            raw_bytes, root, path.parent, dst_path.parent,
            old_target_rel=old_rel, old_target_path=path, new_target_path=dst_path, rewrite_all_relative=True,
        )
        for t_rel, t_old, t_new in rebased:
            updated, _ = rewrite_links_in_text(updated, root, dst_path.parent, dst_path.parent,
                                                 old_target_rel=t_rel, old_target_path=t_old, new_target_path=t_new)
        tx_ops.append((dst_path, None, updated))
        meta_by_path[dst_path] = (kind, entity_id)
        if sbytes is not None:
            arc_state = state_store.archive_destination(root, kind, entity_id)
            tx_ops.append((arc_state, None, sbytes))
            meta_by_path[arc_state] = (kind, entity_id)
    tx_ops.append((path, raw_bytes, None))
    if sbytes is not None:
        tx_ops.append((spath, sbytes, None, path))
        meta_by_path[spath] = (kind, entity_id)
    return old_rel, dst_rel


def _stage_plan_state_cleanup(
    root: Path, plan_entry: _CardEntry | None, plan_state: Mapping[str, Any], *, plan_status: str,
    removed_krs: Collection[str], removed_objs: Collection[str],
    reassign: tuple[str, str, list[str]] | None = None, leaving_tasks: Collection[str] = (),
    tx_ops: list[tuple[Any, ...]], meta_by_path: dict[Path, tuple[str, str]],
) -> None:
    if plan_entry is None:
        return
    plan_rec, kr_set, obj_set = plan_entry[2], set(removed_krs), set(removed_objs)
    updates: dict[str, Any] = {}
    if isinstance(plan_state.get("metricBindings"), list) and kr_set:
        flt = [b for b in plan_state["metricBindings"] if not (isinstance(b, Mapping) and b.get("resultId") in kr_set)]
        if flt != plan_state["metricBindings"]:
            updates["metricBindings"] = flt
    if isinstance(plan_state.get("planOrder"), Mapping):
        order, changed = dict(plan_state["planOrder"]), False
        if obj_set and isinstance(order.get("objectiveOrder"), list):
            new_o = [oid for oid in order["objectiveOrder"] if oid not in obj_set]
            if new_o != order["objectiveOrder"]:
                order["objectiveOrder"], changed = new_o, True
        if isinstance(order.get("resultOrder"), Mapping):
            ro = {k: list(v) for k, v in order["resultOrder"].items() if isinstance(v, list)}
            if reassign is not None:
                src_oid, dst_oid, fb = reassign
                moved = ro.pop(src_oid, None)
                merged = list(dict.fromkeys([*ro.get(dst_oid, []), *(fb if moved is None else moved)]))
                if merged != ro.get(dst_oid, []) or src_oid in order["resultOrder"]:
                    ro[dst_oid], changed = merged, True
            for oid in obj_set:
                changed = (ro.pop(oid, None) is not None) or changed
            for oid, ids in list(ro.items()):
                cleaned = [k for k in ids if k not in kr_set]
                if cleaned != ids:
                    ro[oid], changed = cleaned, True
            if changed:
                order["resultOrder"] = ro
        if changed:
            updates["planOrder"] = order
    if isinstance(plan_state.get("scopeHistory"), list):
        fs = [e for e in plan_state["scopeHistory"]
              if not (isinstance(e, Mapping) and ((e.get("kind") == "key_result" and e.get("id") in kr_set)
                                                  or (e.get("kind") == "objective" and e.get("id") in obj_set)))]
        if fs != plan_state["scopeHistory"]:
            updates["scopeHistory"] = fs
    if plan_status == "draft" and isinstance(plan_state.get("outcomeHistory"), Mapping):
        outcomes = dict(plan_state["outcomeHistory"])
        if any(outcomes.pop(k, None) is not None for k in (*(f"result/{i}" for i in kr_set), *(f"objective/{o}" for o in obj_set))):
            updates["outcomeHistory"] = outcomes
    if leaving_tasks:
        leaving = set(leaving_tasks)
        parents = planning.parent_links(plan_rec["body"], root=root, plan_id=plan_rec["id"])
        if any(c in leaving or p in leaving for c, p in parents.items()):
            updates["parents"] = {c: p for c, p in parents.items() if c not in leaving and p not in leaving}
    if updates:
        ps_path, ps_before, ps_after = state_store.prepare_domains(root, "plan", plan_rec["id"], updates)
        if ps_before != ps_after:
            tx_ops.append((ps_path, ps_before, ps_after))
            meta_by_path[ps_path] = ("plan", plan_rec["id"])


def _stage_reassigned_kr(
    root: Path, kr_entry: _CardEntry, old_obj: _CardEntry, target_obj: _CardEntry,
    *, tx_ops: list[tuple[Any, ...]], meta_by_path: dict[Path, tuple[str, str]],
) -> None:
    kr_path, kr_bytes, kr_rec, kr_header = kr_entry
    old_obj_path, _, old_rec, _ = old_obj
    tgt_path, _, tgt_rec, _ = target_obj
    kr_id, old_id, tgt_id, tgt_dir = kr_rec["id"], old_rec["id"], tgt_rec["id"], str(tgt_rec["direction"])
    dir_changed = tgt_dir != kr_rec.get("direction")
    new_hdr = storage.patch_header(kr_header, kr_rec, {"objective_id": tgt_id, "objective": tgt_rec["title"],
                                                       **({"direction": tgt_dir} if dir_changed else {})})
    _, body_bytes = split_frontmatter(kr_bytes)
    nl = storage.header_newline(new_hdr)
    if body_bytes and not new_hdr.endswith((b"\r", b"\n")):
        new_hdr += nl.encode("ascii")
    updated, obj_ok = rewrite_links_in_text(new_hdr + body_bytes, root, kr_path.parent, kr_path.parent,
                                            old_target_rel=old_obj_path.relative_to(root).as_posix(),
                                            old_target_path=old_obj_path, new_target_path=tgt_path, replacement_label=tgt_rec["title"])
    if not obj_ok:
        updated += f"{nl}Цель плана — {storage.markdown_link(tgt_rec['title'], tgt_path, kr_path.parent)}{nl}".encode("utf-8")
    if dir_changed and kr_rec.get("direction"):
        old_dirs = locate_card_in_vault(root, str(kr_rec["direction"]), folders=("Directions",))
        new_dir_path = storage.find_record(root, tgt_dir)
        if old_dirs:
            updated, _ = rewrite_links_in_text(updated, root, kr_path.parent, kr_path.parent,
                                                 old_target_rel=old_dirs[0][0].relative_to(root).as_posix(), old_target_path=old_dirs[0][0],
                                                 new_target_path=new_dir_path, replacement_label=storage.read_record(new_dir_path)["title"])
    okr_api.parse_key_result(kr_path, updated)
    tx_ops.append((kr_path, kr_bytes, updated))
    meta_by_path[kr_path] = ("key_result", kr_id)
    kr_spath, kr_sbytes, kr_state = _read_state_doc(root, "key_result", kr_id)
    if kr_sbytes is not None and isinstance(kr_state.get("weights"), Mapping):
        weights = dict(kr_state["weights"])
        obj_w = dict(weights.get("objective") or {}) if isinstance(weights.get("objective"), Mapping) else {}
        if old_id in obj_w:
            obj_w.setdefault(tgt_id, obj_w.pop(old_id))
            weights["objective"] = obj_w
            _, s_before, s_after = state_store.prepare_domains(root, "key_result", kr_id, {"weights": weights})
            if s_before != s_after:
                tx_ops.append((kr_spath, s_before, s_after, kr_path))
                meta_by_path[kr_spath] = ("key_result", kr_id)


def _assemble_plan_payload(
    root: Path, rec: Mapping[str, Any], *, kind: str, plan_id: str | None, plan_status: str, old_rel: str, dst_rel: str | None,
    task_ids: Iterable[str], project_ids: Iterable[str], leaving_ids: Collection[str], ignored_paths: Collection[str],
    removed_ids: list[str], affected_objs: list[dict[str, Any]], affected_krs: list[dict[str, Any]],
    tx_ops: list[tuple[Any, ...]], meta_by_path: dict[Path, tuple[str, str]], token_basis: list[Any], guard_type: str, plan_rel: str | None = None,
) -> dict[str, Any]:
    otasks, oprojs = list(dict.fromkeys(task_ids)), list(dict.fromkeys(project_ids))
    th = {r["id"]: r for r in storage.record_headers(root, ("task",), set(otasks), skip_invalid=True)} if otasks else {}
    ph = {r["id"]: r for r in storage.record_headers(root, ("project",), set(oprojs), skip_invalid=True)} if oprojs else {}
    ptasks = [{"id": t, "title": th[t]["title"] if t in th else None, "path": th[t].get("path") if t in th else None, "leavesPlan": t in leaving_ids} for t in otasks]
    pprojs = [{"id": p, "title": ph[p]["title"] if p in ph else None, "path": ph[p].get("path") if p in ph else None} for p in oprojs]
    return {
        "kind": kind, "id": rec["id"], "title": rec["title"], "planId": plan_id, "planStatus": plan_status,
        "oldRel": old_rel, "dstRel": dst_rel, "preservedTasks": ptasks, "preservedProjects": pprojs,
        "tasksLeavingPlan": [t for t in ptasks if t["leavesPlan"]],
        "externalRefs": _external_references(root, removed_ids, ignored_paths, plan_rel=plan_rel),
        "affectedObjectives": affected_objs, "affectedResults": affected_krs, "removedIds": removed_ids,
        "tx_ops": tx_ops, "meta_by_path": meta_by_path, "tokenBasis": token_basis,
        "guards": [{"guard_type": guard_type, "target_kind": kind, "target_id": rec["id"],
                    "rel_path": old_rel, "expected": {"id": rec["id"], "revision": rec["revision"]}}],
    }


def _plan_key_result_removal(root: Path, kr_entry: _CardEntry, *, mode: str, reassign_to: str | None) -> dict[str, Any]:
    if reassign_to is not None:
        raise ValueError("Параметр reassign_to применим только к цели.")
    kr_path, _, kr_rec, _ = kr_entry
    kr_id, obj_id = kr_rec["id"], kr_rec.get("objective_id")
    _, _, kr_state = _read_state_doc(root, "key_result", kr_id)
    plan_entry: _CardEntry | None = None
    plan_state: dict[str, Any]
    plan_state, plan_status = {}, "standalone"
    if obj_id:
        obj_matches = locate_card_in_vault(root, str(obj_id), folders=("Plans",))
        plan_entry, plan_state, plan_status = _load_owning_plan(
            root, str(obj_matches[0][2]["plan_id"]) if (obj_matches and obj_matches[0][2].get("plan_id")) else None
        )
        if plan_status == "closed":
            raise storage.ConflictError("План закрыт. Удаление и архивирование КР запрещено.")
        if plan_status == "active" and _kr_has_measurement_history(root, kr_rec, kr_state):
            raise storage.ConflictError(
                "Невозможно удалить активный КР с измерениями или историей критериев. "
                "Используйте plan-scope --exclude или okr-criterion-resolve --resolution cancelled."
            )
    plan_id = plan_entry[2]["id"] if plan_entry else None
    _check_all_plan_states(root, "key_result", kr_id, owning_plan_id=plan_id, owning_status=plan_status)
    kr_tasks, _ = planning.membership(kr_rec["body"], root=root, record=kr_rec, card_path=kr_path)
    kr_projects = list(okr_api.context_project_rows(root, kr_rec, card_path=kr_path)[0].keys())
    leaving = [t for t in kr_tasks if plan_entry is not None and t not in _retained_plan_tasks(root, plan_entry, exclude_kr_ids={kr_id})]
    tx_ops: list[tuple[Any, ...]] = []
    meta: dict[Path, tuple[str, str]] = {}
    old_rel, dst_rel = _stage_card_removal(root, kr_entry, mode=mode, tx_ops=tx_ops, meta_by_path=meta)
    _stage_plan_state_cleanup(root, plan_entry, plan_state, plan_status=plan_status, removed_krs=[kr_id],
                              removed_objs=(), leaving_tasks=leaving, tx_ops=tx_ops, meta_by_path=meta)
    return _assemble_plan_payload(
        root, kr_rec, kind="key_result", plan_id=plan_id, plan_status=plan_status, old_rel=old_rel, dst_rel=dst_rel,
        task_ids=kr_tasks, project_ids=kr_projects, leaving_ids=leaving, ignored_paths=[old_rel], removed_ids=[kr_id],
        affected_objs=[], affected_krs=[{"id": kr_id, "title": kr_rec["title"], "path": old_rel, "action": mode}],
        tx_ops=tx_ops, meta_by_path=meta, token_basis=[plan_entry[2]["revision"] if plan_entry else None, kr_rec["revision"], leaving],
        guard_type="kr_metrics", plan_rel=plan_entry[0].relative_to(root).as_posix() if plan_entry else None,
    )


def _collect_kr_removal_impact(
    root: Path, kr_entry: _CardEntry, *, plan_id: str | None, plan_status: str, conflict_msg: str,
) -> tuple[str, list[str], list[str]]:
    kr_rec = kr_entry[2]
    kr_id = kr_rec["id"]
    if _kr_has_measurement_history(root, kr_rec, _read_state_doc(root, "key_result", kr_id)[2]):
        raise storage.ConflictError(conflict_msg.format(title=kr_rec["title"]))
    _check_all_plan_states(root, "key_result", kr_id, owning_plan_id=plan_id, owning_status=plan_status)
    tasks = list(planning.membership(kr_rec["body"], root=root, record=kr_rec, card_path=kr_entry[0])[0])
    projs = [str(k) for k in okr_api.context_project_rows(root, kr_rec, card_path=kr_entry[0])[0].keys()]
    return kr_id, tasks, projs


def _plan_objective_removal(
    root: Path, obj_entry: _CardEntry, *, mode: str, cascade_results: bool, reassign_to: str | None,
) -> dict[str, Any]:
    obj_path, _, obj_rec, _ = obj_entry
    obj_id, plan_id = obj_rec["id"], obj_rec.get("plan_id")
    plan_entry, plan_state, plan_status = _load_owning_plan(root, str(plan_id) if plan_id else None)
    if plan_status == "closed":
        raise storage.ConflictError("План закрыт. Удаление и архивирование цели запрещено.")
    _check_all_plan_states(root, "objective", obj_id, owning_plan_id=plan_entry[2]["id"] if plan_entry else None, owning_status=plan_status)
    child_krs = _iter_cards(root, "Plans/OKR", "key_result", objective_ids={obj_id}, predicate=lambda r: r.get("objective_id") == obj_id)
    if child_krs:
        if plan_status != "draft":
            raise storage.ConflictError("Непустую цель можно удалить только в черновом плане (draft).")
        if cascade_results and reassign_to is not None:
            raise ValueError("Выберите один режим для дочерних КР: cascade_results или reassign_to.")
        if not cascade_results and reassign_to is None:
            raise storage.ConflictError("У цели есть ключевые результаты. Укажите cascade_results=True или reassign_to=<ID целевой цели>.")
    target_obj: _CardEntry | None = None
    if reassign_to is not None:
        if reassign_to == obj_id:
            raise ValueError("Целевая цель должна отличаться от удаляемой.")
        target_obj = locate_managed_card(root, reassign_to)
        if target_obj[2]["type"] != "objective" or target_obj[2].get("plan_id") != plan_id:
            raise ValueError("Целевая цель должна принадлежать тому же плану.")

    tx_ops: list[tuple[Any, ...]] = []
    meta: dict[Path, tuple[str, str]] = {}
    removed_ids, cascaded_krs, all_tasks, all_projects, affected_krs = [obj_id], [], [], [], []
    old_rel = obj_path.relative_to(root).as_posix()
    ignored = [old_rel]
    obj_dst_path = archive_target(root, old_rel) if mode == "archive" else None
    _, obj_dst_rel = _stage_card_removal(root, obj_entry, mode=mode, tx_ops=tx_ops, meta_by_path=meta)
    rebased = [(old_rel, obj_path, obj_dst_path)] if (mode == "archive" and obj_dst_path) else []

    for kr_entry in child_krs:
        kr_rec, kr_id = kr_entry[2], kr_entry[2]["id"]
        ignored.append(kr_entry[0].relative_to(root).as_posix())
        if cascade_results:
            _, t_ids, p_ids = _collect_kr_removal_impact(
                root, kr_entry, plan_id=plan_id, plan_status=plan_status,
                conflict_msg="Ключевой результат «{title}» содержит измерения и не может быть каскадно удалён.",
            )
            all_tasks.extend(t_ids)
            all_projects.extend(p_ids)
            removed_ids.append(kr_id)
            cascaded_krs.append(kr_id)
            k_old, k_dst = _stage_card_removal(root, kr_entry, mode=mode, tx_ops=tx_ops, meta_by_path=meta, rebased=rebased)
            affected_krs.append({"id": kr_id, "title": kr_rec["title"], "path": k_old, "action": mode, **({"to": k_dst} if k_dst else {})})
        elif target_obj is not None:
            _stage_reassigned_kr(root, kr_entry, obj_entry, target_obj, tx_ops=tx_ops, meta_by_path=meta)
            affected_krs.append({"id": kr_id, "title": kr_rec["title"], "path": kr_entry[0].relative_to(root).as_posix(),
                                 "action": "reassigned", "objectiveId": target_obj[2]["id"]})

    retained = _retained_plan_tasks(root, plan_entry, exclude_obj_ids={obj_id}) if cascaded_krs else set()
    leaving = [t for t in dict.fromkeys(all_tasks) if plan_entry is not None and t not in retained] if cascaded_krs else []
    reassign_spec = (obj_id, target_obj[2]["id"], [k[2]["id"] for k in child_krs]) if (child_krs and target_obj) else None
    _stage_plan_state_cleanup(root, plan_entry, plan_state, plan_status=plan_status, removed_krs=cascaded_krs,
                              removed_objs=[obj_id], reassign=reassign_spec, leaving_tasks=leaving, tx_ops=tx_ops, meta_by_path=meta)
    return _assemble_plan_payload(
        root, obj_rec, kind="objective", plan_id=plan_id, plan_status=plan_status, old_rel=old_rel, dst_rel=obj_dst_rel,
        task_ids=all_tasks, project_ids=all_projects, leaving_ids=leaving, ignored_paths=ignored, removed_ids=removed_ids,
        affected_objs=[{"id": obj_id, "title": obj_rec["title"], "path": old_rel, "action": mode}],
        affected_krs=affected_krs, tx_ops=tx_ops, meta_by_path=meta,
        token_basis=[plan_entry[2]["revision"] if plan_entry else None, obj_rec["revision"],
                     target_obj[2]["revision"] if target_obj else None, [(k[2]["id"], k[2]["revision"]) for k in child_krs]],
        guard_type="objective_state", plan_rel=plan_entry[0].relative_to(root).as_posix() if plan_entry else None,
    )


def _plan_plan_removal(root: Path, plan_entry: _CardEntry, *, mode: str, reassign_to: str | None) -> dict[str, Any]:
    if reassign_to is not None:
        raise ValueError("Параметр reassign_to применим только к цели.")
    plan_path, _, plan_rec, _ = plan_entry
    plan_id = plan_rec["id"]
    _, plan_state, plan_status = _load_owning_plan(root, plan_id)
    if plan_status == "closed":
        raise storage.ConflictError("Закрытый план защищён от удаления и архивирования.")
    raw_rep = plan_state.get("ganttReports")
    reports: Mapping[str, Any] = raw_rep if isinstance(raw_rep, Mapping) else {}
    if reports.get("snapshots"):
        raise storage.ConflictError("У плана есть сохранённые снимки отчётов. Удаление и архивирование запрещены.")
    objectives = _iter_cards(root, "Plans/OKR", "objective", optional=("plan_id",), predicate=lambda r: r.get("plan_id") == plan_id)
    obj_ids = [o[2]["id"] for o in objectives]
    krs = _iter_cards(root, "Plans/OKR", "key_result", objective_ids=set(obj_ids), predicate=lambda r: r.get("objective_id") in obj_ids) if obj_ids else []
    grp_folder = (Path(planning.GROUP_FOLDER) / str(uuid5(NAMESPACE_URL, "second-brain/plan/" + plan_id))).as_posix()
    groups = _iter_cards(root, grp_folder, "gantt_group", optional=planning.GROUP_FIELDS, predicate=lambda r: r.get("plan_id") == plan_id)
    all_tasks = list(planning.membership(plan_rec["body"], root=root, record=plan_rec, card_path=plan_path)[0])
    all_projects = [str(k) for k in project_records.read_members(plan_rec["body"].splitlines(), root=root, plan=plan_rec, card_path=plan_path)[0].keys()]
    if plan_status != "draft":
        fields = planning.row_fields(plan_rec, all_entries=True, root=root)
        if (objectives or groups or all_tasks or all_projects or any(bool(plan_state.get(d)) for d in _PLAN_HISTORY_DOMAINS)
                or any(bool(reports.get(k)) for k in ("changes", "fragments", "snapshots"))
                or bool(fields["brief"].get("text") or fields["latest"] or fields["historyTotal"])):
            raise storage.ConflictError("Активный план с составом или историей нельзя удалить. Разрешены только черновики (draft) или пустые незакрытые планы.")
    for obj_entry in objectives:
        _check_all_plan_states(root, "objective", obj_entry[2]["id"], owning_plan_id=plan_id, owning_status=plan_status)
    for kr_entry in krs:
        _, t_ids, p_ids = _collect_kr_removal_impact(
            root, kr_entry, plan_id=plan_id, plan_status=plan_status,
            conflict_msg="Ключевой результат «{title}» содержит измерения и блокирует удаление плана.",
        )
        all_tasks.extend(t_ids)
        all_projects.extend(p_ids)

    tx_ops: list[tuple[Any, ...]] = []
    meta: dict[Path, tuple[str, str]] = {}
    old_rel = plan_path.relative_to(root).as_posix()
    dst_plan = archive_target(root, old_rel) if mode == "archive" else None
    _, dst_rel = _stage_card_removal(root, plan_entry, mode=mode, tx_ops=tx_ops, meta_by_path=meta)
    plan_rebase = [(old_rel, plan_path, dst_plan)] if (mode == "archive" and dst_plan) else []
    obj_rebases = list(plan_rebase)
    affected_objs, affected_krs = [], []
    for obj_entry in objectives:
        o_old = obj_entry[0].relative_to(root).as_posix()
        o_dst = archive_target(root, o_old) if mode == "archive" else None
        if mode == "archive" and o_dst:
            obj_rebases.append((o_old, obj_entry[0], o_dst))
        _, o_dst_rel = _stage_card_removal(root, obj_entry, mode=mode, tx_ops=tx_ops, meta_by_path=meta, rebased=plan_rebase)
        affected_objs.append({"id": obj_entry[2]["id"], "title": obj_entry[2]["title"], "path": o_old, "action": mode, **({"to": o_dst_rel} if o_dst_rel else {})})
    for kr_entry in krs:
        k_old, k_dst = _stage_card_removal(root, kr_entry, mode=mode, tx_ops=tx_ops, meta_by_path=meta, rebased=obj_rebases)
        affected_krs.append({"id": kr_entry[2]["id"], "title": kr_entry[2]["title"], "path": k_old, "action": mode, **({"to": k_dst} if k_dst else {})})
    for grp_entry in groups:
        _stage_card_removal(root, grp_entry, mode=mode, tx_ops=tx_ops, meta_by_path=meta, rebased=plan_rebase)
    return _assemble_plan_payload(
        root, plan_rec, kind="plan", plan_id=plan_id, plan_status=plan_status, old_rel=old_rel, dst_rel=dst_rel,
        task_ids=all_tasks, project_ids=all_projects, leaving_ids=list(dict.fromkeys(all_tasks)),
        ignored_paths=[e[0].relative_to(root).as_posix() for e in (plan_entry, *objectives, *krs, *groups)],
        removed_ids=[plan_id, *obj_ids, *(k[2]["id"] for k in krs), *(g[2]["id"] for g in groups)],
        affected_objs=affected_objs, affected_krs=affected_krs, tx_ops=tx_ops, meta_by_path=meta,
        token_basis=[plan_rec["revision"], [(o[2]["id"], o[2]["revision"]) for o in objectives],
                     [(k[2]["id"], k[2]["revision"]) for k in krs], [(g[2]["id"], g[2]["revision"]) for g in groups]],
        guard_type="plan_state",
    )


def _build_op_entries_and_guards(
    root: Path, tx_ops: Sequence[tuple[Any, ...]], meta_by_path: Mapping[Path, tuple[str, str]], domain_guards: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    entries: list[dict[str, Any]] = []
    guards: list[dict[str, Any]] = [dict(g) for g in domain_guards]
    for item in tx_ops:
        path, before, after = item[0], item[1], item[2]
        paired = item[3] if len(item) >= 4 else None
        rel_path = path.relative_to(root).as_posix()
        rec_kind, rec_id = meta_by_path.get(path, (None, None))
        entries.append({
            "rel_path": rel_path, "record_kind": rec_kind, "record_id": rec_id,
            "action": "create" if before is None else ("delete" if after is None else "update"),
            "before_bytes": before, "after_bytes": after,
            "paired_path": paired.relative_to(root).as_posix() if isinstance(paired, Path) else None,
        })
        guards.append({
            "guard_type": "file_absent" if after is None else "file_sha256",
            "target_kind": rec_kind, "target_id": rec_id, "rel_path": rel_path,
            "expected": {"absent": True} if after is None else {"sha256": hashlib.sha256(after).hexdigest(), "byteLen": len(after)},
        })
    return entries, guards


def prepare_okr_removal(
    root: Path | str, identifier: str, revision: str, *, mode: str = "delete", cascade_results: bool = False,
    reassign_to: str | None = None, preview: bool = False, token: str | None = None, require_token: bool = True,
    force: bool = False, actor: str = "manual", channel: str = "cli",
) -> dict[str, Any]:
    """Validate and stage delete/archive of a key_result, objective, or plan under caller's lock."""
    vault = vault_root(Path(root))
    identifier, revision = validate_single_line(identifier, "ID записи"), validate_revision(revision)
    if mode not in ("delete", "archive"):
        raise ValueError("Выберите режим delete или archive.")
    for flag, label in ((cascade_results, "cascade_results"), (preview, "preview"), (force, "force")):
        validate_bool(flag, label)
    reassign_to = validate_single_line(reassign_to, "ID целевой цели") if reassign_to is not None else None
    if actor not in ("manual", "ai") or channel not in ("owner_web", "cli"):
        raise ValueError("invalid_fields" if channel not in ("owner_web", "cli") else "Укажите корректного автора изменения.")
    if preview and token is not None:
        raise ValueError("Передайте preview=True для предпросмотра или token для подтверждения.")
    entry = locate_managed_card(vault, identifier)
    record, kind = entry[2], entry[2]["type"]
    if kind not in OKR_LIFECYCLE_KINDS:
        raise ValueError("Операция поддерживается только для карточек plan, objective и key_result.")
    if record["revision"] != revision:
        raise storage.ConflictError(f"Файл изменился. Перечитайте запись: {entry[0]}")
    plan = (_plan_key_result_removal(vault, entry, mode=mode, reassign_to=reassign_to) if kind == "key_result"
            else _plan_objective_removal(vault, entry, mode=mode, cascade_results=cascade_results, reassign_to=reassign_to) if kind == "objective"
            else _plan_plan_removal(vault, entry, mode=mode, reassign_to=reassign_to))
    tx_ops, meta_by_path = list(plan["tx_ops"]), dict(plan["meta_by_path"])
    for op in (*personalization_api.prepare_scope_break_changes(
            vault, set(plan["removedIds"]), scope_resolver=lambda t: resolve_target_chain(vault, t, use_lock=False), channel=channel),
            *personalization_api.prepare_glossary_scope_break_changes(vault, set(plan["removedIds"]), channel=channel)):
        tx_ops.append(op)
        meta_by_path[op[0]] = ("preference", "personalization")
    affected_files = list(dict.fromkeys(op[0].relative_to(vault).as_posix() for op in tx_ops))
    op_command = ("plan." if kind == "plan" else "okr.") + mode
    req_fp = _payload_hash({"command": op_command, "kind": kind, "id": identifier, "revision": revision,
                            "cascadeResults": cascade_results, "reassignTo": reassign_to, "force": force})
    computed_token = _payload_hash([req_fp, plan["tokenBasis"], affected_files])
    external_refs, blocked = plan["externalRefs"], bool(plan["externalRefs"] and not force)
    shared_fields: dict[str, Any] = {
        "action": mode, "id": identifier, "kind": kind, "title": plan["title"], "planId": plan["planId"], "planStatus": plan["planStatus"],
        **({"from": plan["oldRel"], "to": plan["dstRel"]} if mode == "archive" else {"path": plan["oldRel"]}),
        "references": external_refs, "preservedTasks": plan["preservedTasks"], "tasksLeavingPlan": plan["tasksLeavingPlan"],
        "preservedProjects": plan["preservedProjects"], "affectedObjectives": plan["affectedObjectives"],
        "affectedResults": plan["affectedResults"], "affectedFiles": affected_files,
    }
    preview_payload = {**shared_fields, "dryRun": True, "preview": True, "blocked": blocked, "token": computed_token}
    if preview:
        return {"tx_ops": [], "entries": [], "guards": [], "target_kind": kind, "target_id": identifier,
                "summary": {"action": op_command, "targetKind": kind, "targetTitle": plan["title"], "mode": mode, "preview": True},
                "result": preview_payload, "preview": preview_payload, "request_fingerprint": req_fp}
    if require_token:
        if token is None:
            raise ValueError("Сначала выполните предпросмотр (preview=True) и передайте полученный token.")
        if not isinstance(token, str) or token != computed_token:
            raise storage.ConflictError("Состав или состояние карточек изменилось. Повторите предпросмотр.")
    if blocked:
        raise storage.ConflictError(
            f"Невозможно {('архивировать' if mode == 'archive' else 'удалить')} запись: "
            f"найдены входящие ссылки ({len(external_refs)}). Используйте force=True для принудительного выполнения."
        )
    entries, guards = _build_op_entries_and_guards(vault, tx_ops, meta_by_path, plan["guards"])
    summary = {"action": op_command, "mode": mode, "targetKind": kind, "targetTitle": plan["title"],
               "affectedFiles": affected_files, "entryCount": len(entries), "previewConfirmed": token is not None}
    return {"tx_ops": tx_ops, "entries": entries, "guards": guards, "target_kind": kind, "target_id": identifier,
            "summary": summary, "result": {**shared_fields, "dryRun": False}, "preview": preview_payload, "request_fingerprint": req_fp}


def _execute_okr_removal(root: Path | str, identifier: str, revision: str, *, mode: str, require_token: bool, **kw: Any) -> dict[str, Any]:
    vault, preview = vault_root(Path(root)), kw.pop("preview", False)
    validate_bool(preview, "preview")
    with (storage.vault_lock(vault, write=False) if preview else storage.write_lock(vault)):
        return handle_okr_archive_delete(vault, identifier, revision, mode=mode, dry_run=preview, require_token=require_token, **kw)


def delete_okr_card(
    root: Path | str, identifier: str, revision: str, *, cascade_results: bool = False,
    reassign_to: str | None = None, preview: bool = False, token: str | None = None, force: bool = False, actor: str = "manual",
) -> dict[str, Any]:
    """Delete a plan, objective, or key_result with 2-step preview -> token verification."""
    return _execute_okr_removal(root, identifier, revision, mode="delete", require_token=True, cascade_results=cascade_results,
                                reassign_to=reassign_to, preview=preview, token=token, force=force, actor=actor)


def archive_okr_card(
    root: Path | str, identifier: str, revision: str, *, cascade_results: bool = False,
    reassign_to: str | None = None, preview: bool = False, token: str | None = None, force: bool = False, actor: str = "manual",
) -> dict[str, Any]:
    """Archive a plan, objective, or key_result with 2-step preview -> token verification."""
    return _execute_okr_removal(root, identifier, revision, mode="archive", require_token=True, cascade_results=cascade_results,
                                reassign_to=reassign_to, preview=preview, token=token, force=force, actor=actor)


def handle_okr_archive_delete(
    root: Path, record_id: str, revision: str, *, mode: str, force: bool = False, dry_run: bool = False,
    channel: str = "cli", require_token: bool = False, **kw: Any,
) -> dict[str, Any]:
    """Execute archive_record/delete_record for plan, objective, or key_result under caller's lock."""
    prepared = prepare_okr_removal(root, record_id, revision, mode=mode, preview=dry_run,
                                   require_token=require_token, force=force, channel=channel, **kw)
    if dry_run:
        return dict(prepared["preview"])
    if prepared["tx_ops"]:
        plan_transaction.publish(root, prepared["tx_ops"])
    return dict(prepared["result"])
