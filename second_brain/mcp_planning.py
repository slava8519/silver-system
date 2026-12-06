"""MCP tool handlers for plans, Gantt timelines, tasks, and OKRs."""

from __future__ import annotations

from types import SimpleNamespace

from . import (
    brief,
    cascade_close,
    cycles,
    dependencies,
    direction_analytics,
    gantt,
    gantt_feedback,
    gantt_group_cards,
    gantt_groups,
    mcp_compact,
    offplan_gantt,
    okr,
    okr_cli,
    okr_editing,
    okr_progress,
    okr_progress_cli,
    plan_dates,
    plan_readiness,
    plan_scope,
    plan_tree,
    planning,
    project_activity,
    project_activity_cli,
    project_feedback,
    project_gantt,
    project_membership,
    schedule,
    search,
)
from .mcp_schemas import (
    _int_param,
    _optional_bool,
    _optional_str,
    _pick_id,
    _request_id,
    _require_bool,
    _require_dict,
    _require_str,
)


def _resolve_plan_id(root, args, *keys):
    for key in keys:
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return cycles.resolve_active_plan_id(root)


def tool_plan_gantt(root, args, *, default_compact=False):
    action = _require_str(args, "action")
    limit = _int_param(args, "limit", 10, minimum=1, maximum=100)
    offset = _int_param(args, "offset", 0, minimum=0)
    compact = _optional_bool(args, "compact", default_compact)
    if action == "list":
        query = search._normalize((_optional_str(args, "match") or "").strip())
        rows = planning.Planning(root).plans()
        page = brief.page((item for item in rows if query in search._normalize(item["title"])), limit, offset)
        for item in page["items"]:
            brief.clip_fields(item, ("title",))
        return page
    if action == "view":
        view = gantt.Gantt(root).view(_resolve_plan_id(root, args, "id", "plan_id"))
        return mcp_compact.compact_plan_view(view) if compact else view
    if action == "project_gantt":
        view = project_gantt.ProjectGantt(root).view(_pick_id(args, "id", "project_id"))
        return mcp_compact.compact_project_gantt(view) if compact else view
    if action == "create":
        plan = planning.Planning(root).create_plan(
            _require_str(args, "title"),
            request_id=_optional_str(args, "request_id"),
        )
        return {k: plan[k] for k in ("id", "title", "path", "revision")}
    if action == "set_project":
        plan_id = _pick_id(args, "id", "plan_id")
        project_id = _require_str(args, "project_id")
        revision = _require_str(args, "revision")
        actor = _optional_str(args, "actor") or "ai"
        membership = project_membership.ProjectMembership(root)
        task_id = _optional_str(args, "task_id")
        if task_id is not None:
            return membership.add_task(plan_id, project_id, task_id, revision=revision, actor=actor)
        return membership.set(
            plan_id,
            project_id,
            present=_require_bool(args, "present"),
            revision=revision,
            actor=actor,
        )
    if action == "close_preview":
        return cycles.Cycles(root).preview(_pick_id(args, "id", "plan_id"))
    if action == "close_apply":
        return cycles.Cycles(root).close(
            _pick_id(args, "id", "plan_id"),
            _require_str(args, "revision"),
        )
    if action == "feedback":
        plan_id = _optional_str(args, "plan_id") or _optional_str(args, "id")
        return brief.page(gantt_feedback.GanttFeedback(root).pending(plan_id), limit, offset)
    if action == "ack_feedback":
        return gantt_feedback.GanttFeedback(root).acknowledge(
            _require_str(args, "id"),
            _require_str(args, "token"),
        )
    if action == "tree":
        plan_id = _resolve_plan_id(root, args, "id", "plan_id")
        result_id = _optional_str(args, "result_id")
        board = okr.KeyResults(root).board(plan_id)
        entries = plan_tree.outline(board)
        if result_id is not None:
            entries = [e for e in entries if e["resultId"] == result_id]
            if not entries:
                raise ValueError("Результат не найден в этом плане.")
        page = brief.page(entries, limit, offset)
        for row in page["items"]:
            brief.clip_fields(row, ("title",))
        return {"plan": plan_id, "revision": board["plan"]["revision"], "historical": board["historical"], **page}
    if action == "set_parent":
        if "parent_id" not in args:
            raise ValueError("Provide 'parent_id' (task ID or null to clear).")
        parent_id = _require_str(args, "parent_id") if args["parent_id"] is not None else None
        return plan_tree.set_parent(
            planning.Planning(root),
            _pick_id(args, "id", "plan_id"),
            _require_str(args, "task_id"),
            parent_id,
            _require_str(args, "revision"),
        )
    if action == "set_scope":
        if "reason" not in args:
            raise ValueError("Provide 'reason' (exclusion reason string, or null to restore).")
        reason = _require_str(args, "reason") if args["reason"] is not None else None
        return plan_scope.set_scope(
            root,
            _pick_id(args, "id", "plan_id"),
            _require_str(args, "kind"),
            _require_str(args, "row_id"),
            reason,
            _require_str(args, "revision"),
        )
    if action == "project_history":
        return project_feedback.ProjectFeedback(root).history(
            _resolve_plan_id(root, args, "id", "plan_id"),
            pending=_optional_bool(args, "pending", False),
            limit=limit,
            offset=offset,
        )
    if action == "activity":
        view = _optional_str(args, "view") or "projects"
        if view not in ("projects", "plans", "unassigned"):
            raise ValueError("Activity view must be 'projects', 'plans', or 'unassigned'.")
        proxy = SimpleNamespace(
            view=view,
            direction=_optional_str(args, "direction"),
            project=_optional_str(args, "project_id"),
            plan=_optional_str(args, "plan_id"),
            match=_optional_str(args, "match") or "",
            limit=limit,
            offset=offset,
        )
        return {
            **project_activity_cli._activity_page(project_activity.ProjectActivity(root).catalog(), proxy),
            "limit": limit,
            "offset": offset,
        }
    if action == "unpackaged_activity":
        res = direction_analytics.unpackaged_activity(
            root,
            start=_optional_str(args, "start"),
            end=_optional_str(args, "end"),
            direction=_optional_str(args, "direction"),
            plan_id=_optional_str(args, "plan_id") or _optional_str(args, "id"),
            limit=limit,
            offset=offset,
        )
        return mcp_compact.compact_unpackaged_activity(res) if compact else res
    if action == "offplan_gantt":
        res = offplan_gantt.OffplanGantt(root).view(
            direction=_optional_str(args, "direction"),
            include_standalone=_optional_bool(args, "include_standalone", False),
            include_completed=_optional_bool(args, "include_completed", False),
        )
        return mcp_compact.compact_offplan_gantt(res) if compact else res
    if action == "work_suggestions":
        res = direction_analytics.work_suggestions(
            root,
            start=_optional_str(args, "start"),
            end=_optional_str(args, "end"),
            direction=_optional_str(args, "direction"),
            plan_id=_optional_str(args, "plan_id") or _optional_str(args, "id"),
            limit=limit,
        )
        return mcp_compact.compact_work_suggestions(res) if compact else res
    if action == "close_with_cascade":
        return _call_close_with_cascade(root, args, default_kind="project")
    raise ValueError(f"Unsupported plan_gantt action '{action}'.")


