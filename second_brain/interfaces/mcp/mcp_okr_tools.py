"""MCP okr_manage tool handlers."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from . import mcp_budgets, mcp_compact, mcp_plan_budgets
from ...core import api as core
from ..cli import okr_cli
from .mcp_planning_common import call_close_with_cascade, int_arg, resolve_plan_id
from .mcp_schemas import int_param, optional_bool, optional_str, pick_id, request_id, require_bool, require_dict, require_str
from ...okr import api as okr_api
from ...planning.api import outline, plan_edit
from ...projects import api as direction_analytics


def plan_gantt_tree(root: Path, args: dict[str, Any], *, limit: int, offset: int) -> dict[str, Any]:
    plan_id = resolve_plan_id(root, args, "id", "plan_id")
    result_id = optional_str(args, "result_id")
    board = okr_api.KeyResults(root).board(plan_id)
    entries = outline(board)
    if result_id is not None:
        entries = [e for e in entries if e["resultId"] == result_id]
        if not entries:
            raise ValueError("Результат не найден в этом плане.")
    page = core.page(entries, limit, offset)
    for row in page["items"]:
        core.clip_fields(row, ("title",))
    return {"plan": plan_id, "revision": board["plan"]["revision"], "historical": board["historical"], **page}


def okr_board(
    service: Any,
    root: Path,
    args: dict[str, Any],
    *,
    limit: int,
    offset: int,
    compact: bool,
) -> dict[str, Any]:
    plan_id = resolve_plan_id(root, args, "plan_id", "id")
    board: dict[str, Any] = service.board(plan_id)
    view = optional_str(args, "view")
    if view is None:
        if compact:
            compacted: dict[str, Any] = mcp_compact.compact_okr_board(board)
            return compacted
        return board
    proxy = SimpleNamespace(
        view=view,
        objective=optional_str(args, "objective_id"),
        result=optional_str(args, "result_id"),
        limit=limit,
        offset=offset,
    )
    board_out: dict[str, Any] = okr_cli.board_page(board, proxy)
    return board_out


def okr_list(service: Any, args: dict[str, Any], *, limit: int, offset: int) -> dict[str, Any]:
    query = core.normalize((optional_str(args, "match") or "").strip())
    rows = (
        row
        for row in service.list(direction=optional_str(args, "direction"))
        if any(query in core.normalize(row[k]) for k in ("title", "objective"))
    )
    page = core.page(rows, limit, offset)
    page["items"] = [
        {**okr_cli.result_summary(r), "measurement": okr_cli.short_measurement(r["measurement"])}
        for r in page["items"]
    ]
    return page


def okr_show(
    service: Any,
    args: dict[str, Any],
    *,
    limit: int,
    offset: int,
    compact: bool,
) -> dict[str, Any]:
    section = optional_str(args, "section")
    target_id = pick_id(args, "id", "result_id")
    try:
        record: dict[str, Any] = service.show(target_id)
    except FileNotFoundError:
        try:
            obj: dict[str, Any] = service.show_objective(target_id)
        except FileNotFoundError:
            raise FileNotFoundError(f"Ключевой результат или цель не найдены: {target_id}") from None
        if section is not None:
            raise ValueError("Параметр 'section' применим только к ключевому результату, не к цели.")
        if compact:
            compacted_obj: dict[str, Any] = mcp_compact.compact_objective_show(obj)
            return compacted_obj
        return obj
    if section is None:
        if compact:
            compacted_kr: dict[str, Any] = mcp_compact.compact_okr_show(record)
            return compacted_kr
        return record
    if section == "projects":
        page = core.page(record["contextProjects"], limit, offset)
        for project in page["items"]:
            core.clip_fields(project, ("title",))
        return {"id": record["id"], "path": record["path"], "revision": record["revision"], **page}
    if section == "criteria":
        page = core.page((okr_cli.criterion_summary(c) for c in record["criteria"]), limit, offset)
        return {
            "id": record["id"],
            "path": record["path"],
            "revision": record["revision"],
            **okr_cli.assessment_summary(record),
            **page,
        }
    if section in ("tasks", "history"):
        page = core.page(
            reversed(record["history"]) if section == "history" else record["tasks"],
            limit,
            offset,
        )
        if section == "tasks":
            rows = [
                {key: task[key] for key in ("id", "title", "path", "project", "missing") if key in task}
                for task in page["items"]
            ]
            for row in rows:
                core.clip_fields(row, ("title",))
            page["items"] = rows
        return {
            **okr_cli.result_summary(record),
            **okr_cli.assessment_summary(record),
            "revision": record["revision"],
            "measurement": record["measurement"],
            section: page["items"],
            section + "Total": page["total"],
            "projectsTotal": len(record["contextProjects"]),
            "truncated": page["truncated"],
            **({"nextOffset": offset + len(page["items"])} if page["truncated"] else {}),
        }
    raise ValueError("Parameter 'section' must be 'tasks', 'history', 'criteria', or 'projects'.")


def okr_criterion_show(service: Any, args: dict[str, Any], *, limit: int, offset: int) -> dict[str, Any]:
    answer: dict[str, Any] = service.criterion_page(
        pick_id(args, "id", "result_id"), require_str(args, "criterion_id"),
        history=optional_str(args, "history"), limit=limit, offset=offset,
    )
    return answer


def okr_criterion_action(service: Any, action: str, args: dict[str, Any]) -> dict[str, Any]:
    if action == "criterion_add":
        baseline = args.get("baseline")
        if baseline is not None and not isinstance(baseline, dict):
            raise ValueError("Parameter 'baseline' must be an object with 'value', 'date', and 'source'.")
        source = args.get("source")
        if source is not None and not isinstance(source, dict):
            raise ValueError("Parameter 'source' must be an object with 'path', 'line', and optional 'quote'.")
        added: dict[str, Any] = service.add_criterion(
            pick_id(args, "id", "result_id"),
            title=require_str(args, "title"),
            kind=require_str(args, "kind"),
            primary=optional_bool(args, "primary", False),
            unit=optional_str(args, "unit"),
            operator=optional_str(args, "operator"),
            target=args.get("target"),
            baseline=baseline,
            weight=args.get("weight"),
            period=optional_str(args, "period") or "point",
            mode=optional_str(args, "mode") or "once",
            ratio=optional_bool(args, "ratio", False),
            actor=optional_str(args, "actor") or "ai",
            owner_confirmed=optional_bool(args, "owner_confirmed", False),
            source=source,
            reason=optional_str(args, "reason"),
            revision=require_str(args, "revision"),
            request_id=request_id(args),
        )
        return added
    if action == "criterion_target":
        if "target" not in args or args["target"] is None:
            raise ValueError("Missing required parameter 'target'.")
        source = args.get("source")
        if source is not None and not isinstance(source, dict):
            raise ValueError("Parameter 'source' must be an object with 'path', 'line', and optional 'quote'.")
        ratio_arg = args.get("ratio")
        if ratio_arg is not None and type(ratio_arg) is not bool:
            raise ValueError("Parameter 'ratio' must be a boolean.")
        targeted: dict[str, Any] = service.set_criterion_target(
            pick_id(args, "id", "result_id"),
            require_str(args, "criterion_id"),
            operator=require_str(args, "operator"),
            target=args["target"],
            unit=optional_str(args, "unit"),
            period=optional_str(args, "period"),
            mode=optional_str(args, "mode"),
            ratio=ratio_arg,
            actor=optional_str(args, "actor") or "ai",
            owner_confirmed=optional_bool(args, "owner_confirmed", False),
            source=source,
            reason=optional_str(args, "reason"),
            revision=require_str(args, "revision"),
        )
        return targeted
    if action == "criterion_weight":
        weighted: dict[str, Any] = service.set_criterion_weight(
            pick_id(args, "id", "result_id"),
            require_str(args, "criterion_id"),
            weight=args.get("weight"),
            revision=require_str(args, "revision"),
        )
        return weighted
    if action == "criterion_resolve":
        source = args.get("source")
        if source is not None and not isinstance(source, dict):
            raise ValueError("Parameter 'source' must be an object with 'path', 'line', and optional 'quote'.")
        resolved: dict[str, Any] = service.resolve_criterion(
            pick_id(args, "id", "result_id"),
            require_str(args, "criterion_id"),
            resolution=require_str(args, "resolution"),
            date=require_str(args, "date"),
            source=source,
            reason=optional_str(args, "reason"),
            actor=optional_str(args, "actor") or "ai",
            owner_confirmed=optional_bool(args, "owner_confirmed", False),
            revision=require_str(args, "revision"),
        )
        return resolved
    value = args.get("value")
    numerator = args.get("numerator")
    denominator = args.get("denominator")
    if value is None and numerator is None and denominator is None:
        raise ValueError("Missing required parameter 'value' or 'numerator'/'denominator'.")
    if isinstance(value, str):
        value = {
            "true": True,
            "да": True,
            "yes": True,
            "false": False,
            "нет": False,
            "no": False,
        }.get(value.casefold(), value)
    source = require_dict(args.get("source"), "source")
    if not source:
        raise ValueError("Parameter 'source' is required.")
    observed: dict[str, Any] = service.observe_criterion(
        pick_id(args, "id", "result_id"),
        require_str(args, "criterion_id"),
        value=value,
        date=require_str(args, "date"),
        source=source,
        baseline=optional_bool(args, "baseline", False),
        revision=require_str(args, "revision"),
        numerator=numerator,
        denominator=denominator,
    )
    return observed


def okr_activity_action(
    root: Path,
    action: str,
    args: dict[str, Any],
    *,
    limit: int,
    offset: int,
    compact: bool,
    max_chars: int | None = None,
) -> dict[str, Any]:
    if action == "unpackaged_activity":
        res = direction_analytics.unpackaged_activity(
            root,
            start=optional_str(args, "start"),
            end=optional_str(args, "end"),
            direction=optional_str(args, "direction"),
            plan_id=optional_str(args, "plan_id") or optional_str(args, "id"),
            limit=None,
        )
        return mcp_plan_budgets.budget_unpackaged_activity(
            res, max_chars=max_chars, limit=limit, offset=offset, compact=compact,
        )
    suggestions = direction_analytics.work_suggestions(
        root,
        start=optional_str(args, "start"),
        end=optional_str(args, "end"),
        direction=optional_str(args, "direction"),
        plan_id=optional_str(args, "plan_id") or optional_str(args, "id"),
        limit=None,
    )
    return mcp_plan_budgets.budget_work_suggestions(
        suggestions, max_chars=max_chars, limit=limit, offset=offset, compact=compact,
    )


def _progress(
    service: okr_api.KeyResults, args: dict[str, Any], *,
    limit: int, offset: int, compact: bool, max_chars: int | None,
) -> dict[str, Any]:
    objective, result = optional_str(args, "objective_id"), optional_str(args, "result_id")
    okr_api.validate_progress_scope(objective, result)
    for key in ("criterion_id", "direction", "project_id", "task_id", "task_ids"):
        if key in args:
            raise ValueError(f"Filter '{key}' is not supported for progress.")
    plans = {require_str(args, key).strip() for key in ("id", "plan_id") if key in args}
    if len(plans) > 1:
        raise ValueError("For progress, specify a single plan_id.")
    details = optional_str(args, "details")
    match = require_str(args, "match") if "match" in args else None
    plan_id = next(iter(plans), None) if match is not None else resolve_plan_id(service.root, args, "plan_id", "id")
    page = okr_api.progress_page(
        service, plan_id, match=match, objective_id=objective,
        result_id=result, details=details, limit=limit, offset=offset,
    )
    if max_chars is None and (details is None or not compact):
        return page
    return mcp_plan_budgets.budget_rows(
        {k: v for k, v in page.items() if k not in ("items", "nextOffset")}, page["items"],
        total=page["total"], offset=offset, requested=len(page["items"]), operation="progress",
        max_chars=max_chars or mcp_plan_budgets.DEFAULT_PLAN_MAX_CHARS,
    )


def tool_okr_manage(root: Path, args: dict[str, Any], *, default_compact: bool = False) -> dict[str, Any]:
    action = require_str(args, "action")
    if "details" in args and action != "progress":
        raise ValueError("Use details only for progress.")
    if "match" in args and action not in ("list", "progress"):
        raise ValueError("Use match only with list or progress details='calculation'.")
    default_limit = 20 if "details" in args else core.DEFAULT_LIMIT
    limit = int_arg(args, "limit", default_limit, minimum=1, maximum=100)
    offset = int_arg(args, "offset", 0, minimum=0)
    compact = optional_bool(args, "compact", default_compact)
    max_chars = int_param(
        args,
        "max_chars",
        None,
        minimum=mcp_budgets.MIN_BUDGET_CHARS,
        maximum=mcp_budgets.MAX_BUDGET_CHARS,
    )
    service = okr_api.KeyResults(root)
    if action == "board":
        return okr_board(service, root, args, limit=limit, offset=offset, compact=compact)
    if action == "list":
        return okr_list(service, args, limit=limit, offset=offset)
    if action == "show":
        return okr_show(service, args, limit=limit, offset=offset, compact=compact)
    if action == "create_objective":
        created_obj = service.create_objective(
            require_str(args, "title"),
            plan_id=require_str(args, "plan_id"),
            direction=require_str(args, "direction"),
            request_id=optional_str(args, "request_id"),
        )
        return dict(created_obj)
    if action == "create_kr":
        created_kr: dict[str, Any] = service.create(
            require_str(args, "title"),
            objective=optional_str(args, "objective"),
            objective_id=optional_str(args, "objective_id"),
            direction=optional_str(args, "direction"),
            unit=optional_str(args, "unit"),
            target=args.get("target"),
            task_ids=args.get("task_ids") or (),
            request_id=optional_str(args, "request_id"),
        )
        return created_kr
    if action in ("link", "unlink", "weight"):
        if action == "weight" and "weight" not in args:
            raise ValueError("Parameter 'weight' is required (number or null).")
        return plan_edit(
            root, action, pick_id(args, "id", "result_id"), require_str(args, "revision"),
            task_id=optional_str(args, "task_id") if action == "weight" else require_str(args, "task_id"),
            weight=args.get("weight"), preview=optional_bool(args, "dry_run", False),
            token=require_str(args, "token") if "token" in args else None,
        )
    if action == "measure":
        source = require_dict(args.get("source"), "source")
        if not source:
            raise ValueError("Parameter 'source' is required.")
        value = args.get("value")
        numerator = args.get("numerator")
        denominator = args.get("denominator")
        if value is None and numerator is None and denominator is None:
            raise ValueError("Missing required parameter 'value' or 'numerator'/'denominator'.")
        measured: dict[str, Any] = service.measure(
            require_str(args, "id"),
            value=value,
            date=require_str(args, "date"),
            source=source,
            revision=require_str(args, "revision"),
            numerator=numerator,
            denominator=denominator,
        )
        return measured
    if action == "progress":
        return _progress(service, args, limit=limit, offset=offset, compact=compact, max_chars=max_chars)
    if action == "assign":
        assigned: dict[str, Any] = service.assign_objective(
            pick_id(args, "id", "result_id"),
            require_str(args, "objective_id"),
            require_str(args, "revision"),
        )
        return assigned
    if action == "context_project":
        ctx_out: dict[str, Any] = service.context_project(
            pick_id(args, "id", "result_id"),
            require_str(args, "project_id"),
            present=require_bool(args, "present"),
            revision=require_str(args, "revision"),
        )
        return ctx_out
    if action == "rename":
        renamed: dict[str, Any] = okr_api.rename(
            service,
            require_str(args, "id"),
            kind=require_str(args, "kind"),
            title=require_str(args, "title"),
            revision=require_str(args, "revision"),
            result_id=optional_str(args, "result_id"),
            actor=optional_str(args, "actor") or "ai",
        )
        return renamed
    if action == "create_initiative":
        initiative: dict[str, Any] = okr_api.create_initiative(
            service,
            pick_id(args, "id", "result_id"),
            title=require_str(args, "title"),
            project=optional_str(args, "project_id"),
            revision=require_str(args, "revision"),
            request_id=request_id(args),
        )
        return initiative
    if action == "criterion_show":
        return okr_criterion_show(service, args, limit=limit, offset=offset)
    if action in (
        "criterion_add",
        "criterion_target",
        "criterion_weight",
        "criterion_resolve",
        "criterion_measure",
    ):
        return okr_criterion_action(service, action, args)
    if action == "close_with_cascade":
        return call_close_with_cascade(root, args, default_kind="key_result")
    if action in ("unpackaged_activity", "work_suggestions"):
        return okr_activity_action(
            root,
            action,
            args,
            limit=limit,
            offset=offset,
            compact=compact,
            max_chars=max_chars,
        )
    raise ValueError(f"Unsupported okr_manage action '{action}'.")
