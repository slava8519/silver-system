"""Carry over selected objectives, KRs, clean criteria, and unfinished tasks into a draft quarter plan."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
import hashlib
import json
from pathlib import Path
from typing import Any, cast
import uuid

from ..core import state_store, storage
from ..core.types import PLAN_PERIOD_FIELD, PLAN_SCALARS, PLAN_STATUS_FIELD, TASK_SCALARS, project_status_group, task_terminal_state
from ..okr import api as okr_api
from ..work.api import FileChange, closed_metadata, validate_period
from .planning import Planning
from .report_metrics import plan_bounds
from .schedule import payload_hash

_OBJECTIVE_KINDS = {"objective": "Plans/OKR/Objectives"}
_KR_KINDS = {"key_result": "Plans/OKR"}
DEFAULT_EXCLUDE_TASK_STATUSES: tuple[str, ...] = ("completed", "cancelled", "archived")
_VALID_MODES = ("keep", "new_kr")


def _tx_entry(root: Path, path: Path, before: bytes | None, after: bytes | None, *, record_kind: str, record_id: str, paired_path: Path | None = None) -> dict[str, Any]:
    return {
        "rel_path": path.relative_to(root).as_posix(), "record_kind": record_kind, "record_id": record_id,
        "action": "create" if before is None else ("delete" if after is None else "update"),
        "before_bytes": before, "after_bytes": after, "paired_path": paired_path.relative_to(root).as_posix() if paired_path else None,
    }


def _file_guards(entries: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"guard_type": "file_absent", "target_kind": e["record_kind"], "target_id": e["record_id"], "rel_path": e["rel_path"], "expected": {"absent": True}}
        if e["after_bytes"] is None else
        {"guard_type": "file_sha256", "target_kind": e["record_kind"], "target_id": e["record_id"], "rel_path": e["rel_path"],
         "expected": {"sha256": hashlib.sha256(e["after_bytes"]).hexdigest(), "byteLen": len(e["after_bytes"])}}
        for e in entries
    ]


def _archive_task_ids(root: Path) -> set[str]:
    if not (root / "Archive").is_dir():
        return set()
    archived: set[str] = set()
    for path in storage.iter_markdown_paths(root, folders=("Archive",)):
        try:
            rec, _ = storage.parse_record(path, path.read_bytes(), kinds=("task",), optional_scalars=TASK_SCALARS)
        except (storage.UnmanagedMarkdown, OSError, ValueError):
            continue
        archived.add(rec["id"])
    return archived


def _classify_task_skip(
    task: Mapping[str, Any], *, archived_ids: set[str], live_exists: bool, exclude_statuses: tuple[str, ...],
) -> str | None:
    excl = set(exclude_statuses)
    tid, rel_path = str(task.get("id") or ""), str(task.get("path") or "")
    if rel_path.startswith("Archive/") or tid in archived_ids:
        return "archived" if "archived" in excl else "missing"
    term = task.get("terminalState") or task_terminal_state(task)
    term_kind = term.get("kind") if isinstance(term, Mapping) else None
    raw_res = task.get("resolutionStatus")
    if raw_res is None:
        res_obj = task.get("resolution")
        raw_res = res_obj.get("status") if isinstance(res_obj, Mapping) else res_obj
    raw_status = str(task.get("status") or "").strip().casefold().replace("ё", "е")
    status_group = task.get("statusGroup") or (project_status_group(task.get("status")) if raw_status else "active")
    if excl & {"cancelled", "canceled"} and (
        term_kind == "cancelled" or raw_res == "cancelled" or status_group == "cancelled"
        or raw_status in ("cancelled", "canceled", "отмена", "отменено", "отменен", "отменена")
    ):
        return "cancelled"
    if excl & {"completed", "done", "finished", "closed"} and (
        bool(task.get("completed")) or term_kind in ("completion", "finished", "closed")
        or raw_res == "accepted_by_stakeholder" or (bool(raw_status) and status_group == "done")
    ):
        return "completed"
    if raw_status and raw_status in excl:
        return raw_status
    if raw_status and status_group in excl:
        return str(status_group)
    if term_kind and term_kind in excl:
        return str(term_kind)
    return None if live_exists else "missing"


def _is_kr_finished(kr: Mapping[str, Any]) -> bool:
    outcome = kr.get("outcome") or {}
    if outcome.get("completed") or outcome.get("confirmedOnTime"):
        return True
    progress = kr.get("progress") or {}
    return progress.get("readinessBasis") == "delivery" and progress.get("value") == "100"


def _validate_selection(
    selection: Sequence[Mapping[str, Any]] | None, source_objectives: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    obj_by_id = {str(g["id"]): g for g in source_objectives}
    if selection is None:
        auto: list[dict[str, Any]] = []
        for goal in source_objectives:
            if goal.get("exclusion"):
                continue
            results = [{"resultId": kr["id"], "carryTitle": kr["title"], "mode": "new_kr", "taskIds": None}
                       for kr in goal.get("results", ()) if not kr.get("exclusion") and not _is_kr_finished(kr)]
            if results:
                auto.append({"objectiveId": goal["id"], "carryObjectiveTitle": goal["title"], "results": results})
        return auto

    if not isinstance(selection, Sequence) or isinstance(selection, (str, bytes, Mapping)):
        raise ValueError("Параметр selection должен быть списком целей и ключевых результатов.")
    if not selection:
        raise ValueError("Выберите хотя бы одну цель или ключевой результат для переноса.")
    normalized: list[dict[str, Any]] = []
    seen_objs: set[str] = set()
    for o_idx, item in enumerate(selection):
        if not isinstance(item, Mapping):
            raise ValueError(f"Элемент selection[{o_idx}] должен быть объектом.")
        obj_id = okr_api.require_line(item.get("objectiveId"), "ID исходной цели")
        if obj_id in seen_objs:
            raise ValueError(f"Цель {obj_id} указана в selection дважды.")
        seen_objs.add(obj_id)
        if obj_id not in obj_by_id:
            raise ValueError(f"Цель {obj_id} не найдена в исходном плане.")
        goal = obj_by_id[obj_id]
        carry_obj_title = okr_api.require_line(item["carryObjectiveTitle"], "название переносимой цели") if item.get("carryObjectiveTitle") is not None else str(goal["title"])
        kr_by_id = {str(r["id"]): r for r in goal.get("results", ())}
        raw_results = item.get("results")
        if raw_results is None:
            res_list = [{"resultId": kr["id"], "carryTitle": kr["title"], "mode": "new_kr", "taskIds": None} for kr in goal.get("results", ()) if not _is_kr_finished(kr)]
        else:
            if not isinstance(raw_results, Sequence) or isinstance(raw_results, (str, bytes, Mapping)):
                raise ValueError("Поле results в selection должно быть списком КР.")
            res_list, seen_krs = [], set()
            for r_idx, raw_kr in enumerate(raw_results):
                if not isinstance(raw_kr, Mapping):
                    raise ValueError(f"Элемент results[{r_idx}] должен быть объектом.")
                kr_id = okr_api.require_line(raw_kr.get("resultId"), "ID исходного КР")
                if kr_id in seen_krs:
                    raise ValueError(f"КР {kr_id} указан в selection дважды.")
                seen_krs.add(kr_id)
                kr = kr_by_id.get(kr_id)
                if kr is None:
                    raise ValueError(f"КР {kr_id} не принадлежит цели {obj_id}.")
                mode = raw_kr.get("mode", "new_kr")
                if mode not in _VALID_MODES:
                    raise ValueError("Режим переноса КР должен быть 'keep' или 'new_kr'.")
                carry_title = okr_api.require_line(raw_kr["carryTitle"], "название переносимого КР") if raw_kr.get("carryTitle") is not None else str(kr["title"])
                raw_tids, tids = raw_kr.get("taskIds"), None
                if raw_tids is not None:
                    if not isinstance(raw_tids, Sequence) or isinstance(raw_tids, (str, bytes, Mapping)):
                        raise ValueError("Поле taskIds в selection должно быть списком ID задач.")
                    allowed_tids, tids = set(kr.get("taskIds", ())), []
                    for tid in raw_tids:
                        clean_tid = okr_api.require_line(tid, "ID задачи")
                        if clean_tid not in allowed_tids:
                            raise ValueError(f"Задача {clean_tid} не связана с КР {kr_id}.")
                        if clean_tid not in tids:
                            tids.append(clean_tid)
                res_list.append({"resultId": kr_id, "carryTitle": carry_title, "mode": mode, "taskIds": tids})
        normalized.append({"objectiveId": obj_id, "carryObjectiveTitle": carry_obj_title, "results": res_list})
    return normalized


def _unique_staged_path(
    root: Path, fields: Mapping[str, Any], body: str, kinds: Mapping[str, str], used_paths: set[Path],
) -> tuple[Path, bytes]:
    path, data = storage.prepare_record_bytes(root, fields, body, kinds=kinds)
    if path in used_paths:
        stem = storage.safe_filename(fields["title"])
        path = path.with_name(f"{stem} ({fields['id']}).md")
    used_paths.add(path)
    return path, data


def _clean_criterion_events(
    kr_id: str, source_criteria: Sequence[Mapping[str, Any]], *, source_kr_id: str,
    source_bindings: Mapping[tuple[str, str], Mapping[str, Any]], now_iso: str, actor: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None, str | None]:
    events, bindings, primary_unit, primary_target = [], [], None, None
    replayed: dict[str, dict[str, Any]] = {}
    for idx, src in enumerate(source_criteria):
        if src.get("excludedFromCalculation") or (src.get("resolution") or {}).get("status") == "cancelled":
            continue
        kind = str(src.get("kind") or "numeric")
        if kind not in ("numeric", "boolean"):
            continue
        title = okr_api.require_line(src.get("title"), "название критерия")
        is_primary = bool(src.get("primary", False)) and kind == "numeric" and primary_unit is None
        new_cid = okr_api.criterion_id(kr_id, f"carryover:{idx}:{src.get('id', idx)}")
        settings = _criterion_options(kind, src.get("period"), src.get("mode"), src.get("ratio"))
        unit = okr_api.require_line(src.get("unit"), "единицу измерения") if kind == "numeric" else None
        operator = str(src.get("operator") or ">=") if kind == "numeric" else None
        target = okr_api.parse_number(src.get("target")) if (kind == "numeric" and src.get("target") is not None) else None
        if kind == "numeric" and target is None:
            continue
        if is_primary:
            primary_unit, primary_target = unit, target
        src_key = "primary" if src.get("primary") else str(src.get("id") or "")
        binding = source_bindings.get((source_kr_id, src_key), {})
        short_label = src.get("shortLabel") or binding.get("shortLabel")
        weight, proportional = src.get("weight"), bool(src.get("proportional", False)) and kind == "numeric" and operator in (">=", "<=")
        params: list[Any] = [title, kind, is_primary, unit, operator, target]
        if weight is not None:
            params.append(["weight", str(weight)])
        if settings["period"] != "point":
            params.append(settings)
        if proportional:
            params.append(["proportional", True])
        if short_label:
            params.append(["shortLabel", str(short_label)])
        define_ev: dict[str, Any] = {
            **settings, "id": new_cid, "event": "define", "kind": kind, "title": title,
            "unit": unit, "operator": operator, "target": target, "primary": is_primary,
            "changedAt": now_iso, "actor": actor, "ownerConfirmed": True, "reason": "Перенос критерия в новый квартал",
            "requestHash": hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest(),
            **({"weight": str(weight)} if weight is not None else {}),
            **({"proportional": True} if proportional else {}),
        }
        staged_define = okr_api.event_to_state(define_ev)
        okr_api.replay_event(replayed, staged_define)
        events.append(staged_define)
        if isinstance(short_label, str) and short_label.strip():
            clean_short = short_label.strip()
            rename_ev = okr_api.event_to_state({"id": new_cid, "event": "rename", "fromTitle": title, "title": title,
                                                "shortLabel": clean_short, "changedAt": now_iso, "actor": actor})
            okr_api.replay_event(replayed, rename_ev)
            events.append(rename_ev)
            bindings.append({"resultId": kr_id, "criterionId": "primary" if is_primary else new_cid,
                             "owner": str(binding.get("owner") or "result"), "points": [], "shortLabel": clean_short})
        elif binding.get("owner") == "objective":
            bindings.append({"resultId": kr_id, "criterionId": "primary" if is_primary else new_cid, "owner": "objective", "points": []})
    return events, bindings, primary_unit, primary_target


def _resolve_target_plan(
    planning: Planning, *, source_plan_id: str, clean_period: str, title: str | None,
    target_plan_id: str | None, plan_req_id: str | None, used_paths: set[Path],
) -> dict[str, Any]:
    if (title is None) == (target_plan_id is None):
        raise ValueError("Укажите либо название нового черновика (title), либо ID существующего черновика (target_plan_id).")
    if title is not None:
        clean_title = okr_api.require_line(title, "название нового плана")
        new_id, p_path, p_after, p_rec = planning.prepare_create(
            "plan", clean_title, {PLAN_PERIOD_FIELD: clean_period, PLAN_STATUS_FIELD: "draft"}, plan_req_id,
        )
        used_paths.add(p_path)
        return {"is_new": True, "id": new_id, "title": clean_title, "path": p_path,
                "before": None, "after": p_after, "record": p_rec, "replayed": p_after is None}
    assert target_plan_id is not None
    clean_target_id = okr_api.require_line(target_plan_id, "ID целевого черновика")
    if clean_target_id == source_plan_id:
        raise ValueError("Целевой черновик плана должен отличаться от исходного плана.")
    t_path, t_before, t_rec, t_header = planning.find("plan", clean_target_id)
    t_summary = planning.plan_summary(t_path, t_rec, closed_metadata(t_rec))
    if t_summary["status"] != "draft":
        raise storage.ConflictError("Дополнять переносом можно только черновой план (status: draft).")
    existing_period = t_summary.get(PLAN_PERIOD_FIELD)
    if existing_period is not None and existing_period != clean_period:
        raise ValueError("Период целевого черновика не совпадает с указанным периодом.")
    t_after, saved_rec = t_before, t_rec
    if existing_period is None:
        new_header = storage.patch_header(t_header, t_rec, {PLAN_PERIOD_FIELD: clean_period})
        raw_body = t_before[len(t_header):]
        if raw_body and not new_header.endswith((b"\r", b"\n")):
            new_header += storage.header_newline(new_header).encode("ascii")
        t_after = new_header + raw_body
        saved_rec, _ = storage.parse_record(t_path, t_after, kinds=("plan",), optional_scalars=PLAN_SCALARS)
    used_paths.add(t_path)
    return {"is_new": False, "id": clean_target_id, "title": t_rec["title"], "path": t_path,
            "before": t_before, "after": t_after, "record": saved_rec, "replayed": False}


def _stage_kr_carryover(
    vault_root: Path, *, new_kr_id: str, new_obj_id: str, obj_title: str, obj_path: Path,
    dir_id: str, dir_path: Path, dir_rec: Mapping[str, Any], src_kr: Mapping[str, Any],
    res_sel: Mapping[str, Any], src_items_by_id: Mapping[str, Mapping[str, Any]],
    live_task_summaries: Mapping[str, Mapping[str, Any]], archived_ids: set[str],
    excl_statuses: tuple[str, ...], target_start: str, clean_period: str,
    src_bindings: Mapping[tuple[str, str], Mapping[str, Any]], proj_lookup: Any,
    used_paths: set[Path], now_iso: str, today_str: str, actor: str,
) -> dict[str, Any]:
    kr_title = str(res_sel["carryTitle"])
    raw_kind = str(src_kr.get("krKind") or okr_api.effective_kr_kind(src_kr.get("outcome"), src_kr.get("criteria"), src_kr))
    kr_kind = raw_kind if raw_kind in ("deadline", "monthly_metric", "quarterly_metric", "metric") else "deadline"
    candidate_tids = list(src_kr.get("taskIds", ())) if res_sel["taskIds"] is None else list(res_sel["taskIds"])
    kept_tids, kr_skipped, kr_stale = [], [], []
    for tid in candidate_tids:
        merged_t = {**src_items_by_id.get(tid, {"id": tid}), **(live_task_summaries.get(tid) or {})}
        skip_reason = _classify_task_skip(
            merged_t, archived_ids=archived_ids, live_exists=tid in live_task_summaries, exclude_statuses=excl_statuses,
        )
        if skip_reason is not None:
            kr_skipped.append({"id": tid, "title": merged_t.get("title") or tid, "reason": skip_reason})
            continue
        kept_tids.append(tid)
        due_val = merged_t.get("due")
        if isinstance(due_val, str) and storage.iso_date(due_val) is not None and due_val < target_start:
            kr_stale.append({"id": tid, "title": merged_t.get("title") or tid, "due": due_val, "targetStart": target_start})

    criteria_events, kr_bindings, prim_unit, prim_target = _clean_criterion_events(
        new_kr_id, src_kr.get("criteria", ()), source_kr_id=src_kr["id"],
        source_bindings=src_bindings, now_iso=now_iso, actor=actor,
    )
    kr_unit = prim_unit if prim_unit is not None else src_kr.get("unit")
    kr_target = prim_target if prim_target is not None else (
        okr_api.parse_number(src_kr["target"]) if src_kr.get("target") is not None and kr_unit is not None else None
    )
    kr_fields: dict[str, Any] = {
        "type": "key_result", "schema_version": 1, "title": kr_title,
        "objective_id": new_obj_id, "objective": obj_title, "direction": dir_id, "id": new_kr_id,
        **({"unit": kr_unit} if kr_unit is not None else {}),
        **({"target": kr_target} if kr_target is not None else {}),
    }
    kr_folder = storage.inside_vault(vault_root, _KR_KINDS["key_result"])
    body_lines = [
        f"# {storage.markdown_label(kr_title)}", "",
        storage.markdown_link(dir_rec["title"], dir_path, kr_folder), "",
        storage.markdown_link(obj_title, obj_path, kr_folder), "",
    ]
    ctx_projs = [p for cp in src_kr.get("contextProjects", ()) if isinstance(cp, Mapping) and isinstance(cp.get("id"), str)
                 for p in [proj_lookup(cp["id"])] if p is not None]
    if ctx_projs:
        body_lines.extend(["## Контекстные проекты", "",
                           *("- " + storage.markdown_link(cp["title"], vault_root / cp["path"], kr_folder) for cp in ctx_projs), ""])
    task_members = [{"id": tid, "path": str(live_task_summaries[tid]["path"])} for tid in kept_tids]
    body_lines.extend([
        "## Связанные работы", "",
        *("- " + storage.markdown_link(live_task_summaries[tid]["title"], vault_root / str(live_task_summaries[tid]["path"]), kr_folder)
          for tid in kept_tids), "",
    ])
    kr_path, kr_bytes = _unique_staged_path(vault_root, kr_fields, "\n".join(body_lines), _KR_KINDS, used_paths)
    saved_kr, _ = okr_api.parse_key_result(kr_path, kr_bytes)
    kr_state: dict[str, Any] = {
        **({"members": task_members} if task_members else {}),
        **({"contextProjects": [{"id": cp["id"], "path": cp["path"]} for cp in ctx_projs]} if ctx_projs else {}),
        **({"criteriaEvents": criteria_events} if criteria_events else {}),
    }
    norm_weight = str(src_kr["weight"]) if src_kr.get("weight") is not None else None
    if norm_weight is not None:
        kr_state["weights"] = okr_api.weights_to_state({("objective", new_obj_id): (None, norm_weight)})
        kr_state["linksHistory"] = [{"updated": now_iso, "kind": "objectiveWeight", "id": new_obj_id, "previousWeight": None, "weight": norm_weight}]
    kr_tx: list[FileChange] = [(kr_path, None, kr_bytes)]
    kr_entries = [_tx_entry(vault_root, kr_path, None, kr_bytes, record_kind="key_result", record_id=new_kr_id)]
    if kr_state:
        kr_s_path = state_store.state_path(vault_root, "key_result", new_kr_id)
        kr_s_bytes = state_store.serialize("key_result", new_kr_id, kr_state)
        state_store.apply_revision(vault_root, saved_kr, state_bytes=kr_s_bytes)
        kr_tx.append((kr_s_path, None, kr_s_bytes, kr_path))
        kr_entries.append(_tx_entry(vault_root, kr_s_path, None, kr_s_bytes, record_kind="key_result", record_id=new_kr_id, paired_path=kr_path))
    out_payload: dict[str, Any] = {
        "mode": kr_kind, "start": None, "due": None, "dueQuarter": None, "completed": None, "confirmedOnTime": False,
        "reason": "Перенос в новый квартал", "actor": actor, "sources": [], "changedOn": today_str, "ownerConfirmed": True,
    }
    if kr_kind == "deadline":
        src_out = src_kr.get("outcome") or {}
        for k, lim in (("due", target_start), ("dueMonth", target_start[:7]), ("dueQuarter", clean_period)):
            if isinstance(src_out.get(k), str) and src_out[k] >= lim:
                out_payload[k] = src_out[k]
                break
    outcome_event = okr_api.prepare_outcome(vault_root, out_payload, {})
    crit_count = sum(1 for ev in criteria_events if ev.get("event") == "define")
    return {
        "kr_tx": kr_tx, "kr_entries": kr_entries, "kr_bindings": kr_bindings, "outcome_event": outcome_event,
        "kept_tids": kept_tids, "skipped": kr_skipped, "stale": kr_stale, "weight": norm_weight,
        "preview": {"sourceResultId": src_kr["id"], "title": kr_title, "krKind": kr_kind, "mode": res_sel["mode"],
                    "wasExcluded": bool(src_kr.get("exclusion")), "weight": norm_weight, "criteriaCount": crit_count,
                    "carriedTaskIds": kept_tids, "skippedTasks": kr_skipped, "staleDueTasks": kr_stale},
        "receipt": {"id": new_kr_id, "title": kr_title, "path": kr_path.relative_to(vault_root).as_posix(),
                    "krKind": kr_kind, "mode": res_sel["mode"], "sourceResultId": src_kr["id"],
                    "taskIds": kept_tids, "criteriaCount": crit_count, "weight": norm_weight},
    }


def _validate_exclude_statuses(raw: Sequence[str] | None) -> tuple[str, ...]:
    if raw is None:
        return DEFAULT_EXCLUDE_TASK_STATUSES
    if isinstance(raw, (str, bytes, Mapping)) or not isinstance(raw, Sequence):
        raise ValueError("Параметр exclude_task_statuses должен быть списком статусов.")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip() or item.splitlines() != [item] or "\0" in item:
            raise ValueError("Укажите непустые строковые статусы для исключения задач.")
        out.append(item.strip().casefold().replace("ё", "е"))
    return tuple(dict.fromkeys(out))

def _criterion_options(kind: str, period: object, mode: object, ratio: object) -> dict[str, Any]:
    p, m = str(period or ("check" if kind == "boolean" else "point")), str(mode or "once")
    return {"period": p if p in ("point", "month", "quarter", "test", "check") else ("check" if kind == "boolean" else "point"), "mode": m if m in ("once", "every") else "once", "ratio": bool(ratio)}

def _stage_carryover_items(
    vault_root: Path, *, okr: okr_api.KeyResults, planning: Planning, dest_plan_id: str,
    target_info: Mapping[str, Any], src_board: Mapping[str, Any], norm_selection: Sequence[Mapping[str, Any]],
    excl_statuses: tuple[str, ...], target_start: str, clean_period: str, clean_req_id: str | None,
    used_paths: set[Path], actor: str,
) -> dict[str, Any]:
    src_objectives = src_board.get("objectives", [])
    src_items_by_id = {str(it["id"]): it for it in src_board.get("items", ())}
    all_tids = {str(tid) for g in src_objectives for kr in g.get("results", ()) for tid in kr.get("taskIds", ())}
    live_raw = {rec["id"]: (p, rec) for p, _, rec, _ in planning.entries("task", all_tids)} if all_tids else {}
    live_dirs = planning.project_directions(rec for _, rec in live_raw.values())
    live_summaries = {tid: planning.task_summary(tp, trec, live_dirs) for tid, (tp, trec) in live_raw.items()}
    archived_ids = _archive_task_ids(vault_root) if (all_tids - live_raw.keys()) else set()
    src_obj_map = {str(g["id"]): g for g in src_objectives}
    src_bindings = {(str(b["resultId"]), str(b["criterionId"])): b for b in src_board.get("metricBindings", ())}
    dir_cache: dict[str, tuple[Path, Mapping[str, Any]]] = {}
    proj_cache: dict[str, dict[str, str] | None] = {}

    def _dir_info(did: str) -> tuple[Path, Mapping[str, Any]]:
        if did not in dir_cache:
            dp = storage.find_record(vault_root, did)
            dr = storage.read_record(dp)
            if dr["type"] != "direction":
                raise ValueError(f"Направление цели не найдено: {did}")
            dir_cache[did] = (dp, dr)
        return dir_cache[did]

    def _proj_lookup(pid: str) -> dict[str, str] | None:
        if pid not in proj_cache:
            try:
                pp = storage.find_record(vault_root, pid)
                pr = storage.read_record(pp)
                proj_cache[pid] = {"id": pid, "path": pp.relative_to(vault_root).as_posix(), "title": pr["title"]} if pr["type"] == "project" else None
            except (FileNotFoundError, ValueError):
                proj_cache[pid] = None
        return proj_cache[pid]

    tx_ops: list[FileChange] = []
    entries: list[dict[str, Any]] = []
    if target_info["is_new"] or target_info["after"] != target_info["before"]:
        tx_ops.append((target_info["path"], target_info["before"], target_info["after"]))
        entries.append(_tx_entry(vault_root, target_info["path"], target_info["before"], target_info["after"], record_kind="plan", record_id=dest_plan_id))
    existing_order = {} if target_info["is_new"] else okr_api.read_plan_order(vault_root, dest_plan_id)
    existing_objs = [] if target_info["is_new"] else [o["id"] for o in okr.iter_objectives({dest_plan_id})]
    obj_order = list(dict.fromkeys([*(existing_order.get("objectiveOrder") or existing_objs), *existing_objs]))
    res_order: dict[str, list[str]] = {str(k): list(v) for k, v in (existing_order.get("resultOrder") or {}).items()}
    outcome_streams = {} if target_info["is_new"] else dict(okr_api.outcome_events(vault_root, dest_plan_id))
    new_bindings = [] if target_info["is_new"] else list(okr_api.metric_bindings(vault_root, dest_plan_id))
    obj_folder = storage.inside_vault(vault_root, _OBJECTIVE_KINDS["objective"])
    now_iso, today_str = datetime.now(timezone.utc).isoformat(), date.today().isoformat()
    carried_tids, skipped_tasks, stale_tasks, warnings = [], [], [], []
    carried_seen, skipped_seen, stale_seen = set(), set(), set()
    preview_objs, created_objs, src_kr_revs = [], [], []
    src_task_revs = [(tid, str(live_summaries[tid]["revision"])) for tid in sorted(live_summaries) if live_summaries[tid].get("revision")]

    for o_idx, obj_sel in enumerate(norm_selection):
        src_goal = src_obj_map[obj_sel["objectiveId"]]
        dir_id = str(src_goal["direction"])
        dir_path, dir_rec = _dir_info(dir_id)
        new_obj_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/carryover/{clean_req_id}/obj/{o_idx}")) if clean_req_id else str(uuid.uuid4())
        obj_title = obj_sel["carryObjectiveTitle"]
        obj_fields = {"type": "objective", "schema_version": 1, "title": obj_title, "plan_id": dest_plan_id, "direction": dir_id, "id": new_obj_id}
        obj_body = "\n".join([f"# {storage.markdown_label(obj_title)}", "",
                              "План — " + storage.markdown_link(target_info["title"], target_info["path"], obj_folder), "",
                              "Направление — " + storage.markdown_link(dir_rec["title"], dir_path, obj_folder), ""])
        obj_path, obj_bytes = _unique_staged_path(vault_root, obj_fields, obj_body, _OBJECTIVE_KINDS, used_paths)
        tx_ops.append((obj_path, None, obj_bytes))
        entries.append(_tx_entry(vault_root, obj_path, None, obj_bytes, record_kind="objective", record_id=new_obj_id))
        obj_order.append(new_obj_id)
        res_order[new_obj_id] = []
        prev_res, created_res, obj_weights = [], [], []
        for r_idx, res_sel in enumerate(obj_sel["results"]):
            src_kr = next(r for r in src_goal.get("results", ()) if r["id"] == res_sel["resultId"])
            if src_kr.get("revision"):
                src_kr_revs.append((src_kr["id"], str(src_kr["revision"])))
            new_kr_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"second-brain/carryover/{clean_req_id}/kr/{o_idx}/{r_idx}")) if clean_req_id else str(uuid.uuid4())
            staged = _stage_kr_carryover(
                vault_root, new_kr_id=new_kr_id, new_obj_id=new_obj_id, obj_title=obj_title, obj_path=obj_path,
                dir_id=dir_id, dir_path=dir_path, dir_rec=dir_rec, src_kr=src_kr, res_sel=res_sel,
                src_items_by_id=src_items_by_id, live_task_summaries=live_summaries, archived_ids=archived_ids,
                excl_statuses=excl_statuses, target_start=target_start, clean_period=clean_period,
                src_bindings=src_bindings, proj_lookup=_proj_lookup, used_paths=used_paths, now_iso=now_iso, today_str=today_str, actor=actor,
            )
            tx_ops.extend(staged["kr_tx"])
            entries.extend(staged["kr_entries"])
            new_bindings.extend(staged["kr_bindings"])
            outcome_streams["result/" + new_kr_id] = [staged["outcome_event"]]
            res_order[new_obj_id].append(new_kr_id)
            for tid in staged["kept_tids"]:
                if tid not in carried_seen:
                    carried_seen.add(tid); carried_tids.append(tid)
            for item in staged["skipped"]:
                if item["id"] not in skipped_seen:
                    skipped_seen.add(item["id"]); skipped_tasks.append(item)
            for item in staged["stale"]:
                if item["id"] not in stale_seen:
                    stale_seen.add(item["id"]); stale_tasks.append(item)
            if staged["weight"] is not None:
                obj_weights.append(Decimal(staged["weight"]))
            prev_res.append(staged["preview"])
            created_res.append(staged["receipt"])
        if obj_weights:
            with localcontext() as ctx:
                ctx.prec = 600
                w_sum = sum(obj_weights, Decimal(0))
                if abs(w_sum - Decimal(1)) > Decimal("1e-6"):
                    warnings.append(f"Сумма весов перенесённых КР в цели «{obj_title}» равна {format(w_sum, 'f').rstrip('0').rstrip('.') or '0'} (ожидается 1).")
        preview_objs.append({"sourceObjectiveId": src_goal["id"], "title": obj_title, "direction": dir_id, "wasExcluded": bool(src_goal.get("exclusion")), "results": prev_res})
        created_objs.append({"id": new_obj_id, "title": obj_title, "path": obj_path.relative_to(vault_root).as_posix(), "direction": dir_id, "sourceObjectiveId": src_goal["id"], "results": created_res})

    if stale_tasks:
        warnings.append(f"У {len(stale_tasks)} перенесённых задач срок (due) раньше начала периода {target_start}; требуется перепланирование.")
    if not preview_objs:
        warnings.append("Нет незавершённых целей или КР для переноса.")
    return {
        "tx_ops": tx_ops, "entries": entries, "obj_order": obj_order, "res_order": res_order,
        "outcome_streams": outcome_streams, "new_bindings": new_bindings, "carried_tids": carried_tids,
        "skipped_tasks": skipped_tasks, "stale_tasks": stale_tasks, "warnings": warnings,
        "preview_objs": preview_objs, "created_objs": created_objs, "src_kr_revs": src_kr_revs, "src_task_revs": src_task_revs,
    }


def prepare_carryover(
    root: Path | str, source_plan_id: str, *, period: str, title: str | None = None,
    target_plan_id: str | None = None, selection: Sequence[Mapping[str, Any]] | None = None,
    exclude_task_statuses: Sequence[str] | None = None, preview: bool = False,
    token: str | None = None, request_id: str | None = None, actor: str = "manual",
) -> dict[str, Any]:
    """Validate and stage carrying over a quarter plan into a new or existing draft plan."""
    if type(preview) is not bool or (preview and token is not None):
        raise ValueError("Передайте preview=true для проверки или token для записи.")
    if token is not None and (not isinstance(token, str) or not token.strip()):
        raise ValueError("Укажите корректный токен подтверждения.")
    if actor not in ("manual", "ai"):
        raise ValueError("Укажите автора переноса (manual или ai).")
    vault_root = Path(root).expanduser().resolve()
    clean_source_id = okr_api.require_line(source_plan_id, "ID исходного плана")
    clean_period = validate_period(period)
    if clean_period is None:
        raise ValueError("Укажите целевой период плана в формате ГГГГ-Q1..Q4, например 2027-Q1.")
    if request_id is not None and (not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128 or request_id.splitlines() != [request_id] or "\0" in request_id):
        raise ValueError("Некорректный идентификатор запроса request_id.")
    clean_req_id = request_id
    excl_statuses = _validate_exclude_statuses(exclude_task_statuses)
    _, target_start, target_end = plan_bounds(clean_period)
    assert target_start is not None and target_end is not None

    lock = storage.vault_lock(vault_root, write=False) if preview else storage.write_lock(vault_root)
    with lock:
        planning, okr = Planning(vault_root), okr_api.KeyResults(vault_root)
        src_path, _, src_rec, _ = planning.find("plan", clean_source_id)
        src_summary = planning.plan_summary(src_path, src_rec, closed_metadata(src_rec))
        if src_summary["status"] not in ("active", "closed"):
            raise storage.ConflictError("Перенос квартала выполняется из активного или закрытого плана.")
        src_board = okr.board(clean_source_id, metric_history=True)
        norm_selection = _validate_selection(selection, src_board.get("objectives", []))
        used_paths: set[Path] = set()
        target_info = _resolve_target_plan(
            planning, source_plan_id=clean_source_id, clean_period=clean_period, title=title,
            target_plan_id=target_plan_id, plan_req_id=f"{clean_req_id}:plan" if clean_req_id else None, used_paths=used_paths,
        )
        dest_plan_id = str(target_info["id"])
        fp = payload_hash(["plan.carryover", clean_source_id, clean_period, title, target_plan_id, norm_selection, list(excl_statuses), actor])
        if not preview and target_info["replayed"]:
            has_fp, stored_fp = state_store.get_domain(vault_root, "plan", dest_plan_id, "carryoverFingerprint")
            if not has_fp or stored_fp != fp:
                raise storage.ConflictError("Идентификатор запроса уже использован с другими данными.")
            return {
                "tx_ops": [], "entries": [], "guards": [], "target_kind": "plan", "target_id": dest_plan_id,
                "summary": {"action": "plan.carryover", "sourcePlanId": clean_source_id, "targetPlanId": dest_plan_id,
                            "period": clean_period, "title": target_info["title"], "replayed": True, "entryCount": 0},
                "result": {**planning.plan_summary(target_info["path"], target_info["record"], None), "sourcePlanId": clean_source_id,
                           "targetPlanId": dest_plan_id, "planOrder": okr_api.read_plan_order(vault_root, dest_plan_id),
                           "applied": True, "preview": False, "dryRun": False, "replayed": True},
                "request_fingerprint": fp,
            }
        staged = _stage_carryover_items(
            vault_root, okr=okr, planning=planning, dest_plan_id=dest_plan_id, target_info=target_info, src_board=src_board,
            norm_selection=norm_selection, excl_statuses=excl_statuses, target_start=target_start, clean_period=clean_period,
            clean_req_id=clean_req_id, used_paths=used_paths, actor=actor,
        )
        counts = {"objectives": len(staged["preview_objs"]), "results": sum(len(o["results"]) for o in staged["preview_objs"]),
                  "tasks": len(staged["carried_tids"]), "skippedTasks": len(staged["skipped_tasks"]), "staleDueTasks": len(staged["stale_tasks"])}
        preview_token = payload_hash([fp, src_rec["revision"], None if target_info["is_new"] else target_info["record"]["revision"],
                                      sorted(staged["src_kr_revs"]), sorted(staged["src_task_revs"])])
        if preview:
            return {
                "tx_ops": [], "entries": [], "guards": [], "target_kind": "plan", "target_id": dest_plan_id,
                "summary": {"action": "plan.carryover", "sourcePlanId": clean_source_id, "period": clean_period, "preview": True, "entryCount": 0},
                "result": {"action": "carryover", "preview": True, "dryRun": True, "token": preview_token,
                           "sourcePlanId": clean_source_id, "sourceTitle": src_summary["title"], "sourceStatus": src_summary["status"],
                           "targetPlanId": None if target_info["is_new"] else dest_plan_id, "targetTitle": target_info["title"],
                           "targetPeriod": clean_period, "targetStart": target_start, "targetEnd": target_end, "targetIsNew": target_info["is_new"],
                           "carriedObjectives": staged["preview_objs"], "carriedTaskIds": staged["carried_tids"],
                           "skippedTasks": staged["skipped_tasks"], "staleDueTasks": staged["stale_tasks"],
                           "warnings": staged["warnings"], "counts": counts},
                "request_fingerprint": fp,
            }
        if token is not None and token != preview_token:
            raise storage.ConflictError("Условия переноса плана изменились. Повторите предпросмотр.")

        updated_order = {"objectiveOrder": staged["obj_order"], "resultOrder": staged["res_order"]}
        plan_domains: dict[str, Any] = {
            "planOrder": updated_order,
            **({"outcomeHistory": staged["outcome_streams"]} if staged["outcome_streams"] else {}),
            **({"metricBindings": staged["new_bindings"]} if staged["new_bindings"] else {}),
            **({"carryoverFingerprint": fp} if clean_req_id and target_info["is_new"] else {}),
        }
        p_s_path, p_s_before, p_s_after = (
            (state_store.state_path(vault_root, "plan", dest_plan_id), None, state_store.serialize("plan", dest_plan_id, plan_domains))
            if target_info["is_new"] else state_store.prepare_domains(vault_root, "plan", dest_plan_id, plan_domains)
        )
        tx_ops, entries = list(staged["tx_ops"]), list(staged["entries"])
        plan_card_in_tx = target_info["is_new"] or target_info["after"] != target_info["before"]
        if p_s_before != p_s_after:
            tx_ops.append((p_s_path, p_s_before, p_s_after, target_info["path"]) if plan_card_in_tx else (p_s_path, p_s_before, p_s_after))
            entries.append(_tx_entry(vault_root, p_s_path, p_s_before, p_s_after, record_kind="plan",
                                     record_id=dest_plan_id, paired_path=target_info["path"] if plan_card_in_tx else None))
        saved_plan_rec = cast(Any, dict(target_info["record"]))
        state_store.apply_revision(vault_root, saved_plan_rec, state_bytes=p_s_after)
        saved_summary, updated_paths = planning.plan_summary(target_info["path"], saved_plan_rec, None), [e["rel_path"] for e in entries]
        return {
            "tx_ops": tx_ops, "entries": entries, "guards": _file_guards(entries), "target_kind": "plan", "target_id": dest_plan_id,
            "summary": {"action": "plan.carryover", "sourcePlanId": clean_source_id, "targetPlanId": dest_plan_id, "period": clean_period,
                        "title": target_info["title"], "objectivesCount": counts["objectives"], "resultsCount": counts["results"],
                        "tasksCount": counts["tasks"], "actor": actor, "previewConfirmed": token is not None, "updatedPaths": updated_paths, "entryCount": len(entries)},
            "result": {**saved_summary, "action": "carryover", "sourcePlanId": clean_source_id, "targetPlanId": dest_plan_id,
                       "targetPeriod": clean_period, "targetStart": target_start, "targetEnd": target_end, "objectives": staged["created_objs"],
                       "planOrder": updated_order, "carriedTaskIds": staged["carried_tids"], "skippedTasks": staged["skipped_tasks"],
                       "staleDueTasks": staged["stale_tasks"], "warnings": staged["warnings"], "counts": counts,
                       "applied": True, "preview": False, "dryRun": False, "replayed": False, "updatedPaths": updated_paths},
            "request_fingerprint": fp,
        }

def carryover_plan(
    root: Path | str, source_plan_id: str, *, period: str, title: str | None = None, target_plan_id: str | None = None,
    selection: Sequence[Mapping[str, Any]] | None = None, exclude_task_statuses: Sequence[str] | None = None,
    preview: bool = False, token: str | None = None, request_id: str | None = None, actor: str = "manual",
) -> dict[str, Any]:
    """Carry over selected objectives, KRs, and unfinished tasks into a new or existing draft plan."""
    if preview:
        return dict(prepare_carryover(root, source_plan_id, period=period, title=title, target_plan_id=target_plan_id,
                                      selection=selection, exclude_task_statuses=exclude_task_statuses, preview=True,
                                      token=token, request_id=request_id, actor=actor)["result"])
    vault_root = Path(root).expanduser().resolve()
    with storage.write_lock(vault_root):
        prepared = prepare_carryover(vault_root, source_plan_id, period=period, title=title, target_plan_id=target_plan_id,
                                     selection=selection, exclude_task_statuses=exclude_task_statuses, preview=False,
                                     token=token, request_id=request_id, actor=actor)
        if prepared["tx_ops"]:
            storage.publish_transaction(vault_root, prepared["tx_ops"])
        return dict(prepared["result"])