def _call_close_with_cascade(root, args, *, default_kind):
    target_kind = _optional_str(args, "target_kind") or _optional_str(args, "kind") or default_kind
    target_id = _pick_id(args, "id", "project_id", "result_id", "task_id")
    source = args.get("source")
    if source is not None and not isinstance(source, dict):
        raise ValueError("Parameter 'source' must be an object with 'path', 'line', and optional 'quote'.")
    return cascade_close.close_with_cascade(
        root,
        target_kind=target_kind,
        target_id=target_id,
        resolution=_optional_str(args, "resolution") or "measured",
        date=_optional_str(args, "date"),
        reason=_optional_str(args, "reason"),
        source=source,
        actor=_optional_str(args, "actor") or "manual",
        owner_confirmed=_optional_bool(args, "owner_confirmed", True),
        revision=_optional_str(args, "revision"),
        include_project=_optional_bool(args, "include_project", True),
        include_tasks=_optional_bool(args, "include_tasks", True),
        include_criteria=_optional_bool(args, "include_criteria", True),
        force_project=_optional_bool(args, "force_project", False),
        task_ids=args.get("task_ids"),
        dry_run=_optional_bool(args, "dry_run", False),
    )

def tool_task_manage(root, args):
    action = _require_str(args, "action")
    limit = _int_param(args, "limit", 10, minimum=1, maximum=100)
    offset = _int_param(args, "offset", 0, minimum=0)
    plan_svc = planning.Planning(root)
    if action == "list":
        project_id = _optional_str(args, "project")
        direction_id = _optional_str(args, "direction")
        query = search._normalize((_optional_str(args, "match") or "").strip())
        rows = (
            item
            for item in plan_svc.tasks()
            if (not project_id or item["project"] == project_id)
            and (not direction_id or item["direction"] == direction_id)
            and query in search._normalize(item["title"])
        )
        page = brief.page(rows, limit, offset)
        for item in page["items"]:
            brief.clip_fields(item, ("title",))
            item.pop("revision", None)
        return page
    if action == "show":
        row_id = _pick_id(args, "id", "task_id")
        kind = _optional_str(args, "kind") or "task"
        manual = _optional_bool(args, "manual", False)
        changes = _optional_bool(args, "changes", False)
        work_events = _optional_bool(args, "work_events", False)
        if kind == "task":
            if _optional_str(args, "plan_id") is not None or changes or work_events:
                raise ValueError(
                    "Parameters 'plan_id', 'changes', and 'work_events' apply only when kind is "
                    "'plan', 'objective', 'key_result', or 'group'."
                )
            if not manual:
                return gantt.Gantt(root).detail(row_id)
            row = gantt.Gantt(root).detail(row_id, all_entries=True)
            entries = (e for e in row["latest"] if e["manual"])
            page = brief.page(entries, limit, offset)
            return {
                **{
                    k: row[k]
                    for k in (
                        "id",
                        "title",
                        "kind",
                        "revision",
                        "path",
                        "start",
                        "due",
                        "forecast",
                        "completed",
                        "brief",
                        "baseline",
                        "baselineLine",
                        "readiness",
                    )
                    if k in row
                },
                "latest": page["items"],
                "latestTotal": page["total"],
                "truncated": page["truncated"],
            }
        if kind in ("plan", "objective", "key_result", "group"):
            plan_id = _require_str(args, "plan_id")
            if sum(bool(flag) for flag in (manual, changes, work_events)) > 1:
                raise ValueError("Specify at most one of 'manual', 'changes', or 'work_events'.")
            if work_events:
                return gantt_group_cards.work_events(root, plan_id, kind, row_id, limit=limit, offset=offset)
            if changes:
                return gantt_groups.GanttGroups(root).history(
                    plan_id, kind, row_id, limit=limit, offset=offset
                )
            return gantt_groups.GanttGroups(root).detail(
                plan_id, kind, row_id, limit=limit, offset=offset, manual=manual
            )
        raise ValueError("Show kind must be 'task', 'plan', 'objective', 'key_result', or 'group'.")
    if action == "create":
        kind = _optional_str(args, "kind") or "task"
        if kind not in ("task", "milestone"):
            raise ValueError("Task kind must be 'task' or 'milestone'.")
        return plan_svc.create_task(
            _require_str(args, "title"),
            project=_optional_str(args, "project"),
            direction=_optional_str(args, "direction"),
            due=_optional_str(args, "due"),
            request_id=_optional_str(args, "request_id"),
            kind=kind,
        )
    if action == "add_to_plan":
        task_id = _pick_id(args, "task_id", "id")
        plan = plan_svc.add_task(
            _require_str(args, "plan_id"),
            task_id,
            expected_revision=_optional_str(args, "revision"),
        )
        return {k: plan[k] for k in ("id", "title", "path", "revision")} | {"taskId": task_id}
    if action == "schedule":
        task_id = _pick_id(args, "id", "task_id")
        field = _optional_str(args, "field")
        if _optional_bool(args, "history", False):
            rows = (
                plan_dates.Deadlines(root).history(task_id)
                if field == "due"
                else schedule.Schedule(root).history(task_id)
            )
            return brief.page(reversed(rows), limit, offset)
        if field is None:
            row = plan_svc.task(task_id)
            return {
                k: row[k]
                for k in (
                    "id",
                    "title",
                    "path",
                    "baseline",
                    "baselineLine",
                    "due",
                    "dueLine",
                    "forecast",
                    "forecastLine",
                    "completed",
                    "completedLine",
                )
                if k in row
            }
        if "value" not in args:
            raise ValueError("Provide 'value' (YYYY-MM-DD or null) to preview or apply a date change.")
        revision = _optional_str(args, "revision")
        if field == "due":
            deadlines = plan_dates.Deadlines(root)
            return (
                deadlines.apply(task_id, args["value"], revision)
                if revision is not None
                else deadlines.preview(task_id, args["value"])
            )
        if field in ("forecast", "completed"):
            svc = schedule.Schedule(root)
            evidence = {
                "actor": _optional_str(args, "actor") or "ai",
                "reason": _optional_str(args, "reason"),
                "sources": args.get("sources"),
                "owner_confirmed": _optional_bool(args, "owner_confirmed", False),
            }
            return (
                svc.apply(task_id, field, args["value"], revision, **evidence)
                if revision is not None
                else svc.preview(task_id, field, args["value"], **evidence)
            )
        raise ValueError("Schedule field must be 'due', 'forecast', or 'completed'.")
    if action == "dependency":
        task_id = _pick_id(args, "id", "task_id")
        svc = dependencies.Dependencies(root)
        if _optional_bool(args, "history", False):
            return brief.page(reversed(svc.history(task_id)), limit, offset)
        predecessor = _optional_str(args, "predecessor")
        if predecessor is not None:
            return svc.link(
                task_id,
                predecessor,
                remove=_optional_bool(args, "remove", False),
                actor=_optional_str(args, "actor") or "ai",
            )
        return svc.links(task_id)
    if action == "scenario":
        task_id = _pick_id(args, "id", "task_id")
        forecast = _require_str(args, "forecast")
        revision = _optional_str(args, "revision")
        actor = _optional_str(args, "actor") or "ai"
        svc = dependencies.Dependencies(root)
        return (
            svc.apply(task_id, forecast, revision, actor=actor)
            if revision is not None
            else svc.preview(task_id, forecast, actor=actor)
        )
    if action == "readiness":
        plan_id = _optional_str(args, "plan_id")
        has_task = bool(_optional_str(args, "id") or _optional_str(args, "task_id"))
        if (plan_id is not None or not has_task) and "value" not in args:
            resolved_plan = _resolve_plan_id(root, args, "plan_id")
            return plan_readiness.plan_readiness(
                root,
                resolved_plan,
                review_on=_optional_str(args, "review_on"),
                candidates=_optional_bool(args, "candidates", False),
                limit=limit,
                offset=offset,
            )
        task_id = _pick_id(args, "id", "task_id")
        svc = okr_progress.Progress(root)
        if "value" not in args:
            return svc.readiness(task_id, limit=limit, offset=offset)
        return svc.set_readiness(
            task_id,
            value=args["value"],
            date=_require_str(args, "date"),
            kind=_require_str(args, "kind"),
            revision=_require_str(args, "revision"),
            actor=_optional_str(args, "actor") or "ai",
            reason=_optional_str(args, "reason"),
            source=args.get("source"),
            owner_confirmed=_optional_bool(args, "owner_confirmed", False),
            count=args.get("count"),
        )
    if action == "gantt_edit":
        row_id = _pick_id(args, "id", "task_id")
        kind = _optional_str(args, "kind") or "task"
        field = _require_str(args, "field")
        actor = _optional_str(args, "actor") or "ai"
        revision = _require_str(args, "revision")
        data = {"id": row_id, "field": field, "actor": actor, "revision": revision}
        if "text" in args and args["text"] is not None:
            data["text"] = args["text"]
        if "value" in args:
            data["value"] = args["value"]
        if "date" in args:
            data["date"] = args["date"]
        if "entry_id" in args and args["entry_id"] is not None:
            data["entryId"] = args["entry_id"]
        if "sources" in args and args["sources"] is not None:
            data["sources"] = args["sources"]
        accepted = _optional_str(args, "accepted_manual_revision")
        if kind == "task":
            return gantt.Gantt(root).edit(data, accepted_manual_revision=accepted)
        return gantt_groups.GanttGroups(root).edit(
            _require_str(args, "plan_id"),
            kind,
            row_id,
            data,
            accepted_manual_revision=accepted,
        )
    if action == "set_resolution":
        kind = _optional_str(args, "kind") or "task"
        item_id = _pick_id(args, "id", "task_id", "project")
        source = args.get("source")
        if source is not None and not isinstance(source, dict):
            raise ValueError("Parameter 'source' must be an object with 'path', 'line', and optional 'quote'.")
        return cascade_close.resolve_item(
            root,
            kind=kind,
            item_id=item_id,
            resolution=_require_str(args, "resolution"),
            date=_optional_str(args, "date"),
            reason=_optional_str(args, "reason"),
            source=source,
            actor=_optional_str(args, "actor") or "manual",
            owner_confirmed=_optional_bool(args, "owner_confirmed", True),
            revision=_optional_str(args, "revision"),
        )
    if action == "close_with_cascade":
        return _call_close_with_cascade(root, args, default_kind="task")
    raise ValueError(f"Unsupported task_manage action '{action}'.")

def tool_okr_manage(root, args, *, default_compact=False):
    action = _require_str(args, "action")
    limit = _int_param(args, "limit", brief.DEFAULT_LIMIT, minimum=1, maximum=100)
    offset = _int_param(args, "offset", 0, minimum=0)
    compact = _optional_bool(args, "compact", default_compact)
    service = okr.KeyResults(root)
    if action == "board":
        plan_id = _resolve_plan_id(root, args, "plan_id", "id")
        board = service.board(plan_id)
        view = _optional_str(args, "view")
        if view is None:
            return mcp_compact.compact_okr_board(board) if compact else board
        proxy = SimpleNamespace(
            view=view,
            objective=_optional_str(args, "objective_id"),
            result=_optional_str(args, "result_id"),
            limit=limit,
            offset=offset,
        )
        return okr_cli._board_page(board, proxy)
    if action == "list":
        query = search._normalize((_optional_str(args, "match") or "").strip())
        rows = (
            row
            for row in service.list(direction=_optional_str(args, "direction"))
            if any(query in search._normalize(row[k]) for k in ("title", "objective"))
        )
        page = brief.page(rows, limit, offset)
        page["items"] = [
            {**okr_cli._summary(r), "measurement": okr_cli._short_measurement(r["measurement"])}
            for r in page["items"]
        ]
        return page
    if action == "show":
        section = _optional_str(args, "section")
        target_id = _pick_id(args, "id", "result_id")
        try:
            record = service.show(target_id)
        except FileNotFoundError:
            try:
                obj = service.show_objective(target_id)
            except FileNotFoundError:
                raise FileNotFoundError(f"Ключевой результат или цель не найдены: {target_id}") from None
            if section is not None:
                raise ValueError("Параметр 'section' применим только к ключевому результату, не к цели.")
            return mcp_compact.compact_objective_show(obj) if compact else obj
        if section is None:
            return mcp_compact.compact_okr_show(record) if compact else record
        if section == "projects":
            page = brief.page(record["contextProjects"], limit, offset)
            for project in page["items"]:
                brief.clip_fields(project, ("title",))
            return {"id": record["id"], "path": record["path"], "revision": record["revision"], **page}
        if section == "criteria":
            page = brief.page((okr_cli._criterion_summary(c) for c in record["criteria"]), limit, offset)
            return {
                "id": record["id"],
                "path": record["path"],
                "revision": record["revision"],
                **okr_cli._assessment(record),
                **page,
            }
        if section in ("tasks", "history"):
            page = brief.page(
                reversed(record["history"]) if section == "history" else record["tasks"],
                limit,
                offset,
            )
            if section == "tasks":
                rows = [
                    {key: task[key] for key in ("id", "title", "path", "missing") if key in task}
                    for task in page["items"]
                ]
                for row in rows:
                    brief.clip_fields(row, ("title",))
                page["items"] = rows
            return {
                **okr_cli._summary(record),
                **okr_cli._assessment(record),
                "revision": record["revision"],
                "measurement": record["measurement"],
                section: page["items"],
                section + "Total": page["total"],
                "projectsTotal": len(record["contextProjects"]),
                "truncated": page["truncated"],
            }
        raise ValueError("Parameter 'section' must be 'tasks', 'history', 'criteria', or 'projects'.")
    if action == "create_objective":
        return service.create_objective(
            _require_str(args, "title"),
            plan_id=_require_str(args, "plan_id"),
            direction=_require_str(args, "direction"),
            request_id=_optional_str(args, "request_id"),
        )
    if action == "create_kr":
        return service.create(
            _require_str(args, "title"),
            objective=_optional_str(args, "objective"),
            objective_id=_optional_str(args, "objective_id"),
            direction=_optional_str(args, "direction"),
            unit=_optional_str(args, "unit"),
            target=args.get("target"),
            task_ids=args.get("task_ids") or (),
            request_id=_optional_str(args, "request_id"),
        )
    if action == "link":
        return service.link(
            _require_str(args, "id"),
            _require_str(args, "task_id"),
            _require_str(args, "revision"),
        )
    if action == "unlink":
        return service.unlink(
            _require_str(args, "id"),
            _require_str(args, "task_id"),
            _require_str(args, "revision"),
        )
    if action == "measure":
        source = _require_dict(args.get("source"), "source")
        if not source:
            raise ValueError("Parameter 'source' is required.")
        return service.measure(
            _require_str(args, "id"),
            value=args.get("value"),
            date=_require_str(args, "date"),
            source=source,
            revision=_require_str(args, "revision"),
        )
    if action == "weight":
        if "weight" not in args:
            raise ValueError("Parameter 'weight' is required (number or null).")
        return okr_progress.Progress(root).set_weight(
            _pick_id(args, "id", "result_id"),
            task_id=_optional_str(args, "task_id"),
            weight=args["weight"],
            revision=_require_str(args, "revision"),
        )
    if action == "progress":
        proxy = SimpleNamespace(
            plan=_resolve_plan_id(root, args, "plan_id", "id"),
            objective=_optional_str(args, "objective_id"),
            result=_optional_str(args, "result_id"),
            limit=limit,
            offset=offset,
        )
        return okr_progress_cli._progress_page(okr_progress.Progress(root), proxy)
    if action == "assign":
        return service.assign_objective(
            _pick_id(args, "id", "result_id"),
            _require_str(args, "objective_id"),
            _require_str(args, "revision"),
        )
    if action == "context_project":
        return service.context_project(
            _pick_id(args, "id", "result_id"),
            _require_str(args, "project_id"),
            present=_require_bool(args, "present"),
            revision=_require_str(args, "revision"),
        )
    if action == "rename":
        return okr_editing.rename(
            service,
            _require_str(args, "id"),
            kind=_require_str(args, "kind"),
            title=_require_str(args, "title"),
            revision=_require_str(args, "revision"),
            result_id=_optional_str(args, "result_id"),
            actor=_optional_str(args, "actor") or "ai",
        )
    if action == "create_initiative":
        return okr_editing.create_initiative(
            service,
            _pick_id(args, "id", "result_id"),
            title=_require_str(args, "title"),
            project=_optional_str(args, "project_id"),
            revision=_require_str(args, "revision"),
            request_id=_request_id(args),
        )
    if action == "criterion_show":
        card = service.show(_pick_id(args, "id", "result_id"))
        criterion_id = _require_str(args, "criterion_id")
        item = next((c for c in card["criteria"] if c["id"] == criterion_id), None)
        if item is None:
            raise FileNotFoundError("Критерий не найден в указанном КР.")
        detail = {
            "id": card["id"],
            "path": card["path"],
            "revision": card["revision"],
            "criterion": okr_cli._criterion_summary(item),
            **okr_cli._assessment(card),
        }
        history_kind = _optional_str(args, "history")
        if history_kind is not None:
            field_map = {
                "measurements": "history",
                "baselines": "baselineHistory",
                "targets": "targetHistory",
                "resolutions": "resolutionHistory",
            }
            if history_kind not in field_map:
                raise ValueError("Parameter 'history' must be 'measurements', 'baselines', 'targets', or 'resolutions'.")
            detail.update(brief.page(reversed(item[field_map[history_kind]]), limit, offset))
        return detail
    if action == "criterion_add":
        baseline = args.get("baseline")
        if baseline is not None and not isinstance(baseline, dict):
            raise ValueError("Parameter 'baseline' must be an object with 'value', 'date', and 'source'.")
        return service.add_criterion(
            _pick_id(args, "id", "result_id"),
            title=_require_str(args, "title"),
            kind=_require_str(args, "kind"),
            primary=_optional_bool(args, "primary", False),
            unit=_optional_str(args, "unit"),
            operator=_optional_str(args, "operator"),
            target=args.get("target"),
            baseline=baseline,
            weight=args.get("weight"),
            revision=_require_str(args, "revision"),
            request_id=_request_id(args),
        )
    if action == "criterion_target":
        if "target" not in args or args["target"] is None:
            raise ValueError("Missing required parameter 'target'.")
        return service.set_criterion_target(
            _pick_id(args, "id", "result_id"),
            _require_str(args, "criterion_id"),
            operator=_require_str(args, "operator"),
            target=args["target"],
            revision=_require_str(args, "revision"),
        )
    if action == "criterion_weight":
        return service.set_criterion_weight(
            _pick_id(args, "id", "result_id"),
            _require_str(args, "criterion_id"),
            weight=args.get("weight"),
            revision=_require_str(args, "revision"),
        )
    if action == "criterion_resolve":
        source = args.get("source")
        if source is not None and not isinstance(source, dict):
            raise ValueError("Parameter 'source' must be an object with 'path', 'line', and optional 'quote'.")
        return service.resolve_criterion(
            _pick_id(args, "id", "result_id"),
            _require_str(args, "criterion_id"),
            resolution=_require_str(args, "resolution"),
            date=_require_str(args, "date"),
            source=source,
            reason=_optional_str(args, "reason"),
            actor=_optional_str(args, "actor") or "manual",
            owner_confirmed=_optional_bool(args, "owner_confirmed", True),
            revision=_require_str(args, "revision"),
        )
    if action == "close_with_cascade":
        return _call_close_with_cascade(root, args, default_kind="key_result")
    if action == "criterion_measure":
        if "value" not in args or args["value"] is None:
            raise ValueError("Missing required parameter 'value'.")
        value = args["value"]
        if isinstance(value, str):
            value = {
                "true": True,
                "да": True,
                "yes": True,
                "false": False,
                "нет": False,
                "no": False,
            }.get(value.casefold(), value)
        source = _require_dict(args.get("source"), "source")
        if not source:
            raise ValueError("Parameter 'source' is required.")
        return service.observe_criterion(
            _pick_id(args, "id", "result_id"),
            _require_str(args, "criterion_id"),
            value=value,
            date=_require_str(args, "date"),
            source=source,
            baseline=_optional_bool(args, "baseline", False),
            revision=_require_str(args, "revision"),
        )
    if action == "unpackaged_activity":
        res = direction_analytics.unpackaged_activity(
            root,
            start=_optional_str(args, "start"),
            end=_optional_str(args, "end"),
            direction=_optional_str(args, "direction"),
            plan_id=_optional_str(args, "plan_id") or _optional_str(args, "id"),
            limit=limit,
            offset=offset,
        )
        return mcp_compact.compact_unpackaged_activity(res) if compact else res
    if action == "work_suggestions":
        res = direction_analytics.work_suggestions(
            root,
            start=_optional_str(args, "start"),
            end=_optional_str(args, "end"),
            direction=_optional_str(args, "direction"),
            plan_id=_optional_str(args, "plan_id") or _optional_str(args, "id"),
            limit=limit,
        )
        return mcp_compact.compact_work_suggestions(res) if compact else res
    raise ValueError(f"Unsupported okr_manage action '{action}'.")
